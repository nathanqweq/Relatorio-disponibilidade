"""Testes das rotas de chamados da API.  Rodar: python3 -m pytest -q testes/test_api.py"""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import api
import disp

MES = "2026-07"
INI, _ = disp.limites_mes(MES)
H = 3600


@pytest.fixture
def banco(tmp_path, monkeypatch):
    caminho = str(tmp_path / "t.db")
    monkeypatch.setenv("DISP_DB", caminho)
    c = disp.conectar(caminho)
    c.execute("INSERT INTO objetos (id, relatorio, item, grupo, nome, ativo_desde) VALUES "
              "(1,'links','UHSA_OI','OI','UHSA_OI',0),(2,'tid-usinas','UHCC','GERACAO','UHCC',0)")
    c.execute("INSERT INTO incidentes (objeto_id, zabbix_eventid, inicio, fim, chamado) VALUES "
              "(1,'e1',?,?,'I2607-1'),(1,'e2',?,?,'I2607-1'),(2,'e3',?,?,'I 2607 2'),(2,'e4',?,?,NULL),"
              "(2,'e5',?,?,'I2606-9')",
              (INI + H, INI + 2 * H, INI + 5 * H, INI + 6 * H, INI + 8 * H, INI + 9 * H, INI + 10 * H, INI + 11 * H,
               INI - 30 * 86400, INI - 30 * 86400 + H))
    c.execute("INSERT INTO chamados (numero, titulo, status, encerrado) VALUES ('I2607-1','LINK DOWN','Fechado',1)")
    c.execute("INSERT INTO chamado_acoes (id, chamado, clock, autor, texto) VALUES ('a1','I2607-1',?,'Ana','Acionada operadora')",
              (INI + H,))
    c.commit()
    yield c
    c.close()


@pytest.fixture
def servidor(banco, monkeypatch):
    monkeypatch.setattr(api, "TOKEN", "segredo")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def pedir(url, corpo=None, token="segredo"):
    req = urllib.request.Request(url, data=None if corpo is None else json.dumps(corpo).encode(),
                                 method="GET" if corpo is None else "POST")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_lista_chamados_do_periodo_sem_repetir(banco):
    out = api.chamados(banco, {"mes": MES})
    assert [r["CHAMADO"] for r in out] == ["I 2607 2", "I2607-1"]          # sem o nulo e sem o do mês anterior
    um = {r["CHAMADO"]: r for r in out}["I2607-1"]
    assert (um["TITULO"], um["QUEDAS"], um["ITENS"], um["RELATORIOS"], um["RESUMO"]) == \
           ("LINK DOWN", 2, ["UHSA_OI"], ["links"], None)
    assert [r["CHAMADO"] for r in api.chamados(banco, {"mes": MES, "relatorio": "tid-usinas"})] == ["I 2607 2"]


def test_resumo_grava_historico_e_filtra_pendentes(banco):
    assert api.gravar_resumo(banco, "I2607-1", {"resumo": "primeiro"})["ok"]
    api.gravar_resumo(banco, "I2607-1", {"resumo": "  segundo  ", "autor": "agente"})
    d = api.chamado(banco, "I2607-1")
    assert (d["RESUMO"]["TEXTO"], d["RESUMO"]["AUTOR"], d["RESUMOS_ANTERIORES"]) == ("segundo", "agente", 2)
    assert d["ACOES"][0]["TEXTO"] == "Acionada operadora" and len(d["QUEDAS"]) == 2
    assert [r["CHAMADO"] for r in api.chamados(banco, {"mes": MES, "sem_resumo": "1"})] == ["I 2607 2"]
    assert api.gravar_resumo(banco, "NAO-EXISTE", {"resumo": "x"}) is None
    with pytest.raises(ValueError):
        api.gravar_resumo(banco, "I2607-1", {"resumo": "   "})


def test_http_chamados_e_post_resumo(servidor):
    s, lista = pedir(f"{servidor}/chamados?mes={MES}")
    assert s == 200 and len(lista) == 2
    s, r = pedir(f"{servidor}/chamados/I%202607%202/resumo", {"resumo": "Queda da UHCC, normalizada em 1 h."})
    assert s == 201 and r["CHAMADO"] == "I 2607 2"
    s, d = pedir(f"{servidor}/chamados/I%202607%202")
    assert s == 200 and d["RESUMO"]["TEXTO"] == "Queda da UHCC, normalizada em 1 h."
    assert pedir(f"{servidor}/chamados/NADA")[0] == 404
    assert pedir(f"{servidor}/chamados/NADA/resumo", {"resumo": "x"})[0] == 404
    assert pedir(f"{servidor}/chamados/I2607-1/resumo", {"x": 1})[0] == 400
    assert pedir(f"{servidor}/chamados/I2607-1/resumo", {"resumo": "x"}, token="errado")[0] == 401


def test_post_desligado_sem_token(servidor, monkeypatch):
    monkeypatch.setattr(api, "TOKEN", None)
    assert pedir(f"{servidor}/chamados/I2607-1/resumo", {"resumo": "x"}, token=None)[0] == 403


def test_atividades_texto_pronto(banco):
    banco.execute("INSERT INTO chamado_acoes (id, chamado, clock, autor, analista, texto) VALUES "
                  "('a0','I2607-1',?,'Cliente',0,'Link caiu?'),('a2','I2607-1',?,'Ana',1,'   ')", (INI, INI + 2 * H))
    d = api.atividades(banco, "I2607-1")
    assert (d["TITULO"], d["TOTAL"]) == ("LINK DOWN", 2)                      # a vazia fica de fora
    assert d["TEXTO"].index("Link caiu?") < d["TEXTO"].index("Acionada operadora")
    assert "Cliente (solicitante/sistema):" in d["TEXTO"] and "Ana (analista):" in d["TEXTO"]
    assert api.atividades(banco, "I2607-1", so_analista=True)["TOTAL"] == 1
    assert api.atividades(banco, "I 2607 2") == {"CHAMADO": "I 2607 2", "TITULO": None, "TOTAL": 0, "TEXTO": ""}
    assert api.atividades(banco, "NADA") is None


def test_http_atividades(servidor):
    s, d = pedir(f"{servidor}/chamados/I2607-1/atividades")
    assert s == 200 and d["TOTAL"] == 1
    req = urllib.request.Request(f"{servidor}/chamados/I2607-1/atividades?formato=texto",
                                 headers={"Authorization": "Bearer segredo"})
    with urllib.request.urlopen(req) as r:
        assert r.headers["Content-Type"].startswith("text/plain")
        assert r.read().decode().startswith("Chamado I2607-1 - LINK DOWN\n\n[")
    assert pedir(f"{servidor}/chamados/NADA/atividades")[0] == 404
    assert pedir(f"{servidor}/chamados/I2607-1/atividades", token="errado")[0] == 401


def test_todas_atividades_de_uma_vez(banco, servidor):
    out = api.chamados(banco, {"mes": MES, "atividades": "1"})
    um = {r["CHAMADO"]: r for r in out}
    assert (um["I2607-1"]["TOTAL_ATIVIDADES"], um["I 2607 2"]["TOTAL_ATIVIDADES"]) == (1, 0)
    assert "Acionada operadora" in um["I2607-1"]["ATIVIDADES"]
    assert "ATIVIDADES" not in api.chamados(banco, {"mes": MES})[0]
    req = urllib.request.Request(f"{servidor}/chamados?mes={MES}&atividades=1&formato=texto",
                                 headers={"Authorization": "Bearer segredo"})
    with urllib.request.urlopen(req) as r:
        texto = r.read().decode()
    assert texto.startswith("Chamado I 2607 2\n\n(sem atividades registradas)")
    assert "=" * 60 in texto and "Chamado I2607-1 - LINK DOWN" in texto


def test_resumos_em_massa(banco):
    r = api.gravar_resumos(banco, {"autor": "agente", "resumos": [
        {"chamado": "I2607-1", "resumo": "um"},
        {"chamado": "I 2607 2", "resumo": "dois", "autor": "outro"},
        {"chamado": "NADA", "resumo": "x"},
        {"chamado": "I2607-1", "resumo": "  "},
        {"resumo": "sem número"}]})
    assert not r["ok"] and [g["CHAMADO"] for g in r["GRAVADOS"]] == ["I2607-1", "I 2607 2"]
    assert [(e["POSICAO"], e["CHAMADO"]) for e in r["ERROS"]] == [(2, "NADA"), (3, "I2607-1"), (4, None)]
    assert api.ultimo_resumo(banco, "I2607-1")["AUTOR"] == "agente"
    assert api.ultimo_resumo(banco, "I 2607 2")["AUTOR"] == "outro"
    assert api.gravar_resumos(banco, [{"chamado": "I2607-1", "resumo": "lista direto"}])["ok"]
    with pytest.raises(ValueError):
        api.gravar_resumos(banco, {"resumos": []})


def test_http_resumos_em_massa(servidor):
    s, r = pedir(f"{servidor}/chamados/resumos", {"resumos": [{"chamado": "I2607-1", "resumo": "ok"},
                                                              {"chamado": "NADA", "resumo": "x"}]})
    assert s == 200 and len(r["GRAVADOS"]) == 1 and r["ERROS"][0]["CHAMADO"] == "NADA"
    s, lista = pedir(f"{servidor}/chamados?mes={MES}&sem_resumo=1")
    assert [c["CHAMADO"] for c in lista] == ["I 2607 2"]
    assert pedir(f"{servidor}/chamados/resumos", {"x": 1})[0] == 400
    assert pedir(f"{servidor}/chamados/resumos", {"resumos": [{"chamado": "I2607-1", "resumo": "x"}]},
                 token="errado")[0] == 401


def test_resumos_em_massa_sem_limite_de_quantidade(banco):
    r = api.gravar_resumos(banco, [{"chamado": "I2607-1", "resumo": f"versão {n}"} for n in range(600)])
    assert r["ok"] and len(r["GRAVADOS"]) == 600
    assert api.ultimo_resumo(banco, "I2607-1")["TEXTO"] == "versão 599"


def test_secao_chamados_filtra_prefixo_e_usa_resumo(banco):
    import relatorio
    banco.execute("INSERT INTO objetos (id, relatorio, item, grupo, nome, ativo_desde) VALUES "
                  "(3,'tid-usinas','GAPG','GERACAO','GAPG',0),(4,'tid-usinas','NEXX','GERACAO','NEXX',0)")
    banco.execute("INSERT INTO incidentes (objeto_id, zabbix_eventid, inicio, fim, chamado) VALUES "
                  "(3,'g1',?,?,'I2607-GA'),(4,'n1',?,?,'I2607-NE')", (INI + H, INI + 2 * H, INI + 3 * H, INI + 4 * H))
    api.gravar_resumo(banco, "I2607-GA", {"resumo": "Resumo GA"})
    s = {"tipo": "chamados", "titulo": "T", "relatorio": "tid-usinas"}
    todos = relatorio.chamados_mes(banco, {"cliente": "ENGIE"}, s, MES)
    assert {q["chamado"] for q in todos} == {"I 2607 2", "I2607-GA", "I2607-NE"}
    ga = relatorio.chamados_mes(banco, {"cliente": "ENGIE"}, dict(s, prefixo="GA"), MES)
    assert [(q["chamado"], q["acao"]) for q in ga] == [("I2607-GA", "Resumo GA")]
    assert len(relatorio.chamados_mes(banco, {"cliente": "ENGIE"}, dict(s, prefixo="GA,NE"), MES)) == 2


def test_todos_os_relatorios_tem_secao_de_chamados():
    import relatorio
    for rid, d in relatorio.definicoes().items():
        assert any(s["tipo"] == "chamados" for s in d["secoes"]), rid


def test_quebras_de_linha_no_pdf():
    import relatorio
    assert relatorio.e_linhas("Linha 1\nLinha 2\r\nLinha 3") == "Linha 1<br>Linha 2<br>Linha 3"
    assert relatorio.e_linhas("Escapado\ntwice") == "Escapado<br>twice"          # '\n' literal vindo da IA
    assert relatorio.e_linhas("<b>a & b</b>") == "&lt;b&gt;a &amp; b&lt;/b&gt;"
    assert relatorio.e_linhas(None) == ""


def test_queda_em_duas_linhas_sem_coluna_de_acao():
    import relatorio
    q = {"chamado": "I2611-1", "item": "UHCC", "descricao": "LINK DOWN", "down": "a", "up": "b", "minutos": 5,
         "acao": "Linha 1\nLinha 2", "expurgo": None}
    h = relatorio.queda_html(q, com_item=True)
    assert h.count("<tr") == 2 and 'colspan="6"' in h and "<td>UHCC</td>" in h
    assert "Linha 1<br>Linha 2" in h.split('class="acao"')[1]
    assert 'colspan="5"' in relatorio.queda_html(q) and "UHCC" not in relatorio.queda_html(q)
    secao = relatorio.secao_html({"tipo": "chamados", "titulo": "T"}, [q], 99.9)
    assert "Causa / ação tomada" not in secao and secao.count("<th") == 6
    assert 'class="dados exp"' in relatorio.queda_html(dict(q, expurgo="total", motivo_expurgo="m"))


def test_larguras_das_colunas_somam_100():
    import re
    import relatorio
    for com_item, n in ((True, 6), (False, 5)):
        ws = [float(w) for w in re.findall(r"width:([\d.]+)%", relatorio.queda_cols(com_item))]
        assert len(ws) == n and sum(ws) == 100
    assert "<colgroup>" in relatorio.secao_html({"tipo": "chamados", "titulo": "T"}, [
        {"chamado": "I1", "item": "X", "descricao": "d", "down": "a", "up": "b", "minutos": 1, "acao": "z", "expurgo": None}], 99.9)


def test_coluna_tempo_indisponivel():
    import relatorio
    assert [relatorio.fmt_tempo(s) for s in (0, None, 30, 59 * 60, 3 * 3600 + 7 * 60 + 5)] == \
           ["—", "—", "&lt;1min", "59min", "3h07min"]
    l = {"NAME": "UHCC", "DISPONIBILIDADE": 99.61, "SEGUNDOS_FORA": 2 * 3600, "SEGUNDOS_EXPURGO": 3600}
    h = relatorio.tabela_html([l], 99.9, tempo=True)
    assert "Tempo fora" in h and "1h00min" in h                     # só o tempo que conta no %
    assert h.index("Tempo fora") < h.index("Disponibilidade</th>")
    assert "Tempo fora" not in relatorio.tabela_html([l], 99.9)         # sem a opção, como antes
    sec = relatorio.secao_html({"tipo": "tabela", "titulo": "T", "tempo_fora": True}, [l], 99.9)
    assert "1h00min" in sec


def test_tempo_fora_usa_tabela_unica():
    import relatorio
    ls = [{"NAME": f"I{n}", "DISPONIBILIDADE": 100, "SEGUNDOS_FORA": 0} for n in range(20)]
    assert 'class="duas"' in relatorio.secao_html({"tipo": "tabela", "titulo": "T"}, ls, 99.9)
    assert 'class="duas"' not in relatorio.secao_html({"tipo": "tabela", "titulo": "T", "tempo_fora": True}, ls, 99.9)


def test_datas_de_abertura_e_fechamento_do_chamado(banco):
    import relatorio
    banco.execute("UPDATE chamados SET aberto_em=?, encerrado_em=?, encerrado=1 WHERE numero='I2607-1'",
                  (INI + H + 120, INI + 2 * H + 300))
    banco.execute("INSERT INTO chamados (numero, aberto_em, encerrado) VALUES ('I 2607 2', ?, 0)", (INI + 5 * H,))
    banco.commit()
    qs = {q["chamado"]: q for q in relatorio.chamados_mes(banco, {"cliente": "ENGIE"},
                                                          {"tipo": "chamados", "titulo": "T", "relatorio": "links"}, MES)}
    assert qs["I2607-1"]["chamado_datas"] == "Chamado aberto em 01/07/2026 01:02 · encerrado em 01/07/2026 02:05"
    h = relatorio.queda_html(qs["I2607-1"], com_item=True)
    assert h.index("Chamado aberto em") < h.index("Acionada operadora")       # datas antes do texto
    um = relatorio.chamados_mes(banco, {"cliente": "ENGIE"}, {"tipo": "chamados", "titulo": "T", "relatorio": "tid-usinas"}, MES)
    assert um[0]["chamado_datas"].endswith("· em aberto")
    sem = dict(qs["I2607-1"], chamado_datas=None)
    assert "Chamado aberto" not in relatorio.queda_html(sem)


def test_localidade_da_tag():
    import relatorio
    assert [relatorio.localidade(i) for i in ("UHSA_MON_INTERNET_OI", "CFSF", "GASMS_CORE", "abp3_x", "TID-EBS", "", None)] == \
           ["UHSA", "CFSF", "GASMS", "ABP3", None, None, None]


def q_(chamado, codigo):
    return {"chamado": chamado, "codigo": codigo, "item": codigo, "descricao": "d", "down": "a", "up": "b",
            "minutos": 1, "acao": "x", "expurgo": None}


def test_acionamentos_agrupados_por_localidade():
    import relatorio
    dados = [q_("C1", "UHCC_CORE"), q_("C2", "CFSF_CORE"), q_("C3", "UHCC_LINK"), q_("C4", "CFSF_CORE")]
    h = relatorio.secao_html({"tipo": "chamados", "titulo": "T"}, dados, 99.9)
    assert h.count('class="loc"') == 2
    assert h.index("<b>CFSF</b>") < h.index("C2") < h.index("C4") < h.index("<b>UHCC</b>") < h.index("C1") < h.index("C3")
    assert "· 2 acionamento(s)" in h
    sem_sigla = relatorio.secao_html({"tipo": "chamados", "titulo": "T"}, [q_("C1", "TID-EBS")], 99.9)
    assert 'class="loc"' not in sem_sigla and "C1" in sem_sigla


def test_evidencias_agrupadas_por_localidade():
    import relatorio
    item = lambda cod, v: ({"ITEM": cod, "NAME": cod, "DISPONIBILIDADE": v}, [])
    so_usinas = relatorio.evidencias_html([item("UHCC", 99.5), item("CFSF", 98.9)], 99.9)
    assert "loc-tit" not in so_usinas and so_usinas.index("CFSF") < so_usinas.index("UHCC")   # só reordena
    links = relatorio.evidencias_html([item("UHSA_OI", 99.5), item("CESA_EMB", 99), item("UHSA_EBT", 98)], 99.9)
    assert links.count("loc-tit") == 2 and links.index(">CESA<") < links.index(">UHSA<")

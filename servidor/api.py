#!/usr/bin/env python3
"""
API HTTP somente leitura sobre o banco de disponibilidade (usa o mesmo cálculo do disp.py).
Pensada para o Grafana (datasource Infinity) e para baixar os PDFs.

    GET /saude
    GET /disponibilidade?relatorio=tid-usinas&mes=2026-10[&grupo=GERACAO][&prefixo=GA,NE][&por=grupo][&formato=powerplant|apos_on&cliente=ENGIE]
    GET /resumo?mes=2026-10&relatorios=tid-usinas,tid-aplicacoes[&unidade_grupo=tid-aplicacoes]
    GET /incidentes?relatorio=tid-usinas&mes=2026-10[&item=UHCC][&grupo=OI][&ordem=desc]
    GET /chamados?mes=2026-10[&relatorio=tid-usinas,links][&sem_resumo=1]   (números sem repetir + resumo atual)
        [&atividades=1[&analista=1][&formato=texto]]  (todos de uma vez, já com as ações prontas para resumir)
    GET /chamados/<numero>                            (TOPdesk, ações dos analistas, quedas e resumo: para a IA resumir)
    GET /chamados/<numero>/atividades[?analista=1][&formato=texto]   (só as ações, num texto pronto para resumir)
    POST /chamados/<numero>/resumo  {"resumo": "...", "autor": "ia"}   (exige API_TOKEN; guarda histórico)
    POST /chamados/resumos  {"autor": "ia", "resumos": [{"chamado": "...", "resumo": "..."}, ...]}   (em massa; corpo até API_MAX_CORPO_MB, padrão 50)
    GET /relatorios                                   (relatórios PDF definidos em relatorios.json)
    GET /relatorio.pdf?relatorio=tid[&mes=2026-10][&recalcular=1]
    GET /relatorio.pdf?relatorio=tid&de=2026-10-26&ate=2026-10-30      (período livre, dias inteiros)
        mês corrente = PDF parcial gerado na hora; mês fechado = PDF oficial guardado no fechamento

mes: AAAA-MM (padrão: mês atual), ou de=AAAA-MM-DD&ate=AAAA-MM-DD em qualquer rota (período livre). Percentuais já cortados em 2 casas (99.99 = 99,99%).

Variáveis: DISP_DB (banco), SERVIDOR_IP (onde atender; API_HOST tem prioridade; padrão 0.0.0.0), API_PORT (padrão 8099),
           API_TOKEN (opcional: exige header "Authorization: Bearer <token>")
"""
import json
import math
import os
import re
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import disp  # noqa: E402

TOKEN = os.getenv("API_TOKEN")


def pct(f):
    return None if f is None else math.floor(round(f * 10000, 6)) / 100


def chave(texto):
    return re.sub(r"[^A-Z0-9]+", "_", (texto or "SEM_GRUPO").upper()).strip("_")


def nome_powerplant(nome, cliente):
    sigla = nome.split(" - ")[0].split("_")[0].strip()
    return f"{cliente} - {sigla}_POWERPLANT"


def nome_exibicao(nome, formato, cliente):
    if formato == "powerplant":
        return nome_powerplant(nome, cliente)
    if formato == "apos_on":            # "LINK - MPLS EBT ON SD_UHSO_ADM" -> "SD_UHSO_ADM"
        return nome.split(" ON ", 1)[-1].strip()
    return nome


def mes_padrao():
    return datetime.now(disp.TZ).strftime("%Y-%m")


def media(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def filtrar_prefixo(linhas, prefixo):
    """prefixo='GA,NE' -> só itens que começam com GA ou NE (sem diferenciar maiúsculas)."""
    ps = tuple(p.strip().upper() for p in (prefixo or "").split(",") if p.strip())
    return [l for l in linhas if l["item"].upper().startswith(ps)] if ps else linhas


def grupo_filtro(q):
    """grupo vazio, '*' ou o 'All' do Grafana = sem filtro."""
    g = (q.get("grupo") or "").strip()
    return None if g in ("", "*", "$__all", "All") else g


def chamados_por_objeto(conn, rel, mes):
    """{objeto_id: nº de chamados distintos} das quedas que tocam o período."""
    m_ini, m_fim = disp.limites_mes(mes)
    out = {}
    for r in conn.execute(
            "SELECT i.id, i.objeto_id, i.chamado FROM incidentes i JOIN objetos o ON o.id = i.objeto_id "
            "WHERE o.relatorio = ? AND i.chamado IS NOT NULL AND i.inicio < ? AND coalesce(i.fim, ?) > ?",
            (rel, m_fim, int(time.time()), m_ini)):
        if disp.situacao_expurgo(conn, r["id"])[0] != "total":
            out.setdefault(r["objeto_id"], set()).add(r["chamado"])
    return {k: len(v) for k, v in out.items()}


def disponibilidade(conn, q):
    rel = q["relatorio"]
    mes = q.get("mes") or mes_padrao()
    ano, m = mes[:4], mes[5:7]
    linhas = filtrar_prefixo(disp.calcular(conn, rel, mes, grupo=grupo_filtro(q)), q.get("prefixo"))
    cham = chamados_por_objeto(conn, rel, mes)
    if q.get("por") == "grupo":
        grupos = {}
        for l in linhas:
            grupos.setdefault(l["grupo"], []).append(l)
        out = [{"NAME": g or "(sem grupo)", "DISPONIBILIDADE": pct(media([x["disponibilidade"] for x in ls])),
                "OBJETOS": len(ls), "SEGUNDOS_FORA": sum(x["segundos_fora"] for x in ls),
                "SEGUNDOS_EXPURGO": sum(x["segundos_expurgo"] for x in ls),
                "INCIDENTES": sum(x["incidentes"] for x in ls),
                "CHAMADOS": sum(cham.get(x["objeto_id"], 0) for x in ls)} for g, ls in grupos.items()]
    else:
        fmt = q.get("formato")
        cliente = q.get("cliente", "ENGIE")
        out = [{"NAME": nome_exibicao(l["nome"], fmt, cliente),
                "ITEM": l["item"], "GRUPO": l["grupo"], "DESCRICAO": l.get("descricao"),
                "DISPONIBILIDADE": pct(l["disponibilidade"]),
                "SEGUNDOS_FORA": l["segundos_fora"], "SEGUNDOS_EXPURGO": l["segundos_expurgo"],
                "INCIDENTES": l["incidentes"], "CHAMADOS": cham.get(l["objeto_id"], 0)} for l in linhas]
    for r in out:
        r["MES"], r["ANO"] = int(m), int(ano)
    out.sort(key=lambda r: (r["DISPONIBILIDADE"] is None, r["DISPONIBILIDADE"] or 0, r["NAME"]))
    return out


def resumo(conn, q):
    """Uma linha só: média por relatório, por grupo e GERAL.
    Em relatórios de 'unidade_grupo' a unidade é o grupo (ex.: aplicação = média dos componentes)."""
    mes = q.get("mes") or mes_padrao()
    ano, m = mes[:4], mes[5:7]
    por_grupo = set(filter(None, q.get("unidade_grupo", "").split(",")))
    linha, todas_unidades = {"MES": int(m), "ANO": int(ano)}, []
    for rel in filter(None, q.get("relatorios", "").split(",")):
        linhas = disp.calcular(conn, rel, mes)
        grupos = disp.agregar(linhas)
        if rel in por_grupo:
            unidades = list(grupos.values())
        else:
            unidades = [l["disponibilidade"] for l in linhas]
            for g, v in grupos.items():
                linha[chave(g)] = pct(v)
        linha[chave(rel)] = pct(media(unidades))
        todas_unidades += unidades
    linha["GERAL"] = pct(media(todas_unidades))
    return [linha]


def incidentes(conn, q):
    rel, mes = q["relatorio"], q.get("mes") or mes_padrao()
    m_ini, m_fim = disp.limites_mes(mes)
    agora = int(time.time())
    sql = ("SELECT i.id, o.item, o.grupo, i.inicio, i.fim, i.problema, i.chamado, i.chamado_externo, i.causa "
           "FROM incidentes i JOIN objetos o ON o.id = i.objeto_id WHERE o.relatorio = ? AND i.inicio < ? "
           "AND coalesce(i.fim, ?) > ?")
    args = [rel, m_fim, agora, m_ini]
    if q.get("item"):
        sql += " AND o.item LIKE ?"
        args.append(f"%{q['item']}%")
    if grupo_filtro(q):
        sql += " AND o.grupo = ?"
        args.append(grupo_filtro(q))
    ordem = "DESC" if q.get("ordem") == "desc" else "ASC"
    fmt = lambda t: datetime.fromtimestamp(t, disp.TZ).strftime("%d/%m/%Y %H:%M:%S") if t else None
    out = []
    for r in conn.execute(sql + f" ORDER BY i.inicio {ordem}", args):
        cob, _ = disp.situacao_expurgo(conn, r["id"])
        if cob == "total" and q.get("expurgados") == "0":
            continue                    # expurgados=0 esconde as quedas desconsideradas por inteiro
        motivo = disp.descricao_expurgo(conn, r["id"]) if cob else None
        out.append({"ID": r["id"], "ITEM": r["item"], "GRUPO": r["grupo"], "INICIO": fmt(r["inicio"]),
                    "FIM": fmt(r["fim"]), "MINUTOS": int(((r["fim"] or agora) - r["inicio"]) // 60),
                    "PROBLEMA": r["problema"], "CHAMADO": r["chamado"], "CHAMADO_EXTERNO": r["chamado_externo"],
                    "CAUSA": r["causa"], "EXPURGO": cob, "MOTIVO_EXPURGO": motivo})
    return out


def data_hora(t):
    return datetime.fromtimestamp(t, disp.TZ).strftime("%d/%m/%Y %H:%M:%S") if t else None


def ultimo_resumo(conn, numero):
    r = conn.execute("SELECT texto, autor, criado_em FROM chamado_resumos WHERE chamado=? ORDER BY id DESC LIMIT 1",
                     (numero,)).fetchone()
    return {"TEXTO": r["texto"], "AUTOR": r["autor"], "EM": data_hora(r["criado_em"])} if r else None


def chamados(conn, q):
    """Chamados (sem repetir) ligados às quedas que tocam o período, com o resumo mais recente.
    relatorio=a,b filtra; sem_resumo=1 traz só os que ainda não têm resumo."""
    m_ini, m_fim = disp.limites_mes(q.get("mes") or mes_padrao())
    sql = ("SELECT i.chamado, o.relatorio, o.item FROM incidentes i JOIN objetos o ON o.id = i.objeto_id "
           "WHERE i.chamado IS NOT NULL AND i.chamado <> '' AND i.inicio < ? AND coalesce(i.fim, ?) > ?")
    args = [m_fim, int(time.time()), m_ini]
    rels = [r for r in (q.get("relatorio") or "").split(",") if r.strip()]
    if rels:
        sql += f" AND o.relatorio IN ({','.join('?' * len(rels))})"
        args += [r.strip() for r in rels]
    juntos = {}
    for r in conn.execute(sql, args):
        j = juntos.setdefault(r["chamado"], {"relatorios": set(), "itens": set(), "quedas": 0})
        j["relatorios"].add(r["relatorio"])
        j["itens"].add(r["item"])
        j["quedas"] += 1
    out = []
    for numero, j in juntos.items():
        c = conn.execute("SELECT titulo, status, encerrado, aberto_em, encerrado_em FROM chamados WHERE numero=?",
                         (numero,)).fetchone()
        res = ultimo_resumo(conn, numero)
        if q.get("sem_resumo") == "1" and res:
            continue
        out.append({"CHAMADO": numero, "TITULO": c and c["titulo"], "STATUS": c and c["status"],
                    "ENCERRADO": bool(c and c["encerrado"]), "ABERTO_EM": data_hora(c and c["aberto_em"]),
                    "ENCERRADO_EM": data_hora(c and c["encerrado_em"]), "RELATORIOS": sorted(j["relatorios"]),
                    "ITENS": sorted(j["itens"]), "QUEDAS": j["quedas"], "RESUMO": res})
    out.sort(key=lambda r: r["CHAMADO"])
    if q.get("atividades") == "1":          # todos os chamados já com as ações prontas para resumir
        for r in out:
            a = atividades(conn, r["CHAMADO"], so_analista=q.get("analista") == "1")
            r["TOTAL_ATIVIDADES"], r["ATIVIDADES"] = a["TOTAL"], a["TEXTO"]
    return out


def texto_atividades(d, chave="TEXTO"):
    return (f"Chamado {d['CHAMADO']}" + (f" - {d['TITULO']}" if d["TITULO"] else "") + "\n\n"
            + (d[chave] or "(sem atividades registradas)") + "\n")


def chamado(conn, numero):
    """Tudo o que a IA precisa para resumir: dados do TOPdesk, ações dos analistas, quedas ligadas e resumos."""
    quedas = conn.execute(
        "SELECT i.id, o.relatorio, o.item, o.grupo, i.inicio, i.fim, i.problema, i.chamado_externo, i.causa "
        "FROM incidentes i JOIN objetos o ON o.id = i.objeto_id WHERE i.chamado=? ORDER BY i.inicio", (numero,)).fetchall()
    c = conn.execute("SELECT * FROM chamados WHERE numero=?", (numero,)).fetchone()
    if not quedas and not c:
        return None
    return {"CHAMADO": numero, "TITULO": c and c["titulo"], "STATUS": c and c["status"],
            "ENCERRADO": bool(c and c["encerrado"]), "ABERTO_EM": data_hora(c and c["aberto_em"]),
            "ENCERRADO_EM": data_hora(c and c["encerrado_em"]),
            "ACOES": [{"EM": data_hora(a["clock"]), "AUTOR": a["autor"], "ANALISTA": bool(a["analista"]),
                       "TEXTO": a["texto"]}
                      for a in conn.execute("SELECT * FROM chamado_acoes WHERE chamado=? ORDER BY clock", (numero,))],
            "QUEDAS": [{"ID": r["id"], "RELATORIO": r["relatorio"], "ITEM": r["item"], "GRUPO": r["grupo"],
                        "INICIO": data_hora(r["inicio"]), "FIM": data_hora(r["fim"]), "PROBLEMA": r["problema"],
                        "CHAMADO_EXTERNO": r["chamado_externo"], "CAUSA": r["causa"],
                        "EXPURGO": disp.situacao_expurgo(conn, r["id"])[0]} for r in quedas],
            "RESUMO": ultimo_resumo(conn, numero),
            "RESUMOS_ANTERIORES": conn.execute("SELECT count(*) FROM chamado_resumos WHERE chamado=?",
                                               (numero,)).fetchone()[0]}


def atividades(conn, numero, so_analista=False):
    """Só as ações do chamado, em ordem, num texto pronto para a IA resumir. None se o chamado não existe."""
    c = conn.execute("SELECT titulo FROM chamados WHERE numero=?", (numero,)).fetchone()
    if not c and not conn.execute("SELECT 1 FROM incidentes WHERE chamado=? LIMIT 1", (numero,)).fetchone():
        return None
    sql = "SELECT clock, autor, analista, texto FROM chamado_acoes WHERE chamado=? AND trim(coalesce(texto,'')) <> ''"
    if so_analista:
        sql += " AND analista=1"
    blocos = [f"[{data_hora(a['clock']) or 'sem data'}] {a['autor'] or '-'} "
              f"({'analista' if a['analista'] else 'solicitante/sistema'}):\n{a['texto'].strip()}"
              for a in conn.execute(sql + " ORDER BY clock, id", (numero,))]
    return {"CHAMADO": numero, "TITULO": c and c["titulo"], "TOTAL": len(blocos), "TEXTO": "\n\n".join(blocos)}


MAX_RESUMO = 20000


def gravar_resumo(conn, numero, corpo, commit=True):
    texto = corpo.get("resumo") if isinstance(corpo, dict) else None
    texto = texto.strip() if isinstance(texto, str) else ""
    if not texto:
        raise ValueError('envie {"resumo": "..."}')
    if len(texto) > MAX_RESUMO:
        raise ValueError(f"resumo com mais de {MAX_RESUMO} caracteres")
    existe = conn.execute("SELECT 1 FROM chamados WHERE numero=? UNION ALL "
                          "SELECT 1 FROM incidentes WHERE chamado=? LIMIT 1", (numero, numero)).fetchone()
    if not existe:
        return None
    autor = str(corpo.get("autor") or "ia")[:100]
    cur = conn.execute("INSERT INTO chamado_resumos (chamado, texto, autor) VALUES (?,?,?)", (numero, texto, autor))
    if commit:
        conn.commit()
    return {"ok": True, "ID": cur.lastrowid, "CHAMADO": numero, "RESUMO": ultimo_resumo(conn, numero)}


MAX_CORPO_LOTE = int(float(os.getenv("API_MAX_CORPO_MB") or 50) * 1024 * 1024)   # sem limite de quantidade, só de tamanho


def gravar_resumos(conn, corpo):
    """Vários de uma vez: {"autor": "ia", "resumos": [{"chamado": "...", "resumo": "...", "autor"?: "..."}]}
    (ou a lista direto). Cada item vale por si: os bons são gravados e os ruins voltam em ERROS."""
    lista = corpo.get("resumos") if isinstance(corpo, dict) else corpo
    if not isinstance(lista, list) or not lista:
        raise ValueError('envie {"resumos": [{"chamado": "...", "resumo": "..."}]}')
    padrao = corpo.get("autor") if isinstance(corpo, dict) else None
    gravados, erros = [], []
    try:
        for pos, item in enumerate(lista):
            numero = str(item.get("chamado") or "").strip() if isinstance(item, dict) else ""
            if not numero:
                erros.append({"POSICAO": pos, "CHAMADO": None, "ERRO": "faltou o campo chamado"})
                continue
            try:
                r = gravar_resumo(conn, numero, {"resumo": item.get("resumo"),
                                                 "autor": item.get("autor") or padrao}, commit=False)
            except ValueError as e:
                erros.append({"POSICAO": pos, "CHAMADO": numero, "ERRO": str(e)})
                continue
            if r:
                gravados.append({"CHAMADO": numero, "ID": r["ID"]})
            else:
                erros.append({"POSICAO": pos, "CHAMADO": numero, "ERRO": "chamado não encontrado"})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"ok": not erros, "GRAVADOS": gravados, "ERROS": erros}


def relatorios_definidos(conn, q):
    import relatorio
    return [{"ID": k, "TITULO": v["titulo"], "CLIENTE": v.get("cliente")} for k, v in relatorio.definicoes().items()]


ROTAS = {"/disponibilidade": disponibilidade, "/resumo": resumo, "/incidentes": incidentes,
         "/chamados": chamados, "/relatorios": relatorios_definidos}
ROTA_CHAMADO = re.compile(r"/chamados/([^/]+)")
ROTA_ATIVIDADES = re.compile(r"/chamados/([^/]+)/atividades")
ROTA_RESUMO = re.compile(r"/chamados/([^/]+)/resumo")


class Handler(BaseHTTPRequestHandler):
    def responder(self, codigo, corpo):
        b = json.dumps(corpo, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def responder_texto(self, texto):
        b = texto.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def responder_pdf(self, conteudo, nome):
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(nome)}")
        self.send_header("Content-Length", str(len(conteudo)))
        self.end_headers()
        self.wfile.write(conteudo)

    def pdf(self, q):
        import relatorio
        rid = q["relatorio"]
        mes = q.get("mes") or mes_padrao()
        if q.get("de") or q.get("ate"):          # período livre: de=AAAA-MM-DD&ate=AAAA-MM-DD
            if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", q.get(k) or "") for k in ("de", "ate")):
                raise ValueError("de e ate devem ser AAAA-MM-DD")
            mes = f"{q['de']}..{q['ate']}"
        conn = disp.conectar()
        try:
            oficial = None if (q.get("recalcular") or disp.periodo_livre(mes)) else relatorio.pdf_oficial(conn, rid, mes)
            if oficial:
                return self.responder_pdf(oficial.read_bytes(), oficial.name)
            conteudo, nome, _ = relatorio.gerar(conn, rid, mes)
            self.responder_pdf(conteudo, nome)
        finally:
            conn.close()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/saude":
            return self.responder(200, {"ok": True})
        if TOKEN and self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.responder(401, {"erro": "não autorizado"})
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if u.path == "/relatorio.pdf":
            try:
                if q.get("mes") and not re.fullmatch(r"\d{4}-\d{2}", q["mes"]):
                    raise ValueError("mes deve ser AAAA-MM")
                return self.pdf(q)
            except KeyError as e:
                return self.responder(400, {"erro": f"parâmetro/relatório inválido: {e.args[0]}"})
            except Exception as e:  # noqa: BLE001
                return self.responder(500, {"erro": str(e)})
        m = ROTA_ATIVIDADES.fullmatch(u.path)
        if m:
            conn = disp.conectar()
            try:
                d = atividades(conn, unquote(m.group(1)), so_analista=q.get("analista") == "1")
            finally:
                conn.close()
            if not d:
                return self.responder(404, {"erro": "chamado não encontrado"})
            if q.get("formato") == "texto":
                return self.responder_texto(texto_atividades(d))
            return self.responder(200, d)
        m = ROTA_CHAMADO.fullmatch(u.path)
        if m:
            conn = disp.conectar()
            try:
                d = chamado(conn, unquote(m.group(1)))
            finally:
                conn.close()
            return self.responder(200, d) if d else self.responder(404, {"erro": "chamado não encontrado"})
        rota = ROTAS.get(u.path)
        if not rota:
            return self.responder(404, {"erro": "rota inexistente", "rotas": sorted(ROTAS) + ["/relatorio.pdf"]})
        try:
            if q.get("mes") and not re.fullmatch(r"\d{4}-\d{2}", q["mes"]):
                raise ValueError("mes deve ser AAAA-MM")
            if q.get("de") and q.get("ate"):         # período livre (ex.: seletor de tempo do Grafana)
                if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", q[k]) for k in ("de", "ate")):
                    raise ValueError("de e ate devem ser AAAA-MM-DD")
                q["mes"] = f"{q['de']}..{q['ate']}"
            conn = disp.conectar()
            try:
                d = rota(conn, q)
                if u.path == "/chamados" and q.get("atividades") == "1" and q.get("formato") == "texto":
                    sep = "\n" + "=" * 60 + "\n\n"
                    return self.responder_texto(sep.join(texto_atividades(r, "ATIVIDADES") for r in d)
                                                or "(nenhum chamado no período)\n")
                self.responder(200, d)
            finally:
                conn.close()
        except KeyError as e:
            self.responder(400, {"erro": f"parâmetro obrigatório: {e.args[0]}"})
        except Exception as e:  # noqa: BLE001
            self.responder(500, {"erro": str(e)})

    def do_POST(self):
        """Única escrita da API: o resumo do chamado. Exige API_TOKEN configurado (sem token, escrita fica desligada)."""
        u = urlparse(self.path)
        m = ROTA_RESUMO.fullmatch(u.path)
        lote = u.path == "/chamados/resumos"
        if not m and not lote:
            return self.responder(404, {"erro": "rota inexistente",
                                        "rotas": ["/chamados/<numero>/resumo", "/chamados/resumos"]})
        if not TOKEN:
            return self.responder(403, {"erro": "defina API_TOKEN no servidor para liberar o envio de resumos"})
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.responder(401, {"erro": "não autorizado"})
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
            limite = MAX_CORPO_LOTE if lote else MAX_RESUMO * 4 + 1024
            if tamanho > limite:
                return self.responder(413, {"erro": f"corpo grande demais (máximo {limite // 1024} KB"
                                                    + ("; aumente API_MAX_CORPO_MB ou divida em partes)" if lote else ")")})
            corpo = json.loads(self.rfile.read(tamanho) or b"{}")
        except (ValueError, UnicodeDecodeError):
            return self.responder(400, {"erro": "corpo deve ser JSON"})
        try:
            conn = disp.conectar()
            try:
                r = gravar_resumos(conn, corpo) if lote else gravar_resumo(conn, unquote(m.group(1)), corpo)
            finally:
                conn.close()
        except ValueError as e:
            return self.responder(400, {"erro": str(e)})
        except Exception as e:  # noqa: BLE001
            return self.responder(500, {"erro": str(e)})
        if lote:
            return self.responder(200, r)
        return self.responder(201, r) if r else self.responder(404, {"erro": "chamado não encontrado"})

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")


if __name__ == "__main__":
    host = os.getenv("API_HOST") or os.getenv("SERVIDOR_IP") or "0.0.0.0"
    porta = int(os.getenv("API_PORT", "8099"))
    print(f"API de disponibilidade em http://{host}:{porta} (banco: {os.getenv('DISP_DB', 'disponibilidade.db')})")
    ThreadingHTTPServer((host, porta), Handler).serve_forever()

"""
Dashboard do Grafana para uma medição qualquer (resumo, operadoras/grupos, itens, quedas), com os
mesmos blocos dos dashboards prontos (grafana/comum.py). Usado pelo painel: Monitorar hosts → Dashboard.

comum.py e modelo_base_TID.json ficam em <instalação>/grafana/lib (o instalar.py copia) ou, no
repositório, em ../grafana.
"""
import importlib.util
import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent
LUGARES = [BASE / "grafana" / "lib", BASE.parent / "grafana"]


def _comum():
    for pasta in LUGARES:
        arq = pasta / "comum.py"
        if arq.exists() and (pasta / "modelo_base_TID.json").exists():
            spec = importlib.util.spec_from_file_location("grafana_comum", arq)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
    raise SystemExit("modelo dos dashboards não encontrado: rode o instalar.sh de novo (ele copia grafana/lib)")


def gerar(relatorio, titulo, api_url):
    """JSON do dashboard (dict). api_url = http://IP:8099 (o Grafana chama a API direto)."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,60}", relatorio or ""):
        raise SystemExit("medição inválida")
    c = _comum()
    rel = f"relatorio={relatorio}"
    grupos = """<div class="ops">
{{#each data}}
  <div class="op {{classe DISPONIBILIDADE}}">
    <div class="n" title="{{NAME}}">{{NAME}}</div>
    <div class="v">{{pct DISPONIBILIDADE}}</div>
    <div class="s">{{OBJETOS}} item(ns) · {{INCIDENTES}} queda(s) · {{CHAMADOS}} chamado(s) · fora {{dur SEGUNDOS_FORA}}</div>
  </div>
{{/each}}
</div>
<div class="legenda">Média simples dos itens de cada grupo · verde 100% · laranja abaixo de 100% e dentro da meta de 99,90% · vermelho abaixo da meta</div>"""
    el = {
        "panel-1": c.painel(1, "Resumo", f"{c.API}/disponibilidade?{rel}&{c.PER}",
                            c.resumo_kpis("Disponibilidade geral", "itens", "na medição " + relatorio)),
        "panel-2": c.painel(2, "Disponibilidade por grupo", f"{c.API}/disponibilidade?{rel}&{c.PER}&por=grupo", grupos,
                            "Pior grupo primeiro"),
        "panel-3": c.painel(3, "Itens", f"{c.API}/disponibilidade?{rel}&{c.PER}", c.tabela("Item", "Descrição", "DESCRICAO"),
                            "Pior item primeiro. Tempo fora já descontados os expurgos aprovados."),
        "panel-4": c.painel(4, "Quedas no período", f"{c.API}/incidentes?{rel}&{c.PER}&ordem=desc", c.QUEDAS,
                            "Mais recentes primeiro"),
    }
    layout = [c.item("panel-1", 0, 0, 24, 5), c.item("panel-2", 0, 5, 24, 8),
              c.item("panel-3", 0, 13, 14, 24), c.item("panel-4", 14, 13, 10, 24)]
    d = c.dashboard(f"engie-disp-{relatorio}", f"ENGIE - Disponibilidade {titulo or relatorio}",
                    f"Medição {relatorio} (gerado pelo painel)", ["ENGIE", "disponibilidade", relatorio, "sqlite"],
                    el, layout, [])
    return json.loads(json.dumps(d).replace(c.API, api_url.rstrip("/")))

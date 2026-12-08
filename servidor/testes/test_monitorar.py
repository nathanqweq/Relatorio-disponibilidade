"""Monitorar hosts pelo painel: tags gravadas no Zabbix e dashboard gerado.  python3 -m pytest -q testes/test_monitorar.py"""
import json

import pytest

import dashboard_medicao
import zabbix_marcar as zm


class ZabbixFalso:
    """Host 10 com uma trigger própria (100) e uma herdada (101) do template 50 (trigger 200)."""

    def __init__(self):
        self.chamadas = []
        self.trs = {
            "100": {"triggerid": "100", "description": "Ping fora", "templateid": "0", "priority": "4", "status": "0",
                    "expression": "max(/HOST-A/icmpping,#3)=0", "recovery_mode": "0", "recovery_expression": "",
                    "tags": [{"tag": "scope", "value": "availability"}],
                    "hosts": [{"hostid": "10", "host": "HOST-A", "name": "Host A", "status": "0"}]},
            "101": {"triggerid": "101", "description": "Unavailable by ICMP ping", "templateid": "200", "priority": "4",
                    "status": "0", "expression": "max(/HOST-A/icmpping,#3)=0", "recovery_mode": "0",
                    "recovery_expression": "", "type": "0", "manual_close": "1",
                    "tags": [{"tag": "relatorio", "value": "links-internet"}],
                    "hosts": [{"hostid": "10", "host": "HOST-A", "name": "Host A", "status": "0"}]},
            "200": {"triggerid": "200", "description": "Unavailable by ICMP ping", "templateid": "0",
                    "tags": [{"tag": "relatorio", "value": "links-internet"}, {"tag": "scope", "value": "x"}],
                    "hosts": [{"hostid": "50", "host": "TPL", "name": "Template ICMP"}]},
        }

    def call(self, metodo, p):
        self.chamadas.append((metodo, p))
        if metodo == "host.get":
            if p.get("countOutput"):
                return "7"
            return [{"hostid": "10", "host": "HOST-A", "name": "Host A", "status": "0",
                     "tags": [{"tag": "grupo", "value": "OI"}], "parentTemplates": [{"templateid": "50", "name": "Template ICMP"}]}]
        if metodo == "trigger.get":
            if p.get("triggerids"):
                return [self.trs[t] for t in p["triggerids"] if t in self.trs]
            if p.get("tags"):           # cópias já feitas (tag disponibilidade)
                return [t for t in self.trs.values() if any(x["tag"] == zm.TAG_COPIA for x in t["tags"])]
            return [self.trs["100"], self.trs["101"]]
        return {"ok": metodo}


def test_busca_e_triggers():
    z = ZabbixFalso()
    h = zm.buscar_hosts(z, "host")
    assert h == [{"hostid": "10", "host": "HOST-A", "nome": "Host A", "ativo": True, "templates": ["Template ICMP"], "grupo": "OI"}]
    with pytest.raises(zm.ErroMarcar):
        zm.buscar_hosts(z, "a")
    trs = {t["triggerid"]: t for t in zm.triggers_do_host(z, "10")}
    assert not trs["100"]["herdada"] and trs["100"]["template"] is None and trs["100"]["severidade"] == "Alta"
    assert trs["101"]["herdada"] and trs["101"]["template"] == "Template ICMP" and trs["101"]["medicoes"] == ["links-internet"]


def test_tags_mantem_as_outras_e_somam_medicao():
    ex = [{"tag": "scope", "value": "a"}, {"tag": "relatorio", "value": "x"}, {"tag": "item", "value": "velho"}]
    t = zm.montar_tags(ex, "y", "novo", "")
    assert t == [{"tag": "scope", "value": "a"}, {"tag": "relatorio", "value": "x"}, {"tag": "relatorio", "value": "y"},
                 {"tag": "item", "value": "novo"}]
    assert zm.montar_tags(ex, "x", "", "OI").count({"tag": "relatorio", "value": "x"}) == 1


def test_plano_trigger_do_host_e_aplicar():
    z = ZabbixFalso()
    p = zm.plano(z, "100", "trigger", "firewalls-sci", "", "GERAL")
    assert p["metodo"] == "trigger.update" and p["params"]["triggerid"] == "100"
    assert {"tag": "scope", "value": "availability"} in p["params"]["tags"]
    assert {"tag": "relatorio", "value": "firewalls-sci"} in p["params"]["tags"]
    assert not any(m in ("trigger.update", "trigger.create") for m, _ in z.chamadas)       # plano não grava
    zm.aplicar(z, p)
    assert z.chamadas[-1] == ("trigger.update", p["params"])
    with pytest.raises(zm.ErroMarcar):
        zm.plano(z, "101", "trigger", "x")          # herdada não pode mudar no host


def test_plano_template_e_copia():
    z = ZabbixFalso()
    p = zm.plano(z, "101", "template", "links-mpls", "", "")
    assert p["params"]["triggerid"] == "200" and {"tag": "item", "value": "{HOST.NAME}"} in p["params"]["tags"]
    assert any("7 host(s)" in a for a in p["avisos"])
    c = zm.plano(z, "101", "copia", "tid-usinas", "", "GERACAO")
    assert c["metodo"] == "trigger.create" and c["params"]["expression"] == "max(/HOST-A/icmpping,#3)=0"
    assert c["params"]["description"] == "Unavailable by ICMP ping (disponibilidade)"
    assert {"tag": "item", "value": "Host A"} in c["params"]["tags"] and {"tag": zm.TAG_COPIA, "value": "copia"} in c["params"]["tags"]
    assert "recovery_expression" not in c["params"] and c["params"]["manual_close"] == "1"
    # cópia já existente para a mesma medição não é criada de novo
    z.trs["300"] = dict(c["params"], triggerid="300", templateid="0", hosts=z.trs["101"]["hosts"])
    with pytest.raises(zm.ErroMarcar, match="já existe"):
        zm.plano(z, "101", "copia", "tid-usinas")
    with pytest.raises(zm.ErroMarcar):
        zm.plano(z, "100", "template", "x")
    with pytest.raises(zm.ErroMarcar):
        zm.plano(z, "100", "trigger", "Maiúscula")


def test_dashboard_da_medicao():
    d = dashboard_medicao.gerar("links-novos", "Links Novos", "http://10.1.2.3:8099")
    texto = json.dumps(d)
    assert d["metadata"]["name"] == "engie-disp-links-novos" and "Links Novos" in d["spec"]["title"]
    assert "__API_URL__" not in texto and "http://10.1.2.3:8099/disponibilidade?relatorio=links-novos" in texto
    assert "http://10.1.2.3:8099/incidentes?relatorio=links-novos" in texto
    with pytest.raises(SystemExit):
        dashboard_medicao.gerar("../x", "", "http://h")

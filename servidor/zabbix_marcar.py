"""
Inclui hosts na medição pelo painel: procura hosts e triggers no Zabbix e grava as tags que o
sync-objetos lê (relatorio, item, grupo). Sempre em dois passos: plano() mostra o que vai mudar,
aplicar() executa o mesmo plano.

Modos
  trigger   trigger própria do host: as tags vão nela (trigger.update)
  template  trigger herdada: as tags vão na trigger do template de origem, e todos os hosts
            do template entram na medição (item={HOST.NAME} por padrão)
  copia     trigger herdada: cria no host uma trigger própria com a mesma condição e as tags
            (o Zabbix não deixa mudar tags de trigger herdada no host)

As funções recebem um objeto com .call(metodo, params), como disp.Zabbix, para os testes
poderem usar um Zabbix falso.
"""
import re

TAGS_MEDICAO = ("relatorio", "item", "grupo")
TAG_COPIA = "disponibilidade"          # marca as triggers criadas por aqui (para filtrar em ações do Zabbix)
REL_RX = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}")
SEVERIDADES = ["Não classificada", "Informação", "Aviso", "Média", "Alta", "Desastre"]
CAMPOS_COPIA = ("expression", "recovery_mode", "recovery_expression", "priority", "type", "manual_close",
                "opdata", "comments", "event_name")


class ErroMarcar(Exception):
    """Pedido inválido: vira mensagem para o usuário do painel."""


def buscar_hosts(zbx, texto, limite=50):
    texto = (texto or "").strip()
    if len(texto) < 2:
        raise ErroMarcar("digite ao menos 2 letras do nome do host")
    hosts = zbx.call("host.get", {
        "output": ["hostid", "host", "name", "status"], "search": {"name": texto, "host": texto},
        "searchByAny": True, "sortfield": "name", "limit": limite,
        "selectTags": "extend", "selectParentTemplates": ["templateid", "name"]})
    return [{"hostid": h["hostid"], "host": h["host"], "nome": h["name"], "ativo": h.get("status") == "0",
             "templates": sorted(t["name"] for t in h.get("parentTemplates") or []),
             "grupo": next((t.get("value") for t in h.get("tags") or [] if t["tag"] == "grupo"), None)}
            for h in hosts]


def _origem(zbx, templateid):
    """Sobe a herança até a trigger que não é herdada (template de cima); é nela que as tags podem mudar."""
    atual, vistos = templateid, set()
    while atual and atual != "0" and atual not in vistos:
        vistos.add(atual)
        r = zbx.call("trigger.get", {"output": ["triggerid", "description", "templateid"], "triggerids": [atual],
                                     "selectHosts": ["hostid", "host", "name"], "selectTags": "extend"})
        if not r:
            return None
        t = r[0]
        if t.get("templateid", "0") in ("0", None, ""):
            host = (t.get("hosts") or [{}])[0]
            return {"triggerid": t["triggerid"], "templateid": host.get("hostid"), "template": host.get("name"),
                    "tags": t.get("tags") or []}
        atual = t["templateid"]
    return None


def medicoes(tags):
    return [t.get("value", "") for t in tags or [] if t["tag"] == "relatorio" and t.get("value")]


def triggers_do_host(zbx, hostid):
    trs = zbx.call("trigger.get", {
        "output": ["triggerid", "description", "priority", "status", "templateid", "expression"],
        "hostids": [str(hostid)], "expandDescription": True, "expandExpression": True, "selectTags": "extend",
        "sortfield": "description"})
    origens = {}
    out = []
    for t in trs:
        herdada = t.get("templateid", "0") not in ("0", None, "")
        o = None
        if herdada:
            if t["templateid"] not in origens:
                origens[t["templateid"]] = _origem(zbx, t["templateid"])
            o = origens[t["templateid"]]
        p = int(t.get("priority") or 0)
        out.append({"triggerid": t["triggerid"], "descricao": t["description"], "expressao": t.get("expression"),
                    "severidade": SEVERIDADES[p] if 0 <= p < len(SEVERIDADES) else str(p),
                    "ativa": t.get("status") == "0", "herdada": herdada,
                    "template": o and o["template"], "medicoes": medicoes(t.get("tags")),
                    "medicoes_template": medicoes(o["tags"]) if o else [],
                    "copia": any(x["tag"] == TAG_COPIA for x in t.get("tags") or []),
                    "tags": [{"tag": x["tag"], "value": x.get("value", "")} for x in t.get("tags") or []]})
    return out


def validar(relatorio, item, grupo):
    relatorio = (relatorio or "").strip()
    if not REL_RX.fullmatch(relatorio):
        raise ErroMarcar("medição: use letras minúsculas, números, - e _ (ex.: tid-usinas)")
    out = [relatorio]
    for rotulo, v in (("item", item), ("grupo", grupo)):
        v = (v or "").strip()
        if len(v) > 200 or re.search(r"[\x00-\x1f\x7f]", v):
            raise ErroMarcar(f"{rotulo}: até 200 caracteres, sem quebras de linha")
        out.append(v)
    return out


def montar_tags(existentes, relatorio, item, grupo, extra=()):
    """Mantém as tags que não são da medição; relatorio soma (uma trigger pode estar em várias medições);
    item e grupo são trocados (vazio = sem a tag: item vira o nome do host, grupo vem da tag do host)."""
    outras = [{"tag": t["tag"], "value": t.get("value", "")} for t in existentes or []
              if t["tag"] not in TAGS_MEDICAO and t["tag"] not in {x["tag"] for x in extra}]
    rels = [{"tag": "relatorio", "value": v} for v in medicoes(existentes) if v != relatorio]
    novas = rels + [{"tag": "relatorio", "value": relatorio}]
    if item:
        novas.append({"tag": "item", "value": item})
    if grupo:
        novas.append({"tag": "grupo", "value": grupo})
    return outras + novas + list(extra)


def _trigger(zbx, triggerid):
    r = zbx.call("trigger.get", {
        "output": ["triggerid", "description", "templateid", *CAMPOS_COPIA], "triggerids": [str(triggerid)],
        "expandExpression": True, "selectTags": "extend", "selectHosts": ["hostid", "host", "name", "status"]})
    if not r:
        raise ErroMarcar("trigger não encontrada no Zabbix (o token enxerga esse host?)")
    return r[0]


def plano(zbx, triggerid, modo, relatorio, item="", grupo=""):
    """{"metodo", "params", "resumo": [linhas], "avisos": [linhas]}: nada é gravado aqui."""
    relatorio, item, grupo = validar(relatorio, item, grupo)
    t = _trigger(zbx, triggerid)
    host = (t.get("hosts") or [{}])[0]
    herdada = t.get("templateid", "0") not in ("0", None, "")
    avisos = []
    if modo == "trigger":
        if herdada:
            raise ErroMarcar("esta trigger vem de um template: escolha marcar o template ou criar uma trigger no host")
        if relatorio in medicoes(t.get("tags")):
            avisos.append(f"A trigger já está na medição {relatorio}: só item e grupo serão atualizados.")
        tags = montar_tags(t.get("tags"), relatorio, item, grupo)
        params = {"triggerid": t["triggerid"], "tags": tags}
        resumo = [f"Atualizar as tags da trigger \"{t['description']}\" do host {host.get('name')}."]
        metodo = "trigger.update"
    elif modo == "template":
        if not herdada:
            raise ErroMarcar("esta trigger é do próprio host: marque a trigger direto")
        o = _origem(zbx, t["templateid"])
        if not o:
            raise ErroMarcar("não achei a trigger do template de origem")
        n = zbx.call("host.get", {"templateids": [o["templateid"]], "countOutput": True})
        item = item or "{HOST.NAME}"
        if relatorio in medicoes(o["tags"]):
            avisos.append(f"A trigger do template já está na medição {relatorio}: só item e grupo serão atualizados.")
        avisos.append(f"Todos os hosts ligados ao template {o['template']} ({n} host(s) direto) entram na medição "
                      f"{relatorio}, um item por host.")
        params = {"triggerid": o["triggerid"], "tags": montar_tags(o["tags"], relatorio, item, grupo)}
        resumo = [f"Atualizar as tags da trigger \"{t['description']}\" no template {o['template']}."]
        metodo = "trigger.update"
    elif modo == "copia":
        if re.search(r"\{\d+\}", t.get("expression", "") + t.get("recovery_expression", "")):
            raise ErroMarcar("não consegui ler a expressão da trigger para copiar: use a opção do template")
        iguais = zbx.call("trigger.get", {"output": ["triggerid", "description"], "hostids": [host.get("hostid")],
                                          "tags": [{"tag": TAG_COPIA, "operator": 4}], "expandExpression": True,
                                          "selectTags": "extend", "filter": {}})
        for x in iguais:
            if relatorio in medicoes(x.get("tags")) and x.get("description", "").startswith(t["description"]):
                raise ErroMarcar(f"já existe uma cópia desta trigger na medição {relatorio}: \"{x['description']}\"")
        item = item or host.get("name", "")
        params = {k: t[k] for k in CAMPOS_COPIA if t.get(k) not in (None, "")}
        params["description"] = f"{t['description']} (disponibilidade)"
        params["tags"] = montar_tags([], relatorio, item, grupo, extra=[{"tag": TAG_COPIA, "value": "copia"}])
        resumo = [f"Criar no host {host.get('name')} a trigger \"{params['description']}\" com a mesma condição."]
        avisos.append("A cópia abre um problema a mais no Zabbix para a mesma queda. Se as ações de notificação "
                      f"pegarem todas as triggers, exclua as que têm a tag {TAG_COPIA}=copia para não avisar em dobro.")
        metodo = "trigger.create"
    else:
        raise ErroMarcar("modo inválido")
    if host.get("status") not in (None, "0"):
        avisos.append(f"O host {host.get('name')} está desativado no Zabbix: não haverá quedas até ele ser ativado.")
    tags_txt = ", ".join(f"{x['tag']}={x['value']}" for x in params["tags"] if x["tag"] in TAGS_MEDICAO + (TAG_COPIA,))
    resumo.append(f"Tags: {tags_txt}")
    if not item:
        resumo.append(f"Sem a tag item: o item aparece com o nome do host ({host.get('name')}).")
    if not grupo:
        resumo.append("Sem a tag grupo: vale a tag grupo do host, se houver.")
    return {"metodo": metodo, "params": params, "resumo": resumo, "avisos": avisos,
            "host": host.get("name"), "relatorio": relatorio, "item": item or host.get("name"), "modo": modo}


def aplicar(zbx, p):
    return zbx.call(p["metodo"], p["params"])

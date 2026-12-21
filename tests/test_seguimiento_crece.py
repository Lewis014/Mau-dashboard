"""El seguimiento automatico de Crece (n8n/crece/build_flujo.py, flujo «Seguimiento»): que se arme
sin nada de MAU, que marque antes de mandar y que su codigo decida bien a quien escribir.

Se salta si no estan el V4 ni el «Re-engagement Follow-up» de MAU al lado del repo
(contatech-aegis), y las pruebas de codigo, si no hay Node. No llama a n8n ni a Chatwoot. Su SQL
no se corre aqui, porque necesita Postgres: se revisa su texto.
"""
import importlib.util
import json
import re
import shutil
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest

from conftest import RAIZ as _RAIZ

RAIZ = Path(_RAIZ)
_spec = importlib.util.spec_from_file_location("build_flujo_seg", RAIZ / "n8n" / "crece" / "build_flujo.py")
b = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b)

pytestmark = pytest.mark.skipif(not (b.V4_POR_DEFECTO.is_file() and b.REENGANCHE_POR_DEFECTO.is_file()),
                                reason="no estan los flujos de MAU en contatech-aegis")
NODE = shutil.which("node")
con_node = pytest.mark.skipif(not NODE, reason="no hay Node")
HARNES = RAIZ / "tests" / "n8n_codigo.js"
CREDS = {"cred_postgres": "pg-crece", "cred_chatwoot": "cw-crece", "cred_anthropic": "an-crece",
         "cred_openai": "oa-crece"}
MENSAJES = b.PERFIL.SEGUIMIENTO_MENSAJES
ESPERA = b.PERFIL.SEGUIMIENTO_ESPERA_HORAS
# 15:00 en Lima.
AHORA = "2026-12-20T20:00:00Z"
AHORA_S = 1797796800


def _args(**cambios) -> Namespace:
    a = {"cuenta": 6, "bandeja": 7, "agenda": "https://agenda.example.com/crece", **CREDS}
    a.update(cambios)
    return Namespace(**a)


@pytest.fixture(scope="module")
def mau():
    return b.cargar_v4(b.V4_POR_DEFECTO), b.cargar_reenganche(b.REENGANCHE_POR_DEFECTO)


def _guardar(wf, carpeta):
    ruta = carpeta / b.ARCHIVO_SEGUIMIENTO
    ruta.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    return ruta


@pytest.fixture(scope="module")
def seguimiento(mau, tmp_path_factory):
    wf, pendientes = b.construir_seguimiento(_args(), *mau)
    assert pendientes == []
    return wf, _guardar(wf, tmp_path_factory.mktemp("seguimiento"))


def _nodo(wf, nombre):
    return next(n for n in wf["nodes"] if n["name"] == nombre)


def _correr(ruta, nombre, datos, tmp_path) -> dict:
    archivo = tmp_path / "datos.json"
    archivo.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    p = subprocess.run([NODE, str(HARNES), str(ruta), nombre, str(archivo)],
                       capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


# ── El armado ────────────────────────────────────────────────────────────────────────────

def test_el_seguimiento_pasa_la_revision(seguimiento, mau):
    wf, _ = seguimiento
    assert b.revisar_seguimiento(wf, *mau) == []
    assert wf["name"] == "Seguimiento por WhatsApp — Crece Group"
    assert wf["active"] is False
    assert wf["id"] not in b.FLUJOS_MAU and wf["id"] != b.ID_FLUJO
    usadas = {(t, c["id"]) for n in wf["nodes"] for t, c in (n.get("credentials") or {}).items()}
    assert usadas == {("postgres", "pg-crece"), ("httpHeaderAuth", "cw-crece")}


def test_marca_antes_de_mandar(seguimiento):
    wf, _ = seguimiento
    assert b._pares(wf["connections"]) == b.CONEXIONES_SEGUIMIENTO
    assert ("Has Open Conversation?", 0, "Mark Follow-up Sent") in b.CONEXIONES_SEGUIMIENTO
    assert ("Mark Follow-up Sent", 0, b.MARCADO) in b.CONEXIONES_SEGUIMIENTO
    marcar = _nodo(wf, "Mark Follow-up Sent")["parameters"]
    assert "WHERE lead_id = $1 AND followup_step = $2 - 1" in marcar["query"]
    assert "RETURNING lead_id, $3::bigint AS conversation_id, $4::text AS content" in marcar["query"]
    envio = _nodo(wf, "Send Follow-up")
    assert envio["parameters"]["url"].endswith("/accounts/6/conversations/{{ $json.conversation_id }}/messages")
    assert envio["onError"] == "continueRegularOutput"
    cond = _nodo(wf, b.MARCADO)["parameters"]["conditions"]["conditions"]
    assert [c["leftValue"] for c in cond] == ["={{ !!$json.conversation_id }}"]


def test_la_consulta_sale_del_perfil(seguimiento):
    sql = _nodo(seguimiento[0], "Find Cold Leads")["parameters"]["query"]
    assert f"l.followup_step < {len(MENSAJES)}" in sql
    assert f"INTERVAL '{b.VENTANA_HORAS} hours'" in sql and f"INTERVAL '{ESPERA} hours'" in sql
    assert "l.prioridad_motivo IS NULL" in sql and "l.opt_out = false" in sql
    sin_comentarios = re.sub(r"--[^\n]*", "", sql)
    assert "updated_at" not in sin_comentarios
    for etapa in next(g for g in b.PERFIL.ETIQUETAS if g["key"] == "estado")["tags"]:
        assert f"'{etapa['v']}'" in sql


def test_la_regla_de_atendido_es_la_de_las_alertas():
    from app import alertas
    etapas = b.etapas_sql()
    assert b.atendido_sql(etapas) == alertas._atendido(3).replace("$3::text[]", etapas)


def test_borrador_del_seguimiento(mau):
    wf, pendientes = b.construir_seguimiento(
        _args(cuenta=None, bandeja=None, cred_postgres=None, cred_chatwoot=None), *mau)
    assert wf["name"].endswith("(BORRADOR)")
    assert len(pendientes) == 4
    urls = [n["parameters"]["url"] for n in wf["nodes"]
            if "chatwoot_web" in str(n["parameters"].get("url", ""))]
    assert len(urls) == 3 and all("/accounts/PENDIENTE/" in u for u in urls)
    assert b.revisar_seguimiento(wf, *mau) == []


def test_no_acepta_credenciales_de_mau(mau):
    v4, base = mau
    pg_mau = next(c["id"] for n in base["nodes"] for t, c in (n.get("credentials") or {}).items()
                  if t == "postgres")
    cw_mau = next(c["id"] for n in base["nodes"] for t, c in (n.get("credentials") or {}).items()
                  if t == "httpHeaderAuth")
    with pytest.raises(SystemExit, match="credencial de MAU"):
        b.construir_seguimiento(_args(cred_postgres=pg_mau), v4, base)
    with pytest.raises(SystemExit, match="credencial de MAU"):
        b.construir_seguimiento(_args(cred_chatwoot=cw_mau), v4, base)


def test_el_revisor_encuentra_lo_de_mau(seguimiento, mau):
    wf = json.loads(json.dumps(seguimiento[0]))
    buscar = _nodo(wf, "Find Cold Leads")["parameters"]
    buscar["query"] = buscar["query"].replace("GREATEST(l.ultimo_mensaje_lead_at", "GREATEST(l.updated_at")
    wf["connections"]["Has Open Conversation?"]["main"][0] = [b._conexion("Send Follow-up")]
    _nodo(wf, "Send Follow-up")["parameters"]["url"] = "http://chatwoot_web:3000/api/v1/accounts/1/x"
    _nodo(wf, "Find Cold Leads")["credentials"]["postgres"]["id"] = next(
        c["id"] for n in mau[1]["nodes"] for t, c in (n.get("credentials") or {}).items() if t == "postgres")
    errores = " | ".join(b.revisar_seguimiento(wf, *mau))
    assert "ultimo_mensaje_lead_at" in errores
    assert "marcar antes de mandar" in errores
    assert "la cuenta 1 de Chatwoot" in errores
    assert "Find Cold Leads: usa la credencial «postgres» de MAU" in errores


def test_si_cambia_el_seguimiento_de_mau_se_detiene(mau):
    v4, base = mau
    otro = json.loads(json.dumps(base))
    otro["nodes"] = [n for n in otro["nodes"] if n["name"] != "Window Closed?"]
    with pytest.raises(SystemExit, match="Re-engagement Follow-up cambio"):
        b.construir_seguimiento(_args(), v4, otro)


def test_los_textos_no_llevan_la_agenda(mau, monkeypatch):
    agenda = "https://agenda.example.com/crece"
    monkeypatch.setattr(b.PERFIL, "SEGUIMIENTO_MENSAJES", [f"Agenda aquí: {agenda}"])
    with pytest.raises(SystemExit, match="lo manda el agente"):
        b.construir_seguimiento(_args(agenda=agenda), *mau)
    monkeypatch.setattr(b.PERFIL, "SEGUIMIENTO_MENSAJES", [])
    with pytest.raises(SystemExit, match="al menos un texto"):
        b.construir_seguimiento(_args(), *mau)


def test_la_marca_de_mau_no_queda(seguimiento):
    texto = json.dumps(seguimiento[0], ensure_ascii=False)
    for patron, _ in b.PROHIBIDOS:
        assert not re.search(patron, texto), patron


# ── El codigo de los nodos ───────────────────────────────────────────────────────────────

@con_node
def test_todo_el_codigo_compila(seguimiento, tmp_path):
    for n in seguimiento[0]["nodes"]:
        if "jsCode" in n["parameters"]:
            archivo = tmp_path / "nodo.js"
            archivo.write_text("(async () => {\n" + n["parameters"]["jsCode"] + "\n})();", encoding="utf-8")
            p = subprocess.run([NODE, "--check", str(archivo)], capture_output=True, text=True)
            assert p.returncode == 0, f"{n['name']}: {p.stderr}"


@con_node
@pytest.mark.parametrize("utc,pasa", [("13:00", True), ("12:59", False), ("01:59", True), ("02:00", False)])
def test_horario_en_hora_de_lima(seguimiento, tmp_path, utc, pasa):
    datos = {"input": [{}], "ahora": f"2026-12-20T{utc}:00Z"}
    salida = _correr(seguimiento[1], "Quiet Hours Guard", datos, tmp_path)["salida"]
    assert (salida != []) is pasa


def _conv(cid=71, bandeja=7, hace_h=ESPERA + 1, **extra):
    """Una conversacion como la devuelve /contacts/:id/conversations."""
    return {"id": cid, "status": "open", "inbox_id": bandeja, "can_reply": True, "meta": {},
            "last_activity_at": AHORA_S - int(hace_h * 3600),
            "messages": [{"created_at": AHORA_S - int(hace_h * 3600), "content_attributes": {}}], **extra}


def _decidir(seguimiento, tmp_path, convs, paso=0, leads=None):
    leads = leads or [{"lead_id": "51911222333", "followup_step": paso}]
    datos = {"ahora": AHORA, "input": [{"payload": c} for c in convs],
             "nodos": {"Find Cold Leads": leads}}
    return [r["json"] for r in _correr(seguimiento[1], "Build Follow-up", datos, tmp_path)["salida"]]


@con_node
def test_manda_el_mensaje_del_paso(seguimiento, tmp_path):
    [r] = _decidir(seguimiento, tmp_path, [[_conv(70, bandeja=1), _conv(71)]])
    assert r["send"] is True and r["conversationId"] == 71 and r["content"] == MENSAJES[0]
    assert r["nextStep"] == 1 and r["windowClosed"] is False and r["sacarDeLaCola"] is False
    assert r["reason"] == "ok"
    [r] = _decidir(seguimiento, tmp_path, [[_conv()]], paso=len(MENSAJES) - 1)
    assert r["send"] is True and r["content"] == MENSAJES[-1]
    [r] = _decidir(seguimiento, tmp_path, [[_conv()]], paso=len(MENSAJES))
    assert r["send"] is False and r["reason"] == "ya se mandaron todos los mensajes"


@con_node
@pytest.mark.parametrize("convs,razon,sacar", [
    ([], "el contacto no tiene conversaciones", True),
    ([_conv(bandeja=1)], "ninguna conversacion abierta en la bandeja 7", True),
    ([_conv(status="resolved")], "ninguna conversacion abierta en la bandeja 7", True),
    ([_conv(can_reply=False)], "fuera de la ventana de 24 h (can_reply=false)", True),
    ([_conv(meta={"assignee": {"id": 3}})], "tiene una persona asignada en Chatwoot", True),
    # Lo unico pasajero: se vuelve a mirar en la proxima corrida.
    ([_conv(hace_h=1)], f"alguien escribio hace menos de {ESPERA} h", False),
])
def test_no_manda(seguimiento, tmp_path, convs, razon, sacar):
    """Lo que no se arregla solo sale de la cola: si no, ocuparia uno de los 25 lugares."""
    [r] = _decidir(seguimiento, tmp_path, [convs])
    assert r["send"] is False and r["windowClosed"] is False and r["reason"] == razon
    assert r["sacarDeLaCola"] is sacar


def test_la_cola_saca_lo_que_no_se_puede_seguir(seguimiento):
    cond = _nodo(seguimiento[0], "Window Closed?")["parameters"]["conditions"]["conditions"]
    assert [c["leftValue"] for c in cond] == ["={{ $json.sacarDeLaCola }}"]
    assert ("Window Closed?", 0, "Mark Window Closed") in b.CONEXIONES_SEGUIMIENTO


@con_node
def test_ventana_cerrada_en_meta(seguimiento, tmp_path):
    error = {"external_error": "(#131047) Re-engagement message"}
    for attrs in (error, json.dumps(error)):
        conv = _conv()
        conv["messages"][0]["content_attributes"] = attrs
        [r] = _decidir(seguimiento, tmp_path, [[conv]])
        assert r["send"] is False and r["windowClosed"] is True and r["sacarDeLaCola"] is True
        assert r["leadId"] == "51911222333"


@con_node
def test_sin_can_reply_ni_actividad_igual_manda(seguimiento, tmp_path):
    conv = {"id": 71, "status": "open", "inbox_id": 7, "meta": {}, "messages": []}
    [r] = _decidir(seguimiento, tmp_path, [[conv]])
    assert r["send"] is True


@con_node
def test_cada_lead_con_su_conversacion(seguimiento, tmp_path):
    leads = [{"lead_id": "51911000001", "followup_step": 0}, {"lead_id": "51911000002", "followup_step": 1}]
    r = _decidir(seguimiento, tmp_path, [[_conv(81)], [_conv(82)]], leads=leads)
    assert [(x["leadId"], x["conversationId"], x["content"]) for x in r] == [
        ("51911000001", 81, MENSAJES[0]), ("51911000002", 82, MENSAJES[1])]


@con_node
def test_el_borrador_falla_fuerte_sin_bandeja(mau, tmp_path):
    wf, _ = b.construir_seguimiento(_args(bandeja=None), *mau)
    ruta = _guardar(wf, tmp_path)
    datos = {"input": [{"payload": [_conv()]}], "nodos": {"Find Cold Leads": [{"lead_id": "1"}]}}
    with pytest.raises(AssertionError, match="Falta la bandeja de Crece"):
        _correr(ruta, "Build Follow-up", datos, tmp_path)

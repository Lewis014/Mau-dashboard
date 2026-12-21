"""El flujo n8n de Crece (n8n/crece/build_flujo.py): que se arme sin nada de MAU y que el codigo
de sus nodos haga lo que debe.

Se salta entero si el V4 de MAU no esta al lado del repo (contatech-aegis), y las pruebas de
codigo, si no hay Node. No llama a n8n, Chatwoot ni a ningun modelo.
"""
import importlib.util
import json
import re
import shutil
import subprocess
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import RAIZ as _RAIZ

RAIZ = Path(_RAIZ)
_spec = importlib.util.spec_from_file_location("build_flujo", RAIZ / "n8n" / "crece" / "build_flujo.py")
b = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b)

pytestmark = pytest.mark.skipif(not b.V4_POR_DEFECTO.is_file(),
                                reason="no esta el AI Sales Agent V4 en contatech-aegis")
NODE = shutil.which("node")
con_node = pytest.mark.skipif(not NODE, reason="no hay Node")
HARNES = RAIZ / "tests" / "n8n_codigo.js"
AGENDA = "https://agenda.example.com/crece"
CREDS = {"cred_postgres": "pg-crece", "cred_chatwoot": "cw-crece", "cred_anthropic": "an-crece",
         "cred_openai": "oa-crece"}


def _args(**cambios) -> Namespace:
    a = {"v4": str(b.V4_POR_DEFECTO), "cuenta": 2, "bandeja": 7, "agenda": AGENDA, **CREDS}
    a.update(cambios)
    return Namespace(**a)


@pytest.fixture(scope="module")
def v4():
    return b.cargar_v4(b.V4_POR_DEFECTO)


def _guardar(wf, carpeta):
    ruta = carpeta / b.ARCHIVO
    ruta.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    return ruta


@pytest.fixture(scope="module")
def flujo(v4, tmp_path_factory):
    wf, pendientes = b.construir(_args(), v4)
    assert pendientes == []
    return wf, _guardar(wf, tmp_path_factory.mktemp("flujo"))


@pytest.fixture(scope="module")
def borrador(v4, tmp_path_factory):
    wf, pendientes = b.construir(_args(bandeja=None), v4)
    return wf, _guardar(wf, tmp_path_factory.mktemp("borrador"))


def _nodo(wf, nombre):
    return next(n for n in wf["nodes"] if n["name"] == nombre)


def _correr(ruta, nombre, datos, tmp_path) -> dict:
    """Ejecuta el codigo del nodo con tests/n8n_codigo.js. Lanza AssertionError si el nodo falla."""
    archivo = tmp_path / "datos.json"
    archivo.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    p = subprocess.run([NODE, str(HARNES), str(ruta), nombre, str(archivo)],
                       capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


# ── El armado ────────────────────────────────────────────────────────────────────────────

def test_el_flujo_pasa_la_revision(flujo, v4):
    wf, _ = flujo
    assert b.revisar(wf, v4) == []
    assert wf["name"] == "AI Sales Agent — Crece Group"
    assert wf["active"] is False
    assert wf["id"] not in b.FLUJOS_MAU


def test_no_queda_ningun_nodo_de_hubspot_telegram_ni_pbf(flujo):
    wf, _ = flujo
    assert not {n["name"] for n in wf["nodes"]} & b.SE_VAN
    tipos = " ".join(n["type"] for n in wf["nodes"]).lower()
    assert "hubspot" not in tipos and "telegram" not in tipos


def test_credenciales_propias_y_compartidas(flujo, v4):
    wf, _ = flujo
    usadas = {(t, c["id"]) for n in wf["nodes"] for t, c in (n.get("credentials") or {}).items()}
    assert {t for t, _ in usadas} == {"postgres", "httpHeaderAuth", "anthropicApi", "openAiApi",
                                      "redis", "qdrantApi", "s3"}
    for tipo, cid in usadas:
        if tipo in b.PROPIAS:
            assert cid == CREDS[f"cred_{b.PROPIAS[tipo][0]}"]


def test_el_revisor_encuentra_lo_de_mau(flujo, v4):
    wf = json.loads(json.dumps(flujo[0]))
    _nodo(wf, "Postgres Chat Memory")["parameters"]["sessionKey"] = "=sales-bot-{{ $json.x }}"
    _nodo(wf, "Redis Del Buffer")["parameters"]["key"] = "=ws:buffer:{{ $json.x }}"
    _nodo(wf, "Leads Dataset — Upsert")["position"][1] = 0
    wf["connections"]["Agent Assigned?"]["main"][1].append({"node": "No existe", "type": "main", "index": 0})
    errores = " | ".join(b.revisar(wf, v4))
    assert "memoria del bot de MAU" in errores
    assert "Redis Del Buffer: clave de Redis sin el prefijo" in errores
    assert "No existe: el destino no existe" in errores
    assert "las ramas correrian en este orden" in errores


def test_no_acepta_credenciales_ni_cuenta_de_mau(v4):
    pg_mau = next(c["id"] for n in v4["nodes"] for t, c in (n.get("credentials") or {}).items()
                  if t == "postgres")
    with pytest.raises(SystemExit, match="credencial de MAU"):
        b.construir(_args(cred_postgres=pg_mau), v4)
    with pytest.raises(SystemExit, match="cuenta de MAU"):
        b.main(["--cuenta", "1"])


def test_borrador_y_base_de_conocimiento(tmp_path):
    r = b.main(["--salida", str(tmp_path), "--agenda", ""])
    assert r["flujo"]["name"].endswith("(BORRADOR)")
    assert len(r["pendientes"]) == 5
    assert (tmp_path / b.ARCHIVO).is_file()
    docs = sorted((tmp_path / "kb").iterdir())
    assert [d.name for d in docs] == ["preguntas-frecuentes.md", "servicios.md"]
    for d in docs:
        texto = d.read_text(encoding="utf-8")
        assert "<!--" not in texto and "{{" not in texto and "Crece Group" in texto
    assert "Contabilidad mensual" in (tmp_path / "kb" / "servicios.md").read_text(encoding="utf-8")


def test_el_prompt_explica_motivos_y_servicios_del_perfil(flujo):
    prompt = _nodo(flujo[0], "AI Sales Agent")["parameters"]["options"]["systemMessage"]
    assert prompt.startswith("=") and "{{" not in prompt and "<!--" not in prompt
    assert AGENDA in prompt
    for motivo in b.PERFIL.MOTIVOS_URGENTES:
        assert f'"{motivo}"' in prompt
    for servicio in b.PERFIL.MODULOS.values():
        assert servicio["nombre"] in prompt
    for tipo in b.tipos_cliente():
        assert f'"{tipo}"' in prompt


@con_node
def test_parametros_del_upsert(flujo):
    ups = _nodo(flujo[0], "Leads Dataset — Upsert")["parameters"]
    en_sql = max(int(x) for x in re.findall(r"\$(\d+)", ups["query"]))
    expr = ups["options"]["queryReplacement"]
    assert expr.startswith("={{") and expr.endswith("}}")
    js = f"process.stdout.write(JSON.stringify((function($json){{return {expr[3:-2]};}})" \
         "({phone: '51911222333', qualified: true, urgente: 'pide_persona'})))"
    valores = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert len(valores) == en_sql == 14
    assert valores[1] == b.PERFIL.SESSION_PREFIX + "51911222333"
    assert valores[9] is True and valores[13] == "pide_persona"


# ── El codigo de los nodos ───────────────────────────────────────────────────────────────

@con_node
def test_todo_el_codigo_compila(flujo, tmp_path):
    for n in flujo[0]["nodes"]:
        if "jsCode" in n["parameters"]:
            archivo = tmp_path / "nodo.js"
            archivo.write_text("(async () => {\n" + n["parameters"]["jsCode"] + "\n})();", encoding="utf-8")
            p = subprocess.run([NODE, "--check", str(archivo)], capture_output=True, text=True)
            assert p.returncode == 0, f"{n['name']}: {p.stderr}"


def _evento(cuenta=2, bandeja=7):
    return {"body": {"event": "message_created", "message_type": "incoming", "content": "Hola, info",
                     "account": {"id": cuenta},
                     "conversation": {"id": 55, "inbox_id": bandeja, "messages": []},
                     "sender": {"id": 9, "phone_number": "+51911222333", "name": "Ana"}}}


@con_node
def test_el_extractor_solo_deja_pasar_la_bandeja_de_crece(flujo, tmp_path):
    ruta = flujo[1]
    r = _correr(ruta, "Message Extractor", {"input": [_evento()]}, tmp_path)["salida"]
    assert len(r) == 1
    assert r[0]["json"]["phoneNumber"] == "51911222333" and r[0]["json"]["inboxId"] == 7
    assert _correr(ruta, "Message Extractor", {"input": [_evento(cuenta=1)]}, tmp_path)["salida"] == []
    assert _correr(ruta, "Message Extractor", {"input": [_evento(bandeja=1)]}, tmp_path)["salida"] == []


@con_node
def test_el_borrador_falla_fuerte_sin_bandeja(borrador, tmp_path):
    with pytest.raises(AssertionError, match="Falta la bandeja de Crece"):
        _correr(borrador[1], "Message Extractor", {"input": [_evento()]}, tmp_path)


@con_node
def test_process_contact_usa_la_bandeja_del_evento(flujo, tmp_path):
    datos = {
        "input": [{"payload": [{"id": 70, "status": "open", "inbox_id": 1, "meta": {}},
                               {"id": 71, "status": "open", "inbox_id": 7, "meta": {}}]}],
        "nodos": {"Chatwoot — Search Contact": [{"payload": [{"id": 9, "name": "Ana"}]}],
                  "Debounce Message": [{"inboxId": 7, "phoneNumber": "51911222333", "messageText": "hola"}]},
    }
    r = _correr(flujo[1], "Chatwoot — Process Contact", datos, tmp_path)["salida"][0]["json"]
    assert r["conversationId"] == 71
    assert r["accountId"] == "2"
    assert r["agentAssigned"] is False


def _parse(flujo, tmp_path, respuesta):
    datos = {"input": [{"output": respuesta}],
             "nodos": {"Debounce Message": [{"phoneNumber": "51911222333", "waDisplayName": "Ana W",
                                             "utmSource": "meta", "utmCampaign": "c1"}]}}
    r = _correr(flujo[1], "Parse Agent Output", datos, tmp_path)
    return r["salida"][0]["json"], r["avisos"]


@con_node
def test_parse_separa_la_respuesta_del_json(flujo, tmp_path):
    lead, _ = _parse(flujo, tmp_path, 'Hola Ana, **te ayudo** con la SUNAFIL.\n\n'
                     '{"qualified":true,"contact_name":"Ana","email":"ana@x.pe","interest":"contabilidad",'
                     '"urgente":"pide_persona","tipo_cliente":"empresa"}')
    assert lead["handOffText"] == "Hola Ana, *te ayudo* con la SUNAFIL."
    assert lead["hasReply"] is True and lead["qualified"] is True
    assert lead["contact_name"] == "Ana" and lead["urgente"] == "pide_persona"
    assert lead["utmSource"] == "meta" and lead["siguientePaso"] == ""
    assert lead["segmento"] == "empresa"


@con_node
def test_parse_descarta_un_motivo_desconocido(flujo, tmp_path):
    lead, avisos = _parse(flujo, tmp_path, 'Listo.\n{"urgente":"llamar_ya","tipo_cliente":"caliente"}')
    assert lead["urgente"] == "" and lead["segmento"] == ""
    assert any("llamar_ya" in a for a in avisos)


@con_node
def test_parse_sin_texto_no_responde(flujo, tmp_path):
    lead, _ = _parse(flujo, tmp_path, '{"qualified":false,"contact_name":""}')
    assert lead["hasReply"] is False and lead["handOffText"] == ""


@con_node
def test_parse_marca_el_siguiente_paso_al_mandar_la_agenda(flujo, tmp_path):
    lead, _ = _parse(flujo, tmp_path, f'Agenda aquí 👉 {AGENDA}\n\n{{"urgente":"pide_reunion"}}')
    assert lead["siguientePaso"] and lead["urgente"] == "pide_reunion"


@con_node
def test_format_lead_context(flujo, tmp_path):
    ahora = datetime.now(timezone.utc).isoformat()
    datos = {"nodos": {
        "Leads Dataset — Read Current": [{"contact_name": "Ana", "modulos_interes": ["contabilidad", "planilla"],
                                          "prioridad": "urgente", "prioridad_motivo": "pide_persona",
                                          "prioridad_at": ahora}],
        "Debounce Message": [{"messageText": "hola de nuevo"}]}}
    texto = _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"]
    assert "Nombre: Ana" in texto
    assert "Contabilidad mensual, Planilla" in texto
    assert b.PERFIL.MOTIVOS_URGENTES["pide_persona"] in texto
    assert texto.endswith("hola de nuevo")
    datos["nodos"]["Leads Dataset — Read Current"] = [{}]
    assert _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"] == "hola de nuevo"


@con_node
def test_la_nota_sale_una_vez_y_solo_si_esta_calificado(flujo, tmp_path):
    datos = {"input": [{}], "nodos": {
        "Parse Agent Output": [{"qualified": True, "contact_name": "Ana", "phone": "51911222333",
                                "interest": "contabilidad", "urgente": "pide_reunion", "segmento": "empresa"}],
        "Chatwoot — Process Contact": [{"conversationId": 71}],
        "Chatwoot — Get Conversations": [{"payload": [{"id": 71, "custom_attributes": {}}]}]}}
    nota = _correr(flujo[1], "Chatwoot — Preparar Nota", datos, tmp_path)["salida"]
    assert len(nota) == 1
    contenido = nota[0]["json"]["content"]
    assert "Lead calificado — Crece Group" in contenido
    assert "+51911222333" in contenido and "Contabilidad mensual" in contenido
    assert "Tipo de cliente: empresa" in contenido
    datos["nodos"]["Chatwoot — Get Conversations"] = [{"payload": [
        {"id": 71, "custom_attributes": {"nota_lead_calificado": "2026-12-20 10:00"}}]}]
    assert _correr(flujo[1], "Chatwoot — Preparar Nota", datos, tmp_path)["salida"] == []
    datos["nodos"]["Chatwoot — Get Conversations"] = [{"payload": [{"id": 71, "custom_attributes": {}}]}]
    datos["nodos"]["Parse Agent Output"][0]["qualified"] = False
    assert _correr(flujo[1], "Chatwoot — Preparar Nota", datos, tmp_path)["salida"] == []

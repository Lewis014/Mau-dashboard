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
CREDS = {"cred_postgres": "pg-crece", "cred_chatwoot": "cw-crece", "cred_anthropic": "an-crece"}


def _args(**cambios) -> Namespace:
    a = {"v4": str(b.V4_POR_DEFECTO), "cuenta": 6, "bandeja": 7, "agenda": AGENDA, **CREDS}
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
    assert {t for t, _ in usadas} == {"postgres", "httpHeaderAuth", "anthropicApi", "redis"}
    for tipo, cid in usadas:
        if tipo in b.PROPIAS:
            assert cid == CREDS[f"cred_{b.PROPIAS[tipo][0]}"]


def test_el_revisor_encuentra_lo_de_mau(flujo, v4):
    wf = json.loads(json.dumps(flujo[0]))
    _nodo(wf, "Postgres Chat Memory")["parameters"]["sessionKey"] = "=sales-bot-{{ $json.x }}"
    _nodo(wf, "Redis Del Buffer")["parameters"]["key"] = "=ws:buffer:{{ $json.x }}"
    _nodo(wf, "Leads Dataset — Upsert")["position"][1] = 0
    wf["connections"]["Agent Assigned?"]["main"][1].append({"node": "No existe", "type": "main", "index": 0})
    _nodo(wf, "Claude Chat Model")["parameters"]["options"]["temperature"] = 0.2
    wf["connections"]["Postgres Chat Memory"]["ai_tool"] = [[{"node": "AI Sales Agent", "type": "ai_tool",
                                                             "index": 0}]]
    errores = " | ".join(b.revisar(wf, v4))
    assert "memoria del bot de MAU" in errores
    assert "Redis Del Buffer: clave de Redis sin el prefijo" in errores
    assert "No existe: el destino no existe" in errores
    assert "las ramas correrian en este orden" in errores
    assert "opciones ['temperature'], que Claude Haiku 5.5 rechaza" in errores
    assert "le quedaron herramientas ['Postgres Chat Memory']" in errores


def test_no_acepta_credenciales_ni_cuenta_de_mau(v4):
    pg_mau = next(c["id"] for n in v4["nodes"] for t, c in (n.get("credentials") or {}).items()
                  if t == "postgres")
    with pytest.raises(SystemExit, match="credencial de MAU"):
        b.construir(_args(cred_postgres=pg_mau), v4)
    with pytest.raises(SystemExit, match="cuenta de MAU"):
        b.main(["--cuenta", "1"])
    with pytest.raises(SystemExit, match="el id de la cuenta de Crece"):
        b.main(["--cuenta", "0"])


def test_borrador(tmp_path):
    r = b.main(["--salida", str(tmp_path), "--agenda", ""])
    assert r["flujo"]["name"].endswith("(BORRADOR)")
    assert r["seguimiento"]["name"].endswith("(BORRADOR)")
    assert len(r["pendientes"]) == 5
    assert any(p.startswith("--cuenta") for p in r["pendientes"])
    assert not any("openai" in p for p in r["pendientes"])
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([b.ARCHIVO, b.ARCHIVO_SEGUIMIENTO])
    with pytest.raises(SystemExit):
        b.main(["--salida", str(tmp_path), "--cred-openai", "x"])


def test_la_base_de_conocimiento_va_en_el_prompt(flujo):
    wf, _ = flujo
    prompt = _nodo(wf, "AI Sales Agent")["parameters"]["options"]["systemMessage"]
    docs = b.armar_kb()
    assert list(docs) == sorted(docs) and len(docs) >= 2
    for texto in docs.values():
        assert "<!--" not in texto and "{{" not in texto and "EJEMPLO" not in texto
        assert texto.strip() in prompt
    # Primero el detalle de los servicios, despues las preguntas frecuentes.
    assert prompt.index("INFORMACIÓN DE Crece Group") < prompt.index("## Precios") < prompt.index("¿Cuánto cuesta?")
    assert "Search_" not in prompt
    # Sin busqueda: ni Qdrant, ni MinIO, ni embeddings, ni herramientas en el agente.
    tipos = " ".join(n["type"] for n in wf["nodes"]).lower()
    for pieza in ("qdrant", "s3", "minio", "embeddings", "vectorstore", "toolvectorstore"):
        assert pieza not in tipos
    assert not [o for o, s in wf["connections"].items() if "ai_tool" in s]
    assert not [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook" and n["name"] != "Chatwoot"]


def test_el_agente_usa_haiku_5_5(flujo):
    modelo = _nodo(flujo[0], "Claude Chat Model")["parameters"]
    assert modelo["model"] == {"__rl": True, "mode": "id", "value": "claude-haiku-5-5"}
    assert not modelo["options"]


def test_la_base_de_conocimiento_tiene_tope(monkeypatch):
    monkeypatch.setattr(b, "TOPE_KB", 100)
    with pytest.raises(SystemExit, match="el tope es 100"):
        b.armar_kb()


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
         "({phone: '51911222333', qualified: true, urgente: 'pide_persona', noContactar: true})))"
    valores = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert len(valores) == en_sql == 15
    assert valores[1] == b.PERFIL.SESSION_PREFIX + "51911222333"
    assert valores[9] is True and valores[13] == "pide_persona" and valores[14] is True
    # El seguimiento cuenta la ventana desde aqui, y opt_out nunca vuelve a false.
    assert "ultimo_mensaje_lead_at = NOW()" in ups["query"]
    assert "opt_out         = l.opt_out OR EXCLUDED.opt_out" in ups["query"]


# ── El codigo de los nodos ───────────────────────────────────────────────────────────────

@con_node
def test_todo_el_codigo_compila(flujo, tmp_path):
    for n in flujo[0]["nodes"]:
        if "jsCode" in n["parameters"]:
            archivo = tmp_path / "nodo.js"
            archivo.write_text("(async () => {\n" + n["parameters"]["jsCode"] + "\n})();", encoding="utf-8")
            p = subprocess.run([NODE, "--check", str(archivo)], capture_output=True, text=True)
            assert p.returncode == 0, f"{n['name']}: {p.stderr}"


def _evento(cuenta=6, bandeja=7):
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


def test_sin_cuenta_es_borrador_y_no_supone_ninguna(v4, tmp_path):
    # La cuenta no tiene valor por defecto: la de Crece es la que Chatwoot le de al crearla.
    wf, pendientes = b.construir(_args(cuenta=None), v4)
    assert wf["name"].endswith("(BORRADOR)")
    assert [p for p in pendientes if p.startswith("--cuenta")]
    urls = [n["parameters"]["url"] for n in wf["nodes"]
            if "chatwoot_web" in str(n["parameters"].get("url", ""))]
    # Las 4 URL fijas llevan la marca; las demas toman la cuenta de 'Chatwoot — Process Contact'.
    assert sum("/accounts/PENDIENTE/" in u for u in urls) == 4
    assert not [u for u in urls if re.search(r"/accounts/\d", u)]
    assert "accountId: 'PENDIENTE'" in _nodo(wf, "Chatwoot — Process Contact")["parameters"]["jsCode"]
    assert b.revisar(wf, v4) == []
    if NODE:
        with pytest.raises(AssertionError, match="Falta la cuenta de Crece"):
            _correr(_guardar(wf, tmp_path), "Message Extractor", {"input": [_evento()]}, tmp_path)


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
    assert r["accountId"] == "6"
    assert r["agentAssigned"] is False


# ── El origen del lead ───────────────────────────────────────────────────────────────────

def _origen(flujo, tmp_path, contenido, referral=None):
    evento = _evento()
    evento["body"]["content"] = contenido
    evento["body"]["content_attributes"] = {"referral": referral} if referral else {}
    r = _correr(flujo[1], "Message Extractor", {"input": [evento]}, tmp_path)["salida"][0]["json"]
    return r["fuente"], r["anuncio"]


@con_node
def test_el_origen_sale_del_texto_de_cada_enlace(flujo, tmp_path):
    for o in b.PERFIL.ORIGENES:
        if o["texto"]:
            assert _origen(flujo, tmp_path, o["texto"]) == (o["nombre"], "")
    # El cliente cambia tildes, mayusculas o signos, y agrega lo suyo.
    assert _origen(flujo, tmp_path, "HOLA vi su pagina web, y quiero informacion!! soy Ana") == ("Web", "")
    assert _origen(flujo, tmp_path, "Hola, quiero información") == ("", "")
    assert _origen(flujo, tmp_path, "hola vi su página web y quiero informaciones") == ("", "")


@con_node
def test_el_anuncio_se_reconoce_aunque_cambien_el_texto(flujo, tmp_path):
    ad = {"source_type": "ad", "source_id": "1203", "headline": "Contabilidad MYPE", "ctwa_clid": "x"}
    assert _origen(flujo, tmp_path, "buenas", ad) == ("Anuncio", "Contabilidad MYPE (1203)")
    # Los datos de Meta mandan sobre el texto.
    assert _origen(flujo, tmp_path, b.PERFIL.ORIGENES[1]["texto"], ad)[0] == "Anuncio"
    assert _origen(flujo, tmp_path, "buenas", {"source_id": "1203"}) == ("Anuncio", "1203")
    post = {"source_type": "post", "source_id": "9", "source_url": "https://www.instagram.com/p/x"}
    assert _origen(flujo, tmp_path, "buenas", post) == ("Instagram", "")
    assert _origen(flujo, tmp_path, "buenas", {**post, "source_url": "https://fb.me/x"}) == ("Facebook", "")
    assert _origen(flujo, tmp_path, "buenas", {}) == ("", "")


@con_node
def test_el_origen_no_se_pierde_si_escribe_varios_mensajes_seguidos(flujo, tmp_path):
    def buffer(*mensajes):
        datos = {"input": [{"message": [json.dumps(m) for m in mensajes]}]}
        r = _correr(flujo[1], "Debounce Message", datos, tmp_path)["salida"]
        return (r[0] if isinstance(r, list) else r)
    primero = {"messageText": "a", "messageId": 1, "fuente": "Web", "anuncio": ""}
    segundo = {"messageText": "b", "messageId": 2, "fuente": "", "anuncio": ""}
    r = buffer(primero, segundo)
    assert (r["fuente"], r["messageText"], r["messageId"]) == ("Web", "a b", 2)
    assert buffer(segundo)["fuente"] == ""


def test_los_textos_de_los_enlaces_se_distinguen(monkeypatch):
    web = {"nombre": "Web", "color": "blue", "texto": "Hola, vengo de la web"}
    anuncio = {"nombre": "Anuncio", "color": "purple", "texto": ""}
    for malos, error in (([web], "falta el del anuncio"),
                         ([anuncio, {**web, "texto": "Hola"}], "al menos 4 palabras"),
                         ([anuncio, web, {**web, "nombre": "Otra", "texto": "Hola vengo de la web hoy"}],
                          "esta dentro")):
        monkeypatch.setattr(b.PERFIL, "ORIGENES", malos)
        with pytest.raises(SystemExit, match=error):
            b.origenes()


def test_enlaces_para_publicar(tmp_path, capsys):
    b.main(["--salida", str(tmp_path), "--numero", "51987654321"])
    salida = capsys.readouterr().out
    assert "Web: https://wa.me/51987654321?text=Hola%2C%20vi%20su%20p%C3%A1gina%20web" in salida
    with pytest.raises(SystemExit, match="codigo de pais"):
        b.main(["--salida", str(tmp_path), "--numero", "+51 987"])


def _parse(flujo, tmp_path, respuesta):
    datos = {"input": [{"output": respuesta}],
             "nodos": {"Debounce Message": [{"phoneNumber": "51911222333", "waDisplayName": "Ana W",
                                             "fuente": "Anuncio", "anuncio": "c1"}]}}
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
    assert lead["fuente"] == "Anuncio" and lead["anuncio"] == "c1" and lead["siguientePaso"] == ""
    assert lead["segmento"] == "empresa" and lead["noContactar"] is False


@con_node
def test_parse_marca_no_contactar(flujo, tmp_path):
    lead, _ = _parse(flujo, tmp_path, 'Entendido, no te escribo más.\n{"no_contactar":true}')
    assert lead["noContactar"] is True
    lead, _ = _parse(flujo, tmp_path, 'Listo.\n{"no_contactar":"si"}')
    assert lead["noContactar"] is False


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
    # Que es prioritario es interno: el agente lo repetia al cliente.
    datos["nodos"]["Leads Dataset — Read Current"][0]["prioridad_motivo"] = "lead_prioritario"
    texto = _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"]
    assert "Ya se avisó al equipo: Sí" in texto and "rioritario" not in texto and "agenda" not in texto
    datos["nodos"]["Leads Dataset — Read Current"] = [{}]
    assert _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"] == "hola de nuevo"


@con_node
def test_format_lead_context_cuenta_el_ultimo_seguimiento(flujo, tmp_path):
    """El cliente responde a un seguimiento automatico: el agente sabe cual fue."""
    primero = b.PERFIL.SEGUIMIENTO_MENSAJES[0]
    fila = {"followup_step": 1, "ultimo_mensaje_lead_at": "2026-12-20T10:00:00Z",
            "followup_sent_at": "2026-12-20T13:00:00Z"}
    datos = {"nodos": {"Leads Dataset — Read Current": [fila],
                       "Debounce Message": [{"messageText": "sí, dale"}]}}
    texto = _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"]
    assert f"(seguimiento automático): «{primero}»" in texto
    # Ya respondio despues de ese seguimiento: no es lo ultimo que le llego.
    fila["ultimo_mensaje_lead_at"] = "2026-12-20T14:00:00Z"
    texto = _correr(flujo[1], "Format Lead Context", datos, tmp_path)["salida"][0]["json"]["text"]
    assert "seguimiento automático" not in texto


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

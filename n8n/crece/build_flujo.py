"""Arma el flujo n8n del agente de WhatsApp de Crece Group a partir del «AI Sales Agent V4».

Lee el V4 ya construido (contatech-aegis/AI Sales Agent V4.json) sin modificarlo ni copiarlo: ese
archivo lleva en claro un token de HubSpot. Se queda con los nodos de SE_QUEDAN, cambia lo que es
de MAU (cuenta y bandeja de Chatwoot, credenciales, claves de Redis, memoria, base de conocimiento
y webhooks) y escribe el flujo de Crece en n8n/crece/salida/. No publica nada: el JSON se importa
a mano en n8n (ver docs/instancia-crece.md).

    python n8n/crece/build_flujo.py                    # borrador: sin bandeja ni credenciales
    python n8n/crece/build_flujo.py --bandeja 7 --cred-postgres ID --cred-chatwoot ID \\
        --cred-anthropic ID --cred-openai ID [--cuenta 2] [--agenda URL] [--v4 RUTA] [--salida DIR]

Lo propio de Crece sale de app/perfiles/crece.py (prefijo de la memoria, motivos urgentes,
servicios, marca y agenda), para que el flujo y el dashboard no se desalineen.
"""

import argparse
import copy
import hashlib
import json
import re
import shutil
import sys
import uuid
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.perfiles import crece as PERFIL  # noqa: E402

V4_POR_DEFECTO = RAIZ.parent / "contatech-aegis" / "AI Sales Agent V4.json"
SALIDA_POR_DEFECTO = AQUI / "salida"
ARCHIVO = "AI Sales Agent Crece.json"
NOMBRE = f"AI Sales Agent — {PERFIL.MARCA['nombre']}"
ID_FLUJO = hashlib.sha256(b"crece-agente-whatsapp").hexdigest()[:16]

CUENTA_POR_DEFECTO = 2
PREFIJO_REDIS = "crece:"
COLECCION = "crece_knowledge_base"
CARPETA_KB = "crece/"
RUTA_WEBHOOK = "crece-chatwoot-events"
RUTA_INYECTOR = "crece-minio-doc-injector"
CHATWOOT_API = "http://chatwoot_web:3000/api/v1/accounts/"
# Vectores de text-embedding-3-small, el modelo por defecto del nodo de embeddings de OpenAI. La
# coleccion se crea con este tamaño antes de la primera carga (nodo 'Qdrant — Crear Colección').
DIMENSION = 1536

# Flujos de MAU en n8n: un JSON con uno de estos ids pisaria el flujo de MAU al importarse.
FLUJOS_MAU = ("5F4fSXsXg9mCTH55", "Uzco0C1N0v44mctx")
# Credenciales que en Crece son otras. Con las de MAU, los leads irian a la base de MAU, las
# respuestas a su cuenta de Chatwoot y el gasto de IA a su cuenta prepago.
PROPIAS = {
    "postgres":       ("postgres",  "Postgres Crece"),
    "httpHeaderAuth": ("chatwoot",  "Chatwoot Crece"),
    "anthropicApi":   ("anthropic", "Anthropic Crece"),
    "openAiApi":      ("openai",    "OpenAI Crece"),
}
# Las que se comparten: el mismo Redis (claves con prefijo), el mismo Qdrant (otra coleccion) y el
# mismo MinIO (otra carpeta).
COMPARTIDAS = ("redis", "qdrantApi", "s3")

SE_QUEDAN = {
    # Entrada y debounce.
    "Chatwoot", "Has Text Message?", "Message Extractor", "Redis Set To Buffer",
    "Redis Get From Buffer", "Switch", "Wait — Debounce Window (8s)", "Redis Del Buffer",
    "Debounce Message",
    # Contacto en Chatwoot y lectura del lead.
    "Chatwoot — Search Contact", "Chatwoot — Get Conversations", "Chatwoot — Process Contact",
    "Agent Assigned?", "Leads Dataset — Read Current", "Format Lead Context",
    # Agente.
    "AI Sales Agent", "Claude Chat Model", "Postgres Chat Memory", "Search_Commercial_Info",
    "Qdrant — Search_Commercial_Info", "Claude Model (RAG) - Search_Commercial_Info",
    "Embeddings OpenAI (Query) - Search_Commercial_Info",
    # Respuesta y guardado.
    "Parse Agent Output", "Has Reply?", "HTTP Request", "¿Reintentar Una Vez?",
    "Reintento — Mismo Prompt", "Leads Dataset — Upsert",
    # Nota de lead calificado, despues de 60 s sin mensajes nuevos.
    "Redis Set Last TS", "Redis GET Last TS", "Switch1", "Wait 60s Inactivity",
    "Redis SET Retry Count", "Lead Qualified?", "Chatwoot — Preparar Nota",
    "Chatwoot — Nota de Lead Calificado", "Chatwoot — Marcar Nota",
    # Base de conocimiento.
    "Trigger — Inject Docs from MinIO", "Trigger — Midnight Sync", "MinIO — Listar Commercial",
    "Filtrar Archivos MD", "Qdrant — Vaciar Colección", "Recuperar Archivos",
    "Loop sobre Commercial", "MinIO — Descargar Commercial", "Preparar Documento",
    "Preparar Documento para Qdrant", "Qdrant — Insert Documents", "Embeddings OpenAI (Insert)",
    "Document Loader", "Text Splitter — Chunks", "Log Sync OK",
}
SE_VAN = {
    # HubSpot y Telegram no van en el flujo de Crece (decision del 20/12/2026).
    "Create Note", "HubSpot — Upsert Contact1", "HubSpot — Extract Contact ID",
    "HubSpot — Create Deal", "HubSpot — Extract Deal ID", "HubSpot — Create Note",
    "Telegram Lead Notification", "Telegram — Alerta Sin Respuesta",
    # Guion de la feria y de las campañas de MAU.
    "PBF — Router", "PBF — Guardar Estado", "¿Contesta el Guion?", "PBF — Mensajes",
    "PBF — Enviar a Chatwoot", "PBF — Memoria", "¿Poner Etiqueta?", "PBF — Etiqueta pbf-2026",
    # Soporte de la plataforma MAU (coleccion 'tutorials').
    "Search_Support_Info", "Qdrant — Search_Support_Info",
    "Embeddings OpenAI - Search_Support_Info", "Claude Model (RAG) - Search_Support_Info",
}

# Solo la cuenta y la bandeja de Crece. Va al principio de 'Message Extractor'.
FILTRO_CRECE = """// Solo la cuenta y la bandeja de WhatsApp de Crece (n8n/crece/build_flujo.py). Chatwoot numera
// las bandejas en toda la instalacion, asi que la 1 no es la de Crece.
const CUENTA_CRECE = 0;
const BANDEJA_CRECE = null;
if (!BANDEJA_CRECE) throw new Error('Falta la bandeja de Crece: armar el flujo con build_flujo.py --bandeja');
if (body.account && Number(body.account.id) !== CUENTA_CRECE) return [];
if (Number((body.conversation || {}).inbox_id || body.inbox?.id) !== BANDEJA_CRECE) return [];

"""

# El lead que el agente conoce en el turno. Solo lo que sabe la conversacion: la calificacion
# fina (regimen, trabajadores, servicios...) la llena el dashboard al leer la conversacion. Un
# campo vacio no borra lo que ya habia. Sin onError: si una columna falta, la ejecucion queda en
# error y se ve, en vez de perder el lead en silencio.
SQL_UPSERT = """-- Lead de Crece (n8n/crece/build_flujo.py). Parametros: ver queryReplacement.
INSERT INTO leads_dataset AS l (
  lead_id, session_id, contact_name, email, company_name, tax_id, wa_display_name, industry,
  segmento, qualified, canal, utm_source, utm_campaign,
  siguiente_paso, siguiente_paso_fecha, siguiente_paso_autor, siguiente_paso_at,
  prioridad, prioridad_motivo, prioridad_at, captured_at, updated_at)
VALUES (
  $1, $2, NULLIF($3, ''), NULLIF($4, ''), NULLIF($5, ''), NULLIF($6, ''), NULLIF($7, ''), NULLIF($8, ''),
  NULLIF($9, ''), $10::boolean, 'whatsapp', COALESCE(NULLIF($11, ''), 'organic'), COALESCE($12, ''),
  NULLIF($13::text, ''),
  CASE WHEN $13::text <> '' THEN (NOW() AT TIME ZONE 'America/Lima')::date END,
  CASE WHEN $13::text <> '' THEN 'bot' END,
  CASE WHEN $13::text <> '' THEN NOW() END,
  CASE WHEN $14::text <> '' THEN 'urgente' END,
  NULLIF($14::text, ''),
  CASE WHEN $14::text <> '' THEN NOW() END,
  NOW(), NOW())
ON CONFLICT (lead_id) DO UPDATE SET
  contact_name    = COALESCE(EXCLUDED.contact_name, l.contact_name),
  email           = COALESCE(EXCLUDED.email, l.email),
  company_name    = COALESCE(EXCLUDED.company_name, l.company_name),
  tax_id          = COALESCE(EXCLUDED.tax_id, l.tax_id),
  wa_display_name = COALESCE(EXCLUDED.wa_display_name, l.wa_display_name),
  industry        = COALESCE(EXCLUDED.industry, l.industry),
  segmento        = COALESCE(EXCLUDED.segmento, l.segmento),
  qualified       = EXCLUDED.qualified OR COALESCE(l.qualified, false),
  utm_source      = COALESCE(l.utm_source, EXCLUDED.utm_source),
  utm_campaign    = COALESCE(l.utm_campaign, EXCLUDED.utm_campaign),
{siguiente_paso},
{prioridad},
  updated_at      = NOW()"""
# El siguiente paso del bot no pisa el que escribio el equipo en el dashboard.
_SP = ("EXCLUDED.siguiente_paso IS NOT NULL AND (COALESCE(l.siguiente_paso, '') = '' "
       "OR l.siguiente_paso_autor = 'bot')")
# prioridad_at es la llave antiduplicado del correo de urgentes (app/alertas.py), y el agente repite
# el JSON en cada turno: solo se mueve si cambia el motivo o si el aviso anterior ya vencio (el
# dashboard mira 2 dias).
_PR = ("EXCLUDED.prioridad_motivo IS NOT NULL AND (l.prioridad_motivo IS DISTINCT FROM EXCLUDED.prioridad_motivo "
       "OR l.prioridad_at IS NULL OR l.prioridad_at < NOW() - INTERVAL '2 days')")
SQL_UPSERT = SQL_UPSERT.format(
    siguiente_paso=",\n".join(f"  {c} = CASE WHEN {_SP} THEN EXCLUDED.{c} ELSE l.{c} END" for c in (
        "siguiente_paso", "siguiente_paso_fecha", "siguiente_paso_autor", "siguiente_paso_at")),
    prioridad=",\n".join(f"  {c} = CASE WHEN {_PR} THEN EXCLUDED.{c} ELSE l.{c} END" for c in (
        "prioridad", "prioridad_motivo", "prioridad_at")),
)
PARAMS_UPSERT = (
    "={{ [ $json.phone, " + json.dumps(PERFIL.SESSION_PREFIX) + " + $json.phone, $json.contact_name || '', "
    "$json.email || '', $json.company_name || '', $json.tax_id || '', $json.wa_display_name || '', "
    "$json.industry || '', $json.segmento || '', $json.qualified === true, $json.utmSource || 'organic', "
    "$json.utmCampaign || '', $json.siguientePaso || '', $json.urgente || '' ] }}"
)

DESCRIPCION_KB = (f"Base de conocimiento de {PERFIL.MARCA['nombre']}: sus servicios, cómo trabaja y "
                  "preguntas frecuentes. Úsala antes de describir un servicio. No inventes nada que no "
                  "esté aquí.")

NOTA_ORIGEN = (f"## Flujo de {PERFIL.MARCA['nombre']}\nLo arma `n8n/crece/build_flujo.py`, en el repo del "
               "dashboard, a partir del AI Sales Agent V4. No se edita a mano: se cambia el script y se "
               "vuelve a importar.")

# Lo que no puede quedar en el flujo de Crece, en ningun parametro ni nota.
PROHIBIDOS = [
    (r"pat-na1", "un token de HubSpot"),
    (r"(?i)hubapi|hubspot", "HubSpot"),
    (r"(?i)telegram", "Telegram"),
    (r"sales-bot-", "la memoria del bot de MAU"),
    (r"accounts/1/|accountId: '1'", "la cuenta 1 de Chatwoot (MAU)"),
    (r"(?<!crece_)knowledge_base", "la coleccion de Qdrant de MAU"),
    (r"tutorials", "la coleccion de soporte de MAU"),
    (r"\bMAU\b", "la marca MAU"),
    (r"(?i)contatech", "la marca Contatech"),
    (r"(?i)\bdiego\b", "el vendedor de MAU"),
    (r"(?i)\bpbf\b|pbf-2026", "la feria PBF"),
    (r"chatwoot-aisales-events|minio-doc-injector-v2", "un webhook de MAU"),
    (r"commercial/", "la carpeta de MinIO de MAU"),
    (r"(?i)john the boss", "el modo prueba del bot de MAU"),
]


def _uuid(semilla: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "crece-flujo/" + semilla))


def reemplazar(texto: str, viejo: str, nuevo: str, donde: str, veces: int = 1) -> str:
    n = texto.count(viejo)
    if n != veces:
        raise SystemExit(f"{donde}: se esperaba {veces} vez «{viejo[:70]}» y aparece {n}. "
                         "Cambio el V4: revisar build_flujo.py antes de seguir.")
    return texto.replace(viejo, nuevo)


def inyectar(js: str, constantes: dict, donde: str) -> str:
    """Pone el valor de cada `const NOMBRE = …;` (una sola linea por constante)."""
    for nombre, valor in constantes.items():
        patron = rf"^const {nombre} = .*;$"
        if len(re.findall(patron, js, flags=re.M)) != 1:
            raise SystemExit(f"{donde}: falta la linea «const {nombre} = …;»")
        linea = f"const {nombre} = {json.dumps(valor, ensure_ascii=False)};"
        js = re.sub(patron, lambda _m: linea, js, flags=re.M)
    return js


def sin_comentarios(texto: str) -> str:
    """Quita los comentarios <!-- … --> (notas para quien edita, no para el modelo)."""
    return re.sub(r"<!--.*?-->[ \t]*\n?", "", texto, flags=re.S).strip() + "\n"


def leer(nombre: str) -> str:
    return (AQUI / nombre).read_text(encoding="utf-8")


def tipos_cliente() -> list[str]:
    """Los valores de segmento del extractor del dashboard: el agente escribe la misma columna."""
    return [v for v in PERFIL.EXTRACT_TOOL["input_schema"]["properties"]["segmento"]["enum"] if v]


def servicios() -> dict:
    return {k: d["nombre"] for k, d in PERFIL.MODULOS.items()}


def armar_prompt(agenda: str) -> str:
    lista = "\n".join(f"- {d['nombre']} (clave: {k}): {d['desc']}" for k, d in PERFIL.MODULOS.items())
    if agenda:
        paso = (f"- Para agendar, comparte este enlace: {agenda}. El cliente elige el día y la hora; "
                "tú nunca confirmas una hora.")
    else:
        paso = ("- Todavía no hay enlace de agenda. Cuando el cliente quiera la reunión, dile que un asesor "
                "le escribe hoy para coordinar el día y la hora, y pon \"pide_reunion\" en urgente.")
    prompt = (sin_comentarios(leer("system-prompt.md"))
              .replace("{{MARCA}}", PERFIL.MARCA["nombre"])
              .replace("{{SERVICIOS}}", lista)
              .replace("{{AGENDA}}", paso)
              .replace("{{TIPOS_CLIENTE}}", ", ".join(f'"{t}"' for t in tipos_cliente())))
    # El system message es una expresion de n8n ('=' al inicio): un {{ suelto se evaluaria.
    if "{{" in prompt or "}}" in prompt:
        raise SystemExit("system-prompt.md: quedo un marcador sin reemplazar")
    for tipo in tipos_cliente():
        if f'"{tipo}"' not in prompt:
            raise SystemExit(f"system-prompt.md no lista el tipo de cliente «{tipo}»")
    for motivo in PERFIL.MOTIVOS_URGENTES:
        if f'"{motivo}"' not in prompt:
            raise SystemExit(f"system-prompt.md no explica el motivo urgente «{motivo}» de app/perfiles/crece.py")
    return prompt


def armar_kb() -> dict[str, str]:
    detalle = "\n\n".join(f"### {d['nombre']}\n\n{d['desc']}" for d in PERFIL.MODULOS.values())
    docs = {}
    for plantilla in sorted((AQUI / "kb").glob("*.md")):
        texto = (sin_comentarios(plantilla.read_text(encoding="utf-8"))
                 .replace("{{MARCA}}", PERFIL.MARCA["nombre"])
                 .replace("{{SERVICIOS_KB}}", detalle))
        if "{{" in texto:
            raise SystemExit(f"kb/{plantilla.name}: quedo un marcador sin reemplazar")
        docs[plantilla.name] = texto
    return docs


def cargar_v4(ruta) -> dict:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise SystemExit(f"No esta el V4 en {ruta}: pasar su ruta con --v4")
    return json.loads(ruta.read_text(encoding="utf-8"))


def _conexion(destino: str) -> dict:
    return {"node": destino, "type": "main", "index": 0}


def construir(a, v4: dict) -> tuple[dict, list[str]]:
    nombres = [n["name"] for n in v4["nodes"]]
    if len(set(nombres)) != len(nombres):
        raise SystemExit("El V4 tiene dos nodos con el mismo nombre")
    sin_decidir = set(nombres) - SE_QUEDAN - SE_VAN
    faltan = (SE_QUEDAN | SE_VAN) - set(nombres)
    if sin_decidir or faltan:
        raise SystemExit("El V4 cambio. Nodos nuevos sin decidir si van a Crece: "
                         f"{sorted(sin_decidir)}. Nodos que ya no estan: {sorted(faltan)}")

    pendientes = []
    if not a.bandeja:
        pendientes.append("--bandeja: el id de la bandeja de WhatsApp de Crece en Chatwoot")
    ids_mau = {tipo: {c["id"] for n in v4["nodes"] for t, c in (n.get("credentials") or {}).items()
                      if t == tipo} for tipo in PROPIAS}
    credenciales = {}
    for tipo, (arg, nombre) in PROPIAS.items():
        cid = getattr(a, f"cred_{arg}")
        if not cid:
            pendientes.append(f"--cred-{arg}: el id de la credencial «{nombre}» en n8n")
            cid = f"pendiente-{arg}-crece"
        if cid in ids_mau[tipo]:
            raise SystemExit(f"--cred-{arg}: es la credencial de MAU. Crece usa una propia.")
        credenciales[tipo] = {"id": cid, "name": nombre}

    # ── Nodos y conexiones que se quedan ─────────────────────────────────────────────────
    nodos = []
    for n in v4["nodes"]:
        if n["name"] not in SE_QUEDAN:
            continue
        n = copy.deepcopy(n)
        n["id"] = _uuid("nodo/" + n["name"])
        if "webhookId" in n:
            n["webhookId"] = _uuid("webhook/" + n["name"])
        for tipo in list(n.get("credentials") or {}):
            if tipo in PROPIAS:
                n["credentials"][tipo] = dict(credenciales[tipo])
            elif tipo not in COMPARTIDAS:
                raise SystemExit(f"{n['name']}: credencial «{tipo}» sin decidir si se comparte")
        nodos.append(n)
    N = {n["name"]: n for n in nodos}
    con = {}
    for origen, salidas in v4["connections"].items():
        if origen in N:
            con[origen] = {tipo: [[c for c in (g or []) if c["node"] in N] for g in grupos]
                           for tipo, grupos in salidas.items()}

    def P(nombre):
        return N[nombre]["parameters"]

    # ── Webhooks propios ─────────────────────────────────────────────────────────────────
    P("Chatwoot")["path"] = RUTA_WEBHOOK
    P("Trigger — Inject Docs from MinIO")["path"] = RUTA_INYECTOR

    # ── Cuenta y bandeja de Chatwoot ─────────────────────────────────────────────────────
    js = P("Message Extractor")["jsCode"]
    js = reemplazar(js, "const conv   = body.conversation || {};",
                    FILTRO_CRECE + "const conv   = body.conversation || {};", "Message Extractor")
    js = reemplazar(js, "const inboxId = conv.inbox_id || body.inbox?.id || 1;",
                    "const inboxId = conv.inbox_id || body.inbox?.id;", "Message Extractor")
    P("Message Extractor")["jsCode"] = inyectar(js, {"CUENTA_CRECE": a.cuenta, "BANDEJA_CRECE": a.bandeja},
                                                "Message Extractor")
    js = P("Chatwoot — Process Contact")["jsCode"]
    js = reemplazar(js, "const inboxId = 1;",
                    "// La bandeja del evento: 'Message Extractor' ya dejo pasar solo la de Crece.\n"
                    "const inboxId = Number(identity.inboxId);", "Chatwoot — Process Contact")
    js = reemplazar(js, "accountId: '1',", f"accountId: '{a.cuenta}',", "Chatwoot — Process Contact")
    P("Chatwoot — Process Contact")["jsCode"] = js
    urls = 0
    for n in nodos:
        url = n["parameters"].get("url")
        if isinstance(url, str) and CHATWOOT_API + "1/" in url:
            n["parameters"]["url"] = url.replace(CHATWOOT_API + "1/", f"{CHATWOOT_API}{a.cuenta}/")
            urls += 1
    if urls != 4:
        raise SystemExit(f"Se esperaban 4 URLs de la cuenta 1 de Chatwoot y hay {urls}: cambio el V4")

    # ── Redis y memoria ──────────────────────────────────────────────────────────────────
    for n in nodos:
        if n["type"] == "n8n-nodes-base.redis":
            campo = "list" if "list" in n["parameters"] else "key"
            clave = n["parameters"][campo]
            if not clave.startswith("=") or clave.startswith("=" + PREFIJO_REDIS):
                raise SystemExit(f"{n['name']}: clave de Redis inesperada")
            n["parameters"][campo] = "=" + PREFIJO_REDIS + clave[1:]
    P("Postgres Chat Memory")["sessionKey"] = reemplazar(
        P("Postgres Chat Memory")["sessionKey"], "=sales-bot-{{", "=" + PERFIL.SESSION_PREFIX + "{{",
        "Postgres Chat Memory")

    # ── Agente ───────────────────────────────────────────────────────────────────────────
    P("AI Sales Agent")["options"]["systemMessage"] = "=" + armar_prompt(a.agenda)
    P("Search_Commercial_Info")["description"] = DESCRIPCION_KB
    P("Format Lead Context")["jsCode"] = inyectar(
        leer("format-lead-context.js"), {"SERVICIOS": servicios(), "MOTIVOS": PERFIL.MOTIVOS_URGENTES},
        "format-lead-context.js")
    P("Parse Agent Output")["jsCode"] = leer("limpiar-whatsapp.js") + "\n" + inyectar(
        leer("parse-agent-output.js"),
        {"MOTIVOS_URGENTES": list(PERFIL.MOTIVOS_URGENTES), "TIPOS_CLIENTE": tipos_cliente(),
         "AGENDA_URL": a.agenda},
        "parse-agent-output.js")

    # ── Guardado del lead ────────────────────────────────────────────────────────────────
    ups = N["Leads Dataset — Upsert"]
    ups["parameters"]["query"] = SQL_UPSERT
    ups["parameters"]["options"]["queryReplacement"] = PARAMS_UPSERT
    ups.pop("onError", None)

    # ── Nota de lead calificado, sin HubSpot ─────────────────────────────────────────────
    cond = P("Lead Qualified?")["conditions"]["conditions"]
    if len(cond) != 1:
        raise SystemExit("Lead Qualified?: cambio la condicion del V4")
    cond[0]["leftValue"] = reemplazar(cond[0]["leftValue"], "json.hubspot_ready", "json.qualified",
                                      "Lead Qualified?")
    P("Chatwoot — Preparar Nota")["jsCode"] = inyectar(
        leer("preparar-nota.js"),
        {"TITULO": f"📋 *Lead calificado — {PERFIL.MARCA['nombre']}*", "SERVICIOS": servicios(),
         "MOTIVOS": PERFIL.MOTIVOS_URGENTES},
        "preparar-nota.js")
    N["Lead Qualified?"]["notes"] = ("El lead quedo calificado (qualified en el JSON del agente): deja la "
                                     "nota privada en Chatwoot, una vez por conversacion.")
    lx, ly = N["Lead Qualified?"]["position"]
    for i, nombre in enumerate(("Chatwoot — Preparar Nota", "Chatwoot — Nota de Lead Calificado",
                                "Chatwoot — Marcar Nota"), start=1):
        N[nombre]["position"] = [lx + 224 * i, ly]

    # ── Base de conocimiento propia ──────────────────────────────────────────────────────
    for nombre in ("Qdrant — Search_Commercial_Info", "Qdrant — Insert Documents"):
        rl = P(nombre)["qdrantCollection"]
        if rl.get("value") != "knowledge_base":
            raise SystemExit(f"{nombre}: coleccion inesperada en el V4")
        P(nombre)["qdrantCollection"] = {"__rl": True, "mode": "list", "value": COLECCION}
        N[nombre]["notes"] = f"Coleccion propia de Crece: {COLECCION}."
    vaciar = P("Qdrant — Vaciar Colección")
    vaciar["url"] = reemplazar(vaciar["url"], "/collections/knowledge_base/", f"/collections/{COLECCION}/",
                               "Qdrant — Vaciar Colección")
    listar = P("MinIO — Listar Commercial")["options"]
    if listar.get("folderKey") != "commercial/":
        raise SystemExit("MinIO — Listar Commercial: carpeta inesperada en el V4")
    listar["folderKey"] = CARPETA_KB
    P("Filtrar Archivos MD")["jsCode"] = reemplazar(P("Filtrar Archivos MD")["jsCode"], "commercial/",
                                                    CARPETA_KB, "Filtrar Archivos MD", veces=2)
    # La coleccion de Crece no existe la primera vez, y vaciar una coleccion que no existe da error y
    # corta la carga. Se crea antes; si ya existe, Qdrant responde error y se sigue igual.
    vx, vy = N["Qdrant — Vaciar Colección"]["position"]
    crear = {
        "parameters": {"method": "PUT", "url": f"http://qdrant:6333/collections/{COLECCION}",
                       "authentication": "predefinedCredentialType", "nodeCredentialType": "qdrantApi",
                       "sendBody": True, "specifyBody": "json",
                       "jsonBody": json.dumps({"vectors": {"size": DIMENSION, "distance": "Cosine"}}),
                       "options": {}},
        "id": _uuid("nodo/Qdrant — Crear Colección"), "name": "Qdrant — Crear Colección",
        "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.4, "position": [vx - 224, vy + 176],
        "credentials": copy.deepcopy(N["Qdrant — Vaciar Colección"]["credentials"]),
        "executeOnce": True, "onError": "continueRegularOutput",
        "notes": "Crea la coleccion la primera vez. Si ya existe, Qdrant responde error y se sigue.",
    }
    nodos.append(crear)
    N[crear["name"]] = crear

    nota = {
        "parameters": {"content": NOTA_ORIGEN, "height": 180, "width": 440},
        "id": _uuid("nodo/Nota — Origen"), "name": "Nota — Origen del flujo",
        "type": "n8n-nodes-base.stickyNote", "typeVersion": 1,
        "position": [N["Chatwoot"]["position"][0], N["Chatwoot"]["position"][1] - 260],
    }
    nodos.append(nota)

    # ── Conexiones nuevas ────────────────────────────────────────────────────────────────
    # Read Current -> Format Lead Context, sin el router PBF en medio.
    con["Leads Dataset — Read Current"]["main"] = [[_conexion("Format Lead Context")]]
    # Calificado -> nota en Chatwoot, sin la cadena de HubSpot.
    con["Lead Qualified?"]["main"] = [[_conexion("Chatwoot — Preparar Nota")]]
    con["Filtrar Archivos MD"]["main"] = [[_conexion("Qdrant — Crear Colección")]]
    con["Qdrant — Crear Colección"] = {"main": [[_conexion("Qdrant — Vaciar Colección")]]}

    cuerpo = {"nodes": nodos, "connections": con}
    huella = hashlib.sha256(json.dumps(cuerpo, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    wf = {
        "name": NOMBRE + (" (BORRADOR)" if pendientes else ""),
        "nodes": nodos,
        "connections": con,
        "pinData": {},
        # Nunca se importa encendido: se enciende a mano, despues de probarlo.
        "active": False,
        "settings": copy.deepcopy(v4.get("settings") or {}),
        "versionId": _uuid("version/" + huella),
        "meta": {"templateCredsSetupCompleted": True},
        "id": ID_FLUJO,
        "tags": [],
    }
    return wf, pendientes


def _textos(valor):
    """Todos los textos de un parametro, recorriendo listas y diccionarios."""
    if isinstance(valor, str):
        yield valor
    elif isinstance(valor, dict):
        for v in valor.values():
            yield from _textos(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _textos(v)


def revisar(wf: dict, v4: dict) -> list[str]:
    """Lo que no puede salir mal en el flujo de Crece. Devuelve los problemas; vacio = listo."""
    errores = []
    nombres = [n["name"] for n in wf["nodes"]]
    N = {n["name"]: n for n in wf["nodes"]}
    if len(set(nombres)) != len(nombres):
        errores.append("hay dos nodos con el mismo nombre")
    if wf.get("id") in FLUJOS_MAU or wf.get("active"):
        errores.append("el flujo tiene el id de un flujo de MAU o se importaria encendido")

    # Conexiones y referencias a otros nodos.
    entrantes = {n: 0 for n in nombres}
    for origen, salidas in wf["connections"].items():
        if origen not in N:
            errores.append(f"conexion desde un nodo que no existe: {origen}")
        for grupos in salidas.values():
            for g in grupos:
                for c in g or []:
                    if c["node"] not in N:
                        errores.append(f"{origen} -> {c['node']}: el destino no existe")
                    else:
                        entrantes[c["node"]] += 1
    for n in wf["nodes"]:
        for t in _textos(n["parameters"]):
            for ref in re.findall(r"""\$\(\s*['"]([^'"]+)['"]\s*\)|\$node\[\s*['"]([^'"]+)['"]\s*\]""", t):
                nombre = ref[0] or ref[1]
                if nombre not in N:
                    errores.append(f"{n['name']} lee el nodo «{nombre}», que no existe")

    # Todo nodo de trabajo tiene que poder alcanzarse desde un disparador.
    disparadores = [n["name"] for n in wf["nodes"]
                    if n["type"] in ("n8n-nodes-base.webhook", "n8n-nodes-base.scheduleTrigger")]
    alcanzados, pila = set(disparadores), list(disparadores)
    while pila:
        for g in wf["connections"].get(pila.pop(), {}).get("main", []):
            for c in g or []:
                if c["node"] not in alcanzados:
                    alcanzados.add(c["node"])
                    pila.append(c["node"])
    for n in wf["nodes"]:
        sub = any(t != "main" for t in wf["connections"].get(n["name"], {}))
        if n["type"] != "n8n-nodes-base.stickyNote" and not sub and n["name"] not in alcanzados:
            errores.append(f"{n['name']}: no lo alcanza ningun disparador")
    for camino in ("HTTP Request", "Leads Dataset — Upsert", "Chatwoot — Marcar Nota", "Qdrant — Insert Documents"):
        if camino not in alcanzados:
            errores.append(f"{camino}: quedo fuera del flujo")

    # Nada de MAU.
    texto = json.dumps(wf, ensure_ascii=False)
    for patron, que in PROHIBIDOS:
        if re.search(patron, texto):
            errores.append(f"quedo {que} (patron {patron!r})")
    for fid in FLUJOS_MAU:
        if fid in texto:
            errores.append(f"quedo el id del flujo de MAU {fid}")
    ids_v4 = {c["id"]: t for n in v4["nodes"] for t, c in (n.get("credentials") or {}).items()}
    for n in wf["nodes"]:
        for tipo, c in (n.get("credentials") or {}).items():
            if tipo in PROPIAS and c["id"] in ids_v4:
                errores.append(f"{n['name']}: usa la credencial «{tipo}» de MAU")
    ganchos_v4 = {n.get("webhookId") for n in v4["nodes"]} - {None}
    rutas_v4 = {n["parameters"].get("path") for n in v4["nodes"] if n["type"] == "n8n-nodes-base.webhook"}
    for n in wf["nodes"]:
        if n.get("webhookId") in ganchos_v4:
            errores.append(f"{n['name']}: comparte el webhookId con el V4")
        if n["type"] == "n8n-nodes-base.webhook" and n["parameters"].get("path") in rutas_v4:
            errores.append(f"{n['name']}: comparte la ruta del webhook con el V4")
        if n["type"] == "n8n-nodes-base.redis":
            clave = n["parameters"].get("list") or n["parameters"].get("key") or ""
            if not clave.startswith("=" + PREFIJO_REDIS):
                errores.append(f"{n['name']}: clave de Redis sin el prefijo {PREFIJO_REDIS}")
        coleccion = (n["parameters"].get("qdrantCollection") or {}).get("value")
        if coleccion is not None and coleccion != COLECCION:
            errores.append(f"{n['name']}: coleccion de Qdrant {coleccion}")
    if PERFIL.SESSION_PREFIX not in N["Postgres Chat Memory"]["parameters"]["sessionKey"]:
        errores.append("la memoria no usa el prefijo de sesion del perfil")
    if PERFIL.SESSION_PREFIX not in N["Leads Dataset — Upsert"]["parameters"]["options"]["queryReplacement"]:
        errores.append("el upsert no usa el prefijo de sesion del perfil")
    # n8n (executionOrder v1) corre las ramas de arriba abajo en el lienzo, cada una hasta el final.
    # Primero la respuesta al cliente; despues el guardado, que sin onError corta la ejecucion si
    # falla; al final la espera de 60 s antes de la nota.
    ramas = [c["node"] for g in wf["connections"].get("Parse Agent Output", {}).get("main", []) for c in g]
    orden = sorted(ramas, key=lambda r: (N[r]["position"][1], N[r]["position"][0]))
    if orden != ["Has Reply?", "Leads Dataset — Upsert", "Redis Set Last TS"]:
        errores.append(f"Parse Agent Output: las ramas correrian en este orden: {orden}")
    prompt = N["AI Sales Agent"]["parameters"]["options"]["systemMessage"]
    if "{{" in prompt or "<!--" in prompt:
        errores.append("el prompt tiene un marcador o un comentario sin quitar")
    return errores


def provisionales() -> list[str]:
    fuentes = [AQUI / "system-prompt.md", *sorted((AQUI / "kb").glob("*.md")),
               RAIZ / "app" / "perfiles" / "crece.py"]
    return [str(f.relative_to(RAIZ)) for f in fuentes if "EJEMPLO" in f.read_text(encoding="utf-8")]


def escribir(wf: dict, salida: Path) -> list[Path]:
    salida.mkdir(parents=True, exist_ok=True)
    destino = salida / ARCHIVO
    destino.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
    kb = salida / "kb"
    if kb.exists():
        shutil.rmtree(kb)
    kb.mkdir()
    escritos = [destino]
    for nombre, texto in armar_kb().items():
        (kb / nombre).write_text(texto, encoding="utf-8")
        escritos.append(kb / nombre)
    return escritos


def main(argv=None) -> dict:
    p = argparse.ArgumentParser(description="Arma el flujo n8n del agente de WhatsApp de Crece.")
    p.add_argument("--v4", default=str(V4_POR_DEFECTO), help="AI Sales Agent V4.json construido (solo lectura)")
    p.add_argument("--salida", default=str(SALIDA_POR_DEFECTO))
    p.add_argument("--cuenta", type=int, default=CUENTA_POR_DEFECTO, help="id de la cuenta de Crece en Chatwoot")
    p.add_argument("--bandeja", type=int, help="id de la bandeja de WhatsApp de Crece en Chatwoot")
    p.add_argument("--agenda", default=PERFIL.LINK_DEMO, help="enlace de la agenda (por defecto CRECE_AGENDA_URL)")
    for arg, nombre in ((a, n) for a, n in PROPIAS.values()):
        p.add_argument(f"--cred-{arg}", help=f"id de la credencial «{nombre}» en n8n")
    a = p.parse_args(argv)
    if a.cuenta == 1:
        raise SystemExit("--cuenta 1 es la cuenta de MAU en Chatwoot")
    if a.agenda and not a.agenda.startswith("https://"):
        raise SystemExit("--agenda tiene que ser un enlace https://")

    v4 = cargar_v4(a.v4)
    wf, pendientes = construir(a, v4)
    errores = revisar(wf, v4)
    if errores:
        raise SystemExit("El flujo de Crece no paso la revision:\n- " + "\n- ".join(errores))
    escritos = escribir(wf, Path(a.salida))

    print(f"{escritos[0]}: {len(wf['nodes'])} nodos, cuenta {a.cuenta}, bandeja {a.bandeja or 'PENDIENTE'}")
    print(f"Base de conocimiento: {len(escritos) - 1} documentos en {escritos[0].parent / 'kb'} "
          f"(subirlos a MinIO, bucket knowledge-base, carpeta {CARPETA_KB})")
    if pendientes:
        print("BORRADOR. Falta, para poder importarlo:\n  " + "\n  ".join(pendientes))
    prov = provisionales()
    if prov:
        print("Provisional (EJEMPLO) hasta que Crece mande sus datos: " + ", ".join(prov))
    return {"flujo": wf, "pendientes": pendientes, "archivos": escritos}


if __name__ == "__main__":
    main()

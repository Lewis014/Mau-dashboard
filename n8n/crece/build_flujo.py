"""Arma los dos flujos n8n de Crece Group: el agente de WhatsApp, a partir del «AI Sales Agent V4»,
y el seguimiento automatico, a partir del «Re-engagement Follow-up».

Lee el V4 ya construido (contatech-aegis/AI Sales Agent V4.json) sin modificarlo ni copiarlo: ese
archivo lleva en claro un token de HubSpot. Se queda con los nodos de SE_QUEDAN, cambia lo que es
de MAU (cuenta y bandeja de Chatwoot, credenciales, claves de Redis, memoria y webhook), pone la
base de conocimiento de Crece dentro del prompt del agente y escribe el flujo de Crece en
n8n/crece/salida/. Del seguimiento de MAU
(contatech-aegis/Re-engagement Follow-up.json, tambien solo lectura) toma los nodos y les pone
el SQL, el codigo y los textos de Crece. No publica nada: los JSON se importan a mano en n8n (ver
docs/instancia-crece.md).

    python n8n/crece/build_flujo.py                    # borrador: sin cuenta, bandeja ni credenciales
    python n8n/crece/build_flujo.py --cuenta ID --bandeja ID --cred-postgres ID --cred-chatwoot ID \\
        --cred-anthropic ID [--agenda URL] [--numero 51XXXXXXXXX] [--v4 RUTA] [--reenganche RUTA] [--salida DIR]

Lo propio de Crece sale de app/perfiles/crece.py (prefijo de la memoria, motivos urgentes,
servicios, marca, agenda y textos del seguimiento), para que los flujos y el dashboard no se
desalineen.
"""

import argparse
import copy
import hashlib
import json
import re
import sys
import unicodedata
import uuid
from pathlib import Path
from urllib.parse import quote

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

# Sin --cuenta, las URL de Chatwoot llevan esto y el flujo es un borrador. La cuenta no tiene
# valor por defecto: Chatwoot le da a la de Crece el id siguiente al crearla, y la instalacion ya
# tiene otras cuentas que no son de Crece.
CUENTA_PENDIENTE = "PENDIENTE"
PREFIJO_REDIS = "crece:"
RUTA_WEBHOOK = "crece-chatwoot-events"
CHATWOOT_API = "http://chatwoot_web:3000/api/v1/accounts/"
# La base de conocimiento (n8n/crece/kb/) va entera en el prompt, y el prompt se manda en cada
# turno: este tope (unos 8.000 tokens) avisa antes de que pese en el costo. Si Crece manda mas que
# esto, conviene recortarla o volver a una busqueda.
TOPE_KB = 30_000
# El modelo del agente. El V4 de MAU usa Haiku 4.5; en la prueba del 21/12/2026 (10 conversaciones)
# Haiku 5.5 cumplio mejor las reglas y costo 7 veces menos.
MODELO_AGENTE = "claude-haiku-5-5"
# Opciones del modelo que no se tocan: Claude Haiku 5.5 rechaza (400) temperatura, topK y topP
# distintos de los suyos y el thinking con presupuesto. Sin ellas, cambiar el modelo es cambiar el id.
OPCIONES_MODELO_PROHIBIDAS = {"temperature", "topK", "topP", "thinking", "thinkingBudget"}

# Flujos de MAU en n8n: un JSON con uno de estos ids pisaria el flujo de MAU al importarse.
FLUJOS_MAU = ("5F4fSXsXg9mCTH55", "Uzco0C1N0v44mctx")
# Credenciales que en Crece son otras. Con las de MAU, los leads irian a la base de MAU, las
# respuestas a su cuenta de Chatwoot y el gasto de IA a su cuenta prepago.
PROPIAS = {
    "postgres":       ("postgres",  "Postgres Crece"),
    "httpHeaderAuth": ("chatwoot",  "Chatwoot Crece"),
    "anthropicApi":   ("anthropic", "Anthropic Crece"),
}
# La que se comparte: el mismo Redis, con las claves de Crece bajo su prefijo.
COMPARTIDAS = ("redis",)

SE_QUEDAN = {
    # Entrada y debounce.
    "Chatwoot", "Has Text Message?", "Message Extractor", "Redis Set To Buffer",
    "Redis Get From Buffer", "Switch", "Wait — Debounce Window (8s)", "Redis Del Buffer",
    "Debounce Message",
    # Contacto en Chatwoot y lectura del lead.
    "Chatwoot — Search Contact", "Chatwoot — Get Conversations", "Chatwoot — Process Contact",
    "Agent Assigned?", "Leads Dataset — Read Current", "Format Lead Context",
    # Agente.
    "AI Sales Agent", "Claude Chat Model", "Postgres Chat Memory",
    # Respuesta y guardado.
    "Parse Agent Output", "Has Reply?", "HTTP Request", "¿Reintentar Una Vez?",
    "Reintento — Mismo Prompt", "Leads Dataset — Upsert",
    # Nota de lead calificado, despues de 60 s sin mensajes nuevos.
    "Redis Set Last TS", "Redis GET Last TS", "Switch1", "Wait 60s Inactivity",
    "Redis SET Retry Count", "Lead Qualified?", "Chatwoot — Preparar Nota",
    "Chatwoot — Nota de Lead Calificado", "Chatwoot — Marcar Nota",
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
    # Base de conocimiento por busqueda (Qdrant, MinIO y embeddings de OpenAI). En Crece va dentro
    # del prompt: es corta, y asi no hace falta una clave de OpenAI (decision del 21/12/2026).
    "Search_Commercial_Info", "Qdrant — Search_Commercial_Info",
    "Claude Model (RAG) - Search_Commercial_Info", "Embeddings OpenAI (Query) - Search_Commercial_Info",
    "Trigger — Inject Docs from MinIO", "Trigger — Midnight Sync", "MinIO — Listar Commercial",
    "Filtrar Archivos MD", "Qdrant — Vaciar Colección", "Recuperar Archivos",
    "Loop sobre Commercial", "MinIO — Descargar Commercial", "Preparar Documento",
    "Preparar Documento para Qdrant", "Qdrant — Insert Documents", "Embeddings OpenAI (Insert)",
    "Document Loader", "Text Splitter — Chunks", "Log Sync OK",
}

# Solo la cuenta y la bandeja de Crece. Va al principio de 'Message Extractor'.
FILTRO_CRECE = """// Solo la cuenta y la bandeja de WhatsApp de Crece (n8n/crece/build_flujo.py). Chatwoot numera
// las bandejas en toda la instalacion, asi que la 1 no es la de Crece.
const CUENTA_CRECE = null;
const BANDEJA_CRECE = null;
if (!CUENTA_CRECE) throw new Error('Falta la cuenta de Crece: armar el flujo con build_flujo.py --cuenta');
if (!BANDEJA_CRECE) throw new Error('Falta la bandeja de Crece: armar el flujo con build_flujo.py --bandeja');
if (body.account && Number(body.account.id) !== CUENTA_CRECE) return [];
if (Number((body.conversation || {}).inbox_id || body.inbox?.id) !== BANDEJA_CRECE) return [];

"""

# El lead que el agente conoce en el turno. Solo lo que sabe la conversacion: la calificacion
# fina (regimen, trabajadores, servicios...) la llena el dashboard al leer la conversacion. Un
# campo vacio no borra lo que ya habia. Sin onError: si una columna falta, la ejecucion queda en
# error y se ve, en vez de perder el lead en silencio. ultimo_mensaje_lead_at es la hora del
# turno (el cliente acaba de escribir): de ahi cuenta el seguimiento la ventana de WhatsApp, y no
# de updated_at, que el dashboard tambien mueve. opt_out solo pasa de false a true.
SQL_UPSERT = """-- Lead de Crece (n8n/crece/build_flujo.py). Parametros: ver queryReplacement.
INSERT INTO leads_dataset AS l (
  lead_id, session_id, contact_name, email, company_name, tax_id, wa_display_name, industry,
  segmento, qualified, canal, fuente_anuncio, fuente_anuncio_at, utm_campaign,
  siguiente_paso, siguiente_paso_fecha, siguiente_paso_autor, siguiente_paso_at,
  prioridad, prioridad_motivo, prioridad_at, captured_at, updated_at, opt_out, ultimo_mensaje_lead_at)
VALUES (
  $1, $2, NULLIF($3, ''), NULLIF($4, ''), NULLIF($5, ''), NULLIF($6, ''), NULLIF($7, ''), NULLIF($8, ''),
  NULLIF($9, ''), $10::boolean, 'whatsapp', NULLIF($11::text, ''),
  CASE WHEN $11::text <> '' THEN NOW() END, COALESCE($12::text, ''),
  NULLIF($13::text, ''),
  CASE WHEN $13::text <> '' THEN (NOW() AT TIME ZONE 'America/Lima')::date END,
  CASE WHEN $13::text <> '' THEN 'bot' END,
  CASE WHEN $13::text <> '' THEN NOW() END,
  CASE WHEN $14::text <> '' THEN 'urgente' END,
  NULLIF($14::text, ''),
  CASE WHEN $14::text <> '' THEN NOW() END,
  NOW(), NOW(), $15::boolean, NOW())
ON CONFLICT (lead_id) DO UPDATE SET
  contact_name    = COALESCE(EXCLUDED.contact_name, l.contact_name),
  email           = COALESCE(EXCLUDED.email, l.email),
  company_name    = COALESCE(EXCLUDED.company_name, l.company_name),
  tax_id          = COALESCE(EXCLUDED.tax_id, l.tax_id),
  wa_display_name = COALESCE(EXCLUDED.wa_display_name, l.wa_display_name),
  industry        = COALESCE(EXCLUDED.industry, l.industry),
  segmento        = COALESCE(EXCLUDED.segmento, l.segmento),
  qualified       = EXCLUDED.qualified OR COALESCE(l.qualified, false),
  -- El origen es el primero que se reconocio: los tres van juntos y no se pisan.
  fuente_anuncio    = COALESCE(l.fuente_anuncio, EXCLUDED.fuente_anuncio),
  fuente_anuncio_at = CASE WHEN l.fuente_anuncio IS NULL THEN EXCLUDED.fuente_anuncio_at ELSE l.fuente_anuncio_at END,
  utm_campaign      = CASE WHEN l.fuente_anuncio IS NULL THEN EXCLUDED.utm_campaign ELSE l.utm_campaign END,
  opt_out         = l.opt_out OR EXCLUDED.opt_out,
  ultimo_mensaje_lead_at = NOW(),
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
    "$json.industry || '', $json.segmento || '', $json.qualified === true, $json.fuente || '', "
    "$json.anuncio || '', $json.siguientePaso || '', $json.urgente || '', $json.noContactar === true ] }}"
)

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
    (r"knowledge_base|knowledge-base", "la base de conocimiento de MAU en Qdrant o MinIO"),
    (r"Search_\w+_Info", "una herramienta de busqueda, que el agente de Crece no tiene"),
    (r"tutorials", "la coleccion de soporte de MAU"),
    (r"\bMAU\b", "la marca MAU"),
    (r"(?i)contatech", "la marca Contatech"),
    (r"(?i)\bdiego\b", "el vendedor de MAU"),
    (r"(?i)\bpbf\b|pbf-2026", "la feria PBF"),
    (r"chatwoot-aisales-events|minio-doc-injector-v2", "un webhook de MAU"),
    (r"commercial/", "la carpeta de MinIO de MAU"),
    (r"(?i)john the boss", "el modo prueba del bot de MAU"),
]

# ── Seguimiento automatico ───────────────────────────────────────────────────────────────
# Segundo flujo: al lead que dejo de responder le escribe el bot, dentro de la ventana de 24 h de
# WhatsApp. Del «Re-engagement Follow-up» de MAU se toman los nodos; el SQL, el codigo, los textos
# y el orden de marcar y mandar son de Crece.
REENGANCHE_POR_DEFECTO = RAIZ.parent / "contatech-aegis" / "Re-engagement Follow-up.json"
ARCHIVO_SEGUIMIENTO = "Seguimiento Crece.json"
NOMBRE_SEGUIMIENTO = f"Seguimiento por WhatsApp — {PERFIL.MARCA['nombre']}"
ID_SEGUIMIENTO = hashlib.sha256(b"crece-seguimiento-whatsapp").hexdigest()[:16]
# WhatsApp deja escribir texto libre hasta 24 h despues del ultimo mensaje del cliente. Se corta
# antes: ultimo_mensaje_lead_at es la hora del guardado del agente, algo despues del mensaje, y el
# flujo corre cada 20 minutos.
VENTANA_HORAS = 22
MARCADO = "¿Quedó marcado?"
# Las conexiones del seguimiento de MAU: si cambian, el armado se detiene para revisarlo.
CONEXIONES_REENGANCHE = {
    ("Every 20 min", 0, "Quiet Hours Guard"), ("Quiet Hours Guard", 0, "Find Cold Leads"),
    ("Find Cold Leads", 0, "Chatwoot — Search Contact"), ("Chatwoot — Search Contact", 0, "Contact Found?"),
    ("Contact Found?", 0, "Chatwoot — Get Conversations"),
    ("Chatwoot — Get Conversations", 0, "Build Follow-up"), ("Build Follow-up", 0, "Has Open Conversation?"),
    ("Has Open Conversation?", 0, "Send Follow-up"), ("Has Open Conversation?", 1, "Window Closed?"),
    ("Send Follow-up", 0, "Mark Follow-up Sent"), ("Window Closed?", 0, "Mark Window Closed"),
}
# Las de Crece: se marca el paso y despues se manda, solo si la marca quedo.
CONEXIONES_SEGUIMIENTO = (CONEXIONES_REENGANCHE - {("Has Open Conversation?", 0, "Send Follow-up"),
                                                   ("Send Follow-up", 0, "Mark Follow-up Sent")}) | {
    ("Has Open Conversation?", 0, "Mark Follow-up Sent"), ("Mark Follow-up Sent", 0, MARCADO),
    (MARCADO, 0, "Send Follow-up"),
}

SQL_BUSCAR = """-- Seguimiento de Crece (n8n/crece/build_flujo.py): leads que dejaron de responder, dentro de la
-- ventana de 24 h de WhatsApp. Todo cuenta desde ultimo_mensaje_lead_at, que el agente escribe en
-- cada turno, y no desde la hora de la ultima edicion del lead, que tambien mueve el dashboard.
SELECT l.lead_id, l.followup_step
  FROM leads_dataset l
 WHERE l.is_test = false
   AND COALESCE(l.qualified, false) = false
   AND l.opt_out = false
   -- Uno por paso, y nunca mas que los textos de 'Build Follow-up' (salen de la misma lista).
   AND l.followup_step < {n}
   AND l.ultimo_mensaje_lead_at > NOW() - INTERVAL '{ventana} hours'
   AND GREATEST(l.ultimo_mensaje_lead_at, l.followup_sent_at) < NOW() - INTERVAL '{espera} hours'
   -- Meta rechazo un envio (131047): fuera hasta que el cliente vuelva a escribir.
   AND (l.window_closed_at IS NULL OR l.ultimo_mensaje_lead_at > l.window_closed_at)
   -- Pidio una persona o una reunion, o es prioritario: le escribe el equipo.
   AND l.prioridad_motivo IS NULL
   -- El equipo ya lo atiende: la misma regla que el aviso de lead sin atender.
   AND NOT {atendido}
 ORDER BY GREATEST(l.ultimo_mensaje_lead_at, l.followup_sent_at)
 LIMIT 25"""

SQL_MARCAR = """-- Marca el paso ANTES de mandar el mensaje, y solo si el lead sigue en el paso que se leyo: dos
-- corridas cruzadas no mandan el mismo mensaje dos veces, y si Chatwoot falla el mensaje se pierde
-- en vez de repetirse. A lo mas uno por paso. Devuelve lo que necesita 'Send Follow-up'.
UPDATE leads_dataset
   SET followup_step = $2, followup_sent_at = NOW()
 WHERE lead_id = $1 AND followup_step = $2 - 1
RETURNING lead_id, $3::bigint AS conversation_id, $4::text AS content"""
PARAMS_MARCAR = "={{ [$json.leadId, $json.nextStep, $json.conversationId, $json.content] }}"

SQL_VENTANA = """-- Saca al lead de la cola del seguimiento: Meta rechazo el ultimo envio con 131047, o su conversacion
-- no admite el seguimiento (cerrada, fuera de ventana o con una persona asignada). Vuelve solo si el
-- cliente escribe de nuevo (su ultimo_mensaje_lead_at pasa a window_closed_at).
UPDATE leads_dataset SET window_closed_at = NOW() WHERE lead_id = $1"""
SACAR = "={{ $json.sacarDeLaCola }}"

NOTA_SEGUIMIENTO = (f"## Seguimiento de {PERFIL.MARCA['nombre']}\nLo arma `n8n/crece/build_flujo.py`, junto con "
                    "el agente. Los textos, la espera y el horario estan en app/perfiles/crece.py. No se "
                    "edita a mano: se cambia el perfil y se vuelve a importar.")


def _uuid(semilla: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "crece-flujo/" + semilla))


def reemplazar(texto: str, viejo: str, nuevo: str, donde: str, veces: int = 1) -> str:
    n = texto.count(viejo)
    if n != veces:
        raise SystemExit(f"{donde}: se esperaba {veces} vez «{viejo[:70]}» y aparece {n}. "
                         "Cambio el V4: revisar build_flujo.py antes de seguir.")
    return texto.replace(viejo, nuevo)


def _cuenta(a) -> str:
    """La cuenta de Crece en las URL de Chatwoot, o la marca del borrador."""
    return str(a.cuenta) if a.cuenta else CUENTA_PENDIENTE


def _cuenta_y_bandeja(a) -> list[str]:
    pendientes = []
    if not a.cuenta:
        pendientes.append("--cuenta: el id de la cuenta de Crece en Chatwoot, el que sale en su URL "
                          "(…/app/accounts/<id>/…) despues de crearla")
    if not a.bandeja:
        pendientes.append("--bandeja: el id de la bandeja de WhatsApp de Crece en Chatwoot")
    return pendientes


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


def normalizar(texto: str) -> str:
    """Como normalizar() de origen.js: sin tildes, mayusculas ni signos."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", texto) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", sin_tildes.lower()).strip()


def origenes() -> list[dict]:
    """ORIGENES del perfil para origen.js. Cada texto tiene que distinguirse de los demas."""
    lista = [{"nombre": o["nombre"], "texto": normalizar(o["texto"])} for o in PERFIL.ORIGENES]
    if PERFIL.ORIGEN_ANUNCIO not in [o["nombre"] for o in lista]:
        raise SystemExit("ORIGENES: falta el del anuncio (ORIGEN_ANUNCIO)")
    for o in lista:
        if o["nombre"] == PERFIL.ORIGEN_ANUNCIO:
            continue
        # Uno corto («hola») marcaria a cualquiera que lo escriba por su cuenta.
        if len(o["texto"].split()) < 4:
            raise SystemExit(f"ORIGENES: el texto de «{o['nombre']}» necesita al menos 4 palabras")
        for otro in lista:
            if otro is not o and f" {o['texto']} " in f" {otro['texto']} ":
                raise SystemExit(f"ORIGENES: el texto de «{o['nombre']}» esta dentro del de «{otro['nombre']}»")
    return lista


def enlaces(numero: str) -> dict[str, str]:
    """El enlace de WhatsApp de cada origen, para publicarlo en su sitio."""
    return {o["nombre"]: f"https://wa.me/{numero}?text={quote(o['texto'], safe='')}"
            for o in PERFIL.ORIGENES if o["texto"]}


def tipos_cliente() -> list[str]:
    """Los valores de segmento del extractor del dashboard: el agente escribe la misma columna."""
    return [v for v in PERFIL.EXTRACT_TOOL["input_schema"]["properties"]["segmento"]["enum"] if v]


def servicios() -> dict:
    return {k: d["nombre"] for k, d in PERFIL.MODULOS.items()}


def motivos_agente() -> dict:
    """Los avisos como los lee el agente en la memoria del cliente. Que es prioritario no se le dice:
    lo repetia al cliente."""
    return {**PERFIL.MOTIVOS_URGENTES, "lead_prioritario": "Sí, un asesor lo va a contactar"}


def armar_prompt(agenda: str) -> str:
    lista = "\n".join(f"- {d['nombre']} (clave: {k}): {d['desc']}" for k, d in PERFIL.MODULOS.items())
    kb = "\n\n".join(t.strip() for t in armar_kb().values())
    if agenda:
        paso = (f"- Para agendar, comparte este enlace: {agenda}. El cliente elige el día y la hora; "
                "tú nunca confirmas una hora.")
    else:
        paso = ("- No hay agenda ni enlace para reservar: nunca los menciones. Cuando el cliente quiera la reunión, dile que un asesor "
                "le escribe hoy para coordinar el día y la hora, y pon \"pide_reunion\" en urgente.")
    prompt = (sin_comentarios(leer("system-prompt.md"))
              .replace("{{MARCA}}", PERFIL.MARCA["nombre"])
              .replace("{{SERVICIOS}}", lista)
              .replace("{{AGENDA}}", paso)
              .replace("{{TIPOS_CLIENTE}}", ", ".join(f'"{t}"' for t in tipos_cliente()))
              .replace("{{BASE_CONOCIMIENTO}}", kb.strip()))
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
    """Los documentos de n8n/crece/kb/, en el orden de su nombre (1-, 2-...), ya sin comentarios.
    Van en el prompt."""
    docs = {}
    for plantilla in sorted((AQUI / "kb").glob("*.md")):
        texto = sin_comentarios(plantilla.read_text(encoding="utf-8")).replace("{{MARCA}}", PERFIL.MARCA["nombre"])
        # El prompt es una expresion de n8n: un {{ o un }} se evaluaria.
        if "{{" in texto or "}}" in texto:
            raise SystemExit(f"kb/{plantilla.name}: quedo un marcador sin reemplazar o unas llaves dobles")
        docs[plantilla.name] = texto
    if not docs:
        raise SystemExit("n8n/crece/kb/ esta vacia: el agente no tendria de donde sacar la informacion")
    total = sum(len(t) for t in docs.values())
    if total > TOPE_KB:
        raise SystemExit(f"n8n/crece/kb/ tiene {total} caracteres y el tope es {TOPE_KB}: va entera en "
                         "cada turno. Recortarla, o subir TOPE_KB sabiendo lo que cuesta.")
    return docs


def cargar_v4(ruta) -> dict:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise SystemExit(f"No esta el V4 en {ruta}: pasar su ruta con --v4")
    return json.loads(ruta.read_text(encoding="utf-8"))


def cargar_reenganche(ruta) -> dict:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise SystemExit(f"No esta el Re-engagement Follow-up en {ruta}: pasar su ruta con --reenganche")
    return json.loads(ruta.read_text(encoding="utf-8"))


def _conexion(destino: str) -> dict:
    return {"node": destino, "type": "main", "index": 0}


def _pares(conexiones: dict) -> set:
    """Las conexiones main como (origen, salida, destino)."""
    return {(origen, i, c["node"]) for origen, salidas in conexiones.items()
            for i, grupo in enumerate(salidas.get("main", [])) for c in grupo or []}


def _conexiones(pares) -> dict:
    con = {}
    for origen, salida, destino in sorted(pares):
        grupos = con.setdefault(origen, {"main": []})["main"]
        while len(grupos) <= salida:
            grupos.append([])
        grupos[salida].append(_conexion(destino))
    return con


def _credenciales(a, de_mau: list, tipos) -> tuple[dict, list[str]]:
    """La credencial de Crece de cada tipo (--cred-*) y las que faltan. Rechaza las de MAU."""
    ids_mau = {tipo: {c["id"] for f in de_mau for n in f["nodes"]
                      for t, c in (n.get("credentials") or {}).items() if t == tipo} for tipo in tipos}
    credenciales, pendientes = {}, []
    for tipo in tipos:
        arg, nombre = PROPIAS[tipo]
        cid = getattr(a, f"cred_{arg}")
        if not cid:
            pendientes.append(f"--cred-{arg}: el id de la credencial «{nombre}» en n8n")
            cid = f"pendiente-{arg}-crece"
        if cid in ids_mau[tipo]:
            raise SystemExit(f"--cred-{arg}: es la credencial de MAU. Crece usa una propia.")
        credenciales[tipo] = {"id": cid, "name": nombre}
    return credenciales, pendientes


def mensajes_seguimiento(agenda: str) -> list[str]:
    """Los textos del seguimiento (SEGUIMIENTO_MENSAJES). Sin el enlace de la agenda: lo manda el
    agente cuando el cliente dice que si, y asi queda el siguiente paso «Confirmar la reunión»."""
    mensajes = list(PERFIL.SEGUIMIENTO_MENSAJES)
    if not mensajes or not all(isinstance(m, str) and m.strip() for m in mensajes):
        raise SystemExit("SEGUIMIENTO_MENSAJES: hace falta al menos un texto, y ninguno vacio")
    if agenda and any(agenda in m for m in mensajes):
        raise SystemExit("SEGUIMIENTO_MENSAJES: el enlace de la agenda lo manda el agente, no el seguimiento")
    return mensajes


def etapas_sql() -> str:
    """Las etiquetas de etapa del perfil (grupo estado) como arreglo de SQL."""
    valores = [t["v"] for g in PERFIL.ETIQUETAS if g["key"] == "estado" for t in g["tags"]]
    if not valores or not all(re.fullmatch(r"[a-z][a-z0-9_]*", v) for v in valores):
        raise SystemExit(f"Etapas sin nombre valido para el SQL: {valores!r}")
    return "ARRAY[" + ", ".join(f"'{v}'" for v in valores) + "]::text[]"


def atendido_sql(etapas: str) -> str:
    """«El equipo ya dejo rastro en este lead»: la condicion de _atendido en app/alertas.py, con las
    etapas escritas en vez del parametro (tests/test_seguimiento_crece.py comprueba que coinciden)."""
    return (f"(l.outcome_tags && {etapas}"
            " OR COALESCE(l.siguiente_paso_autor, 'bot') <> 'bot'"
            " OR EXISTS (SELECT 1 FROM lead_notas n WHERE n.lead_id = l.lead_id))")


def sql_buscar() -> str:
    return SQL_BUSCAR.format(n=len(PERFIL.SEGUIMIENTO_MENSAJES), ventana=VENTANA_HORAS,
                             espera=PERFIL.SEGUIMIENTO_ESPERA_HORAS, atendido=atendido_sql(etapas_sql()))


def construir(a, v4: dict) -> tuple[dict, list[str]]:
    nombres = [n["name"] for n in v4["nodes"]]
    if len(set(nombres)) != len(nombres):
        raise SystemExit("El V4 tiene dos nodos con el mismo nombre")
    sin_decidir = set(nombres) - SE_QUEDAN - SE_VAN
    faltan = (SE_QUEDAN | SE_VAN) - set(nombres)
    if sin_decidir or faltan:
        raise SystemExit("El V4 cambio. Nodos nuevos sin decidir si van a Crece: "
                         f"{sorted(sin_decidir)}. Nodos que ya no estan: {sorted(faltan)}")

    pendientes = _cuenta_y_bandeja(a)
    credenciales, faltan = _credenciales(a, [v4], PROPIAS)
    pendientes += faltan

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

    # ── Cuenta y bandeja de Chatwoot ─────────────────────────────────────────────────────
    js = P("Message Extractor")["jsCode"]
    js = reemplazar(js, "const conv   = body.conversation || {};",
                    FILTRO_CRECE + "const conv   = body.conversation || {};", "Message Extractor")
    js = reemplazar(js, "const inboxId = conv.inbox_id || body.inbox?.id || 1;",
                    "const inboxId = conv.inbox_id || body.inbox?.id;", "Message Extractor")
    # El origen: del anuncio (referral) o del texto del enlace, en vez de las UTM del V4.
    js = reemplazar(js, "const attrs   = conv.additional_attributes || {};\n", "", "Message Extractor")
    js = reemplazar(js, "utmSource:             attrs.utm_source || attrs.source_type || 'organic',\n"
                        "      utmCampaign:           attrs.utm_campaign || attrs.source_id || ''",
                    "...origenDelMensaje(body)", "Message Extractor")
    P("Message Extractor")["jsCode"] = inyectar(
        leer("origen.js") + js,
        {"CUENTA_CRECE": a.cuenta, "BANDEJA_CRECE": a.bandeja, "ORIGENES": origenes(),
         "ORIGEN_ANUNCIO": PERFIL.ORIGEN_ANUNCIO}, "Message Extractor")
    # El texto del enlace suele ser el primero de varios mensajes seguidos, y el buffer se queda con
    # los datos del ultimo.
    js = P("Debounce Message")["jsCode"]
    js = reemplazar(js, "return {\n  ...lastMessage,\n",
                    "const conOrigen = parsedMessages.find(m => m.fuente) || lastMessage;\n\n"
                    "return {\n  ...lastMessage,\n  fuente: conOrigen.fuente,\n  anuncio: conOrigen.anuncio,\n",
                    "Debounce Message")
    P("Debounce Message")["jsCode"] = js
    js = P("Chatwoot — Process Contact")["jsCode"]
    js = reemplazar(js, "const inboxId = 1;",
                    "// La bandeja del evento: 'Message Extractor' ya dejo pasar solo la de Crece.\n"
                    "const inboxId = Number(identity.inboxId);", "Chatwoot — Process Contact")
    js = reemplazar(js, "accountId: '1',", f"accountId: '{_cuenta(a)}',", "Chatwoot — Process Contact")
    P("Chatwoot — Process Contact")["jsCode"] = js
    urls = 0
    for n in nodos:
        url = n["parameters"].get("url")
        if isinstance(url, str) and CHATWOOT_API + "1/" in url:
            n["parameters"]["url"] = url.replace(CHATWOOT_API + "1/", f"{CHATWOOT_API}{_cuenta(a)}/")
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
    P("Claude Chat Model")["model"] = {"__rl": True, "mode": "id", "value": MODELO_AGENTE}
    P("Format Lead Context")["jsCode"] = inyectar(
        leer("format-lead-context.js"), {"SERVICIOS": servicios(), "MOTIVOS": motivos_agente(),
                                         "SEGUIMIENTO": mensajes_seguimiento(a.agenda)},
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


def construir_seguimiento(a, v4: dict, base: dict) -> tuple[dict, list[str]]:
    """El flujo de seguimiento de Crece, desde el «Re-engagement Follow-up» de MAU (base)."""
    nombres = [n["name"] for n in base["nodes"]]
    esperados = {o for o, _, _ in CONEXIONES_REENGANCHE} | {d for _, _, d in CONEXIONES_REENGANCHE}
    if len(set(nombres)) != len(nombres) or set(nombres) != esperados or \
            _pares(base["connections"]) != CONEXIONES_REENGANCHE:
        raise SystemExit("El Re-engagement Follow-up cambio (nodos o conexiones): revisar "
                         f"construir_seguimiento. Nodos: {sorted(nombres)}")
    espera = PERFIL.SEGUIMIENTO_ESPERA_HORAS
    desde, hasta = PERFIL.SEGUIMIENTO_HORARIO
    if not (isinstance(espera, int) and 1 <= espera < VENTANA_HORAS):
        raise SystemExit(f"SEGUIMIENTO_ESPERA_HORAS: entre 1 y {VENTANA_HORAS - 1} horas")
    if not (isinstance(desde, int) and isinstance(hasta, int) and 0 <= desde < hasta <= 24):
        raise SystemExit("SEGUIMIENTO_HORARIO: (desde, hasta) en horas enteras, desde < hasta")
    mensajes = mensajes_seguimiento(a.agenda)

    pendientes = _cuenta_y_bandeja(a)
    credenciales, faltan = _credenciales(a, [v4, base], ("postgres", "httpHeaderAuth"))
    pendientes += faltan

    nodos = []
    for n in base["nodes"]:
        n = copy.deepcopy(n)
        n["id"] = _uuid("seguimiento/nodo/" + n["name"])
        for tipo in list(n.get("credentials") or {}):
            if tipo not in credenciales:
                raise SystemExit(f"{n['name']}: credencial «{tipo}» sin decidir en el seguimiento")
            n["credentials"][tipo] = dict(credenciales[tipo])
        nodos.append(n)
    N = {n["name"]: n for n in nodos}

    def P(nombre):
        return N[nombre]["parameters"]

    urls = 0
    for n in nodos:
        url = n["parameters"].get("url")
        if isinstance(url, str) and CHATWOOT_API + "1/" in url:
            n["parameters"]["url"] = url.replace(CHATWOOT_API + "1/", f"{CHATWOOT_API}{_cuenta(a)}/")
            urls += 1
    if urls != 3:
        raise SystemExit(f"Se esperaban 3 URLs de la cuenta 1 de Chatwoot en el seguimiento y hay {urls}")

    P("Quiet Hours Guard")["jsCode"] = inyectar(leer("seguimiento-horario.js"),
                                                {"DESDE": desde, "HASTA": hasta}, "seguimiento-horario.js")
    if P("Build Follow-up").get("mode") != "runOnceForEachItem":
        raise SystemExit("Build Follow-up: el seguimiento de MAU ya no corre por item")
    P("Build Follow-up")["jsCode"] = inyectar(
        leer("seguimiento-mensaje.js"),
        {"MENSAJES": mensajes, "BANDEJA": a.bandeja, "ESPERA_HORAS": espera}, "seguimiento-mensaje.js")
    P("Find Cold Leads")["query"] = sql_buscar()
    P("Mark Follow-up Sent")["query"] = SQL_MARCAR
    P("Mark Follow-up Sent")["options"]["queryReplacement"] = PARAMS_MARCAR
    if P("Mark Window Closed")["options"].get("queryReplacement") != "={{ [$json.leadId] }}":
        raise SystemExit("Mark Window Closed: cambiaron sus parametros en el seguimiento de MAU")
    P("Mark Window Closed")["query"] = SQL_VENTANA
    # No solo el 131047: todo lo que no se arregla solo sale de la cola (seguimiento-mensaje.js).
    cond = P("Window Closed?")["conditions"]["conditions"]
    if [c["leftValue"] for c in cond] != ["={{ $json.windowClosed }}"]:
        raise SystemExit("Window Closed?: cambio la condicion en el seguimiento de MAU")
    cond[0]["leftValue"] = SACAR
    N["Window Closed?"]["notes"] = ("Saca de la cola, hasta que el cliente vuelva a escribir, al lead que no "
                                    "se puede seguir: si se quedara, ocuparia un lugar de los 25 por hasta 22 h.")

    # Se manda despues de marcar: los datos llegan en la fila que devuelve la marca.
    envio = N["Send Follow-up"]
    envio["parameters"]["url"] = reemplazar(envio["parameters"]["url"], "{{ $json.conversationId }}",
                                            "{{ $json.conversation_id }}", "Send Follow-up")
    cuerpo = {p["name"]: p["value"] for p in envio["parameters"]["bodyParameters"]["parameters"]}
    if cuerpo != {"content": "={{ $json.content }}", "message_type": "outgoing", "private": "false"}:
        raise SystemExit("Send Follow-up: cambio el cuerpo del envio en el seguimiento de MAU")
    # Uno que falla no frena a los demas: ya estan marcados y no se volverian a intentar.
    envio["onError"] = "continueRegularOutput"

    marcado = copy.deepcopy(N["Contact Found?"])
    marcado["name"] = MARCADO
    marcado["id"] = _uuid("seguimiento/nodo/" + MARCADO)
    cond = marcado["parameters"]["conditions"]["conditions"]
    if len(cond) != 1:
        raise SystemExit("Contact Found?: cambio la condicion en el seguimiento de MAU")
    cond[0]["id"] = "cond-marcado"
    cond[0]["leftValue"] = "={{ !!$json.conversation_id }}"
    marcado["notes"] = ("Sigue solo el lead cuyo paso se acaba de marcar. Si otra corrida lo marco "
                        "antes, la marca no devuelve fila y no se manda nada.")
    nodos.append(marcado)
    N[MARCADO] = marcado
    x, y = envio["position"]
    N["Mark Follow-up Sent"]["position"] = [x, y]
    marcado["position"] = [x + 200, y]
    envio["position"] = [x + 400, y]

    N["Find Cold Leads"]["notes"] = (f"Hasta {len(mensajes)} mensajes por lead, cada "
                                     f"{espera} h sin respuesta, dentro de las {VENTANA_HORAS} h "
                                     "desde su ultimo mensaje.")
    N["Mark Follow-up Sent"]["notes"] = "Marca antes de mandar: a lo mas un mensaje por paso."
    gx, gy = N["Every 20 min"]["position"]
    nodos.append({
        "parameters": {"content": NOTA_SEGUIMIENTO, "height": 180, "width": 440},
        "id": _uuid("seguimiento/nodo/Nota — Origen"), "name": "Nota — Origen del flujo",
        "type": "n8n-nodes-base.stickyNote", "typeVersion": 1, "position": [gx, gy - 260],
    })

    con = _conexiones(CONEXIONES_SEGUIMIENTO)
    huella = hashlib.sha256(json.dumps({"nodes": nodos, "connections": con}, ensure_ascii=False,
                                       sort_keys=True).encode()).hexdigest()
    wf = {
        "name": NOMBRE_SEGUIMIENTO + (" (BORRADOR)" if pendientes else ""),
        "nodes": nodos,
        "connections": con,
        "pinData": {},
        # Se enciende a mano, despues de probar el agente.
        "active": False,
        "settings": copy.deepcopy(base.get("settings") or {}),
        "versionId": _uuid("seguimiento/version/" + huella),
        "meta": {"templateCredsSetupCompleted": True},
        "id": ID_SEGUIMIENTO,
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


def _revisar_comun(wf: dict, de_mau: list) -> tuple[list[str], set]:
    """Lo que vale para los dos flujos de Crece: conexiones, referencias, nada de MAU. Devuelve los
    problemas y los nodos que alcanza algun disparador."""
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

    # Nada de MAU.
    texto = json.dumps(wf, ensure_ascii=False)
    for patron, que in PROHIBIDOS:
        if re.search(patron, texto):
            errores.append(f"quedo {que} (patron {patron!r})")
    for fid in FLUJOS_MAU:
        if fid in texto:
            errores.append(f"quedo el id del flujo de MAU {fid}")
    nodos_mau = [n for f in de_mau for n in f["nodes"]]
    ids_mau = {c["id"] for n in nodos_mau for c in (n.get("credentials") or {}).values()}
    for n in wf["nodes"]:
        for tipo, c in (n.get("credentials") or {}).items():
            if tipo in PROPIAS and c["id"] in ids_mau:
                errores.append(f"{n['name']}: usa la credencial «{tipo}» de MAU")
    ganchos_v4 = {n.get("webhookId") for n in nodos_mau} - {None}
    rutas_v4 = {n["parameters"].get("path") for n in nodos_mau if n["type"] == "n8n-nodes-base.webhook"}
    for n in wf["nodes"]:
        if n.get("webhookId") in ganchos_v4:
            errores.append(f"{n['name']}: comparte el webhookId con el V4")
        if n["type"] == "n8n-nodes-base.webhook" and n["parameters"].get("path") in rutas_v4:
            errores.append(f"{n['name']}: comparte la ruta del webhook con el V4")
        if n["type"] == "n8n-nodes-base.redis":
            clave = n["parameters"].get("list") or n["parameters"].get("key") or ""
            if not clave.startswith("=" + PREFIJO_REDIS):
                errores.append(f"{n['name']}: clave de Redis sin el prefijo {PREFIJO_REDIS}")
    return errores, alcanzados


def revisar(wf: dict, v4: dict) -> list[str]:
    """Lo que no puede salir mal en el flujo del agente. Devuelve los problemas; vacio = listo."""
    errores, alcanzados = _revisar_comun(wf, [v4])
    N = {n["name"]: n for n in wf["nodes"]}
    for camino in ("HTTP Request", "Leads Dataset — Upsert", "Chatwoot — Marcar Nota"):
        if camino not in alcanzados:
            errores.append(f"{camino}: quedo fuera del flujo")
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
    # El agente no tiene herramientas: lo que sabe de Crece esta en el prompt.
    herramientas = [o for o, s in wf["connections"].items() for g in s.get("ai_tool", []) for c in g or []
                    if c["node"] == "AI Sales Agent"]
    if herramientas:
        errores.append(f"AI Sales Agent: le quedaron herramientas {sorted(herramientas)}")
    opciones = set(N["Claude Chat Model"]["parameters"].get("options") or {}) & OPCIONES_MODELO_PROHIBIDAS
    if opciones:
        errores.append(f"Claude Chat Model: opciones {sorted(opciones)}, que Claude Haiku 5.5 rechaza")
    return errores


def revisar_seguimiento(wf: dict, v4: dict, base: dict) -> list[str]:
    """Lo que no puede salir mal en el flujo de seguimiento. Vacio = listo."""
    errores, alcanzados = _revisar_comun(wf, [v4, base])
    N = {n["name"]: n for n in wf["nodes"]}
    if wf.get("id") == ID_FLUJO:
        errores.append("el seguimiento tiene el id del flujo del agente")
    if _pares(wf["connections"]) != CONEXIONES_SEGUIMIENTO:
        errores.append("las conexiones no son las del seguimiento (marcar antes de mandar)")
    for camino in ("Send Follow-up", "Mark Window Closed"):
        if camino not in alcanzados:
            errores.append(f"{camino}: quedo fuera del flujo")
    if any(n["type"] == "n8n-nodes-base.webhook" for n in wf["nodes"]):
        errores.append("el seguimiento no tiene webhooks")
    buscar = re.sub(r"--[^\n]*", "", N["Find Cold Leads"]["parameters"]["query"])
    if "updated_at" in buscar or "ultimo_mensaje_lead_at" not in buscar:
        errores.append("Find Cold Leads: la ventana se cuenta desde ultimo_mensaje_lead_at")
    if f"followup_step < {len(PERFIL.SEGUIMIENTO_MENSAJES)}" not in buscar:
        errores.append("Find Cold Leads: el tope no es la cantidad de textos")
    if N["Build Follow-up"]["parameters"].get("mode") != "runOnceForEachItem":
        errores.append("Build Follow-up: tiene que correr por item")
    if [c["leftValue"] for c in N["Window Closed?"]["parameters"]["conditions"]["conditions"]] != [SACAR]:
        errores.append("Window Closed?: tiene que sacar de la cola todo lo que no se puede seguir")
    return errores


def provisionales() -> list[str]:
    fuentes = [AQUI / "system-prompt.md", *sorted((AQUI / "kb").glob("*.md")),
               RAIZ / "app" / "perfiles" / "crece.py"]
    return [str(f.relative_to(RAIZ)) for f in fuentes if "EJEMPLO" in f.read_text(encoding="utf-8")]


def escribir(wf: dict, seguimiento: dict, salida: Path) -> list[Path]:
    """Los dos flujos, en ese orden. La base de conocimiento ya va dentro del prompt del agente."""
    salida.mkdir(parents=True, exist_ok=True)
    escritos = []
    for flujo, archivo in ((wf, ARCHIVO), (seguimiento, ARCHIVO_SEGUIMIENTO)):
        destino = salida / archivo
        destino.write_text(json.dumps(flujo, ensure_ascii=False, indent=2), encoding="utf-8")
        escritos.append(destino)
    return escritos


def main(argv=None) -> dict:
    p = argparse.ArgumentParser(description="Arma los flujos n8n de Crece: el agente de WhatsApp y el seguimiento.")
    p.add_argument("--v4", default=str(V4_POR_DEFECTO), help="AI Sales Agent V4.json construido (solo lectura)")
    p.add_argument("--reenganche", default=str(REENGANCHE_POR_DEFECTO),
                   help="Re-engagement Follow-up.json de MAU (solo lectura)")
    p.add_argument("--salida", default=str(SALIDA_POR_DEFECTO))
    p.add_argument("--cuenta", type=int, help="id de la cuenta de Crece en Chatwoot (sale en su URL)")
    p.add_argument("--bandeja", type=int, help="id de la bandeja de WhatsApp de Crece en Chatwoot")
    p.add_argument("--agenda", default=PERFIL.LINK_DEMO, help="enlace de la agenda (por defecto CRECE_AGENDA_URL)")
    p.add_argument("--numero", help="numero de WhatsApp de Crece con codigo de pais, solo digitos: imprime "
                                    "el enlace de cada origen")
    for arg, nombre in ((a, n) for a, n in PROPIAS.values()):
        p.add_argument(f"--cred-{arg}", help=f"id de la credencial «{nombre}» en n8n")
    a = p.parse_args(argv)
    if a.cuenta == 1:
        raise SystemExit("--cuenta 1 es la cuenta de MAU en Chatwoot")
    if a.cuenta is not None and a.cuenta < 1:
        raise SystemExit("--cuenta tiene que ser el id de la cuenta de Crece en Chatwoot")
    if a.agenda and not a.agenda.startswith("https://"):
        raise SystemExit("--agenda tiene que ser un enlace https://")
    if a.numero and not re.fullmatch(r"[1-9]\d{9,14}", a.numero):
        raise SystemExit("--numero va con codigo de pais y solo digitos, por ejemplo 51987654321")

    v4 = cargar_v4(a.v4)
    base = cargar_reenganche(a.reenganche)
    wf, pendientes = construir(a, v4)
    seguimiento, _ = construir_seguimiento(a, v4, base)
    errores = revisar(wf, v4) + [f"seguimiento: {e}" for e in revisar_seguimiento(seguimiento, v4, base)]
    if errores:
        raise SystemExit("El flujo de Crece no paso la revision:\n- " + "\n- ".join(errores))
    escritos = escribir(wf, seguimiento, Path(a.salida))

    print(f"{escritos[0]}: {len(wf['nodes'])} nodos, cuenta {_cuenta(a)}, bandeja {a.bandeja or 'PENDIENTE'}")
    desde, hasta = PERFIL.SEGUIMIENTO_HORARIO
    print(f"{escritos[1]}: {len(PERFIL.SEGUIMIENTO_MENSAJES)} mensajes, tras "
          f"{PERFIL.SEGUIMIENTO_ESPERA_HORAS} h sin respuesta, de {desde} a {hasta} h (Lima)")
    kb = armar_kb()
    print(f"Base de conocimiento: {len(kb)} documentos dentro del prompt, "
          f"{sum(len(t) for t in kb.values())} de {TOPE_KB} caracteres")
    if a.numero:
        print("Enlaces para publicar:")
        for nombre, url in enlaces(a.numero).items():
            print(f"  {nombre}: {url}")
    if pendientes:
        print("BORRADOR. Falta, para poder importarlo:\n  " + "\n  ".join(pendientes))
    prov = provisionales()
    if prov:
        print("Provisional (EJEMPLO) hasta que Crece mande sus datos: " + ", ".join(prov))
    return {"flujo": wf, "seguimiento": seguimiento, "pendientes": pendientes, "archivos": escritos}


if __name__ == "__main__":
    main()

"""
Backfill de leads_dataset desde los transcripts crudos de las conversaciones.

FUENTE POR DEFECTO: Chatwoot (API). Es la fuente de verdad — contiene TODOS los
mensajes (lead + bot + agente humano). La memoria del bot (`n8n_chat_histories`)
solo guarda lead+bot y NO registra lo que pasa cuando un humano toma la
conversacion (~20% de los casos), introduciendo un sesgo de censura justo en los
leads mas valiosos. Por eso el dataset se reconstruye desde Chatwoot.
Fuente alterna `--source n8n` queda como fallback.

Re-extrae las features estructuradas con Claude (tool-use, JSON forzado).
Decisiones del doc de tesis que respeta:
  - Re-extraccion desde texto crudo, no del JSON viejo de handoff.
  - Anti-alucinacion: num_rucs / volumen_comprobantes solo si el lead dio cifra explicita.
  - Filtra sesiones con < 2 turnos humanos sustantivos (basura tipo "Hola"/"Hola").
  - Upsert preserva columnas manuales (outcome_tags, outcome*, captured_at, is_test) y las del flujo n8n.
  - Marca el lead de prueba conocido (51934226756) como is_test.

Uso (dentro del contenedor del dashboard):
    docker compose exec dashboard python -m app.backfill                 # Chatwoot
    docker compose exec dashboard python -m app.backfill --dry-run --limit 5
    docker compose exec dashboard python -m app.backfill --source n8n    # fallback
    docker compose exec dashboard python -m app.backfill --only-lead 51999999999

Env relevante:
    DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD  -> Postgres compartido con n8n
    ANTHROPIC_API_KEY                            -> extraccion
    EXTRACT_MODEL (default claude-sonnet-4-6)    -> modelo del extractor
    CHATWOOT_HOST (default http://chatwoot_web:3000)
    CHATWOOT_ACCOUNT_ID (default 1), CHATWOOT_INBOX_ID (default 1)
    CHATWOOT_API_TOKEN                           -> token de acceso a la API de Chatwoot
    CHATWOOT_BOT_AGENT_ID (opcional)             -> sender.id del bot; si no, se auto-detecta
"""

import argparse
import asyncio
import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

import asyncpg
import anthropic

from app.consumo import registrar_consumo

# ── Constantes de negocio ────────────────────────────────────────────────────

SESSION_PREFIX = "sales-bot-"
TEST_LEADS = {"51934226756"}          # primer lead capturado (Douglas / correo de Piero)
MIN_SUBSTANTIVE_HUMAN_TURNS = 2       # filtro anti-basura
SUBSTANTIVE_MIN_CHARS = 15            # un turno humano "cuenta" si supera esto

EXTRACT_MODEL = os.getenv("EXTRACT_MODEL", "claude-sonnet-4-6")

CHATWOOT_HOST = os.getenv("CHATWOOT_HOST", "http://chatwoot_web:3000")
CHATWOOT_ACCOUNT = os.getenv("CHATWOOT_ACCOUNT_ID", "1")
CHATWOOT_INBOX = int(os.getenv("CHATWOOT_INBOX_ID", "1"))
CHATWOOT_TOKEN = os.getenv("CHATWOOT_API_TOKEN", "")

# Como escribe y consulta el lead. Salen del texto libre, no de sus respuestas al bot: la
# prueba de 30 (10/09/2026) mostro que sin esa distincion el modelo clasificaba a cualquiera
# que contestara dos palabras. De aqui salen dos dimensiones del reparto por afinidad
# (app/afinidad.py); ver docs/reparto-metodo-2-afinidad.md.
ESTILO_REGLAS = (
    "- La primera linea del LEAD suele ser la plantilla del anuncio de Meta (\"Hola, soy un "
    "estudio contable...\"): NO la escribio el, no cuenta para nada.\n"
    "- 'estilo_consulta' y 'dominio_tecnico' se juzgan SOLO por lo que el lead pregunta o "
    "cuenta por iniciativa propia. Contestar a una pregunta del BOT (un nombre, 'Todos', "
    "'Manual', una cifra) NO es consultar: si eso es todo lo que hay, deja null.\n"
    "- 'dominio_tecnico' es 'alto' solo con vocabulario tecnico explicito (SIRE, PLE, "
    "credito fiscal, libros electronicos, integracion, API). En cualquier otro caso null: "
    "'bajo' no aporta nada y hoy se lo llevaria cualquiera que escriba dos palabras."
)

ESTILO_PROPS = {
    "estilo_consulta": {
        "type": ["string", "null"],
        "enum": ["directo", "explorador", None],
        "description": ("Como consulta el lead POR INICIATIVA PROPIA. 'directo': formulo una "
                        "pregunta o peticion concreta (precio, demo, requisitos, si se integra "
                        "con X, como funciona). 'explorador': pidio que le contaran o explicaran "
                        "sin concretar ('cuentame de todo', 'mas informacion', 'que ofrecen'). "
                        "null: no pregunto nada por su cuenta, solo respondio al bot."),
    },
    "dominio_tecnico": {
        "type": ["string", "null"],
        "enum": ["alto", None],
        "description": ("'alto' SOLO si el lead uso vocabulario contable o tecnico especifico "
                        "(SIRE, PLE, credito fiscal, libros electronicos, detracciones, "
                        "integracion, API, XML). En cualquier otro caso null."),
    },
}

SYSTEM_PROMPT = (
    "Eres un analista de datos de Contatech. MAU es el asistente contable virtual "
    "B2B (Peru/LATAM) que vende 3 modulos: COMUNICA (notificaciones SUNAT multi-RUC), "
    "VALIDA (validacion masiva de comprobantes) y PROCESA (registro contable automatico "
    "con integracion a CONCAR/EXIGE/Contasis/Starsoft/Odoo).\n\n"
    "Recibiras la transcripcion de una conversacion real de WhatsApp entre un lead y el "
    "equipo de ventas (turnos LEAD, BOT y AGENTE humano). Extrae UNICAMENTE las features "
    "estructuradas respaldadas por el texto. Reglas estrictas:\n"
    "- NUNCA inventes ni infieras numeros. 'num_rucs' y 'volumen_comprobantes' solo se "
    "llenan si el lead dio una cifra explicita; si no, dejalos en null.\n"
    "- Usa unicamente los valores permitidos en cada enum; si no aplica o no se sabe, deja null.\n"
    "- 'dolor_principal' e 'industry' son texto libre corto (<= 8 palabras), solo si el lead lo expreso.\n"
    "- 'pidio_demo' es true solo si el lead pidio explicitamente una demo/reunion/llamada.\n"
    "- 'qualified' es un heuristico: true si el lead mostro intencion real (dio datos de "
    "contacto, pidio precio/demo, describio su operacion). No es el resultado de venta.\n"
    + ESTILO_REGLAS
)

EXTRACT_TOOL = {
    "name": "registrar_lead",
    "description": "Registra las features estructuradas extraidas de la conversacion del lead.",
    "input_schema": {
        "type": "object",
        "properties": {
            "contact_name": {"type": ["string", "null"], "description": "Nombre de la persona, si lo dio."},
            "email": {"type": ["string", "null"]},
            "company_name": {"type": ["string", "null"], "description": "Razon social o nombre comercial, si lo dio."},
            "tax_id": {"type": ["string", "null"], "description": "RUC (11 digitos) SOLO si el lead lo escribio."},
            "industry": {"type": ["string", "null"], "description": "Rubro/sector, texto corto, solo si se menciona."},
            "segmento": {
                "type": ["string", "null"],
                "enum": ["independiente", "estudio", "empresa", None],
                "description": "Contador independiente, estudio contable, o empresa.",
            },
            "num_rucs": {"type": ["integer", "null"], "description": "Cantidad de RUCs que maneja. SOLO si dio numero explicito."},
            "volumen_comprobantes": {"type": ["integer", "null"], "description": "Comprobantes/mes. SOLO si dio numero explicito."},
            "modulos_interes": {
                "type": "array",
                "items": {"type": "string", "enum": ["comunica", "valida", "procesa"]},
                "description": "Modulos por los que el lead mostro interes. Vacio si ninguno claro.",
            },
            "solucion_actual": {
                "type": ["string", "null"],
                "enum": ["manual", "concar", "exige", "contasis", "starsoft", "odoo", "otro", "ninguno", None],
                "description": "Que usa hoy el lead.",
            },
            "objecion": {
                "type": ["string", "null"],
                "enum": ["precio", "tiene_personal", "integracion", "pensarlo", "ninguna", None],
            },
            "urgencia": {"type": ["string", "null"], "enum": ["alta", "media", "baja", None]},
            "pidio_demo": {"type": "boolean"},
            "dolor_principal": {"type": ["string", "null"], "description": "Problema concreto que expreso el lead, texto corto."},
            "tipo_lead": {"type": ["string", "null"], "description": "Juicio cualitativo libre del agente (ej. 'caliente', 'curioso')."},
            "ticket_estimado": {"type": ["string", "null"], "description": "Estimacion de ticket si se infiere del contexto, ej. '< S/300/mes'."},
            "qualified": {"type": "boolean"},
            **ESTILO_PROPS,
        },
        "required": ["modulos_interes", "pidio_demo", "qualified"],
    },
}

FEATURE_COLS = [
    "contact_name", "email", "company_name", "tax_id", "industry", "segmento",
    "num_rucs", "volumen_comprobantes", "modulos_interes", "solucion_actual",
    "objecion", "urgencia", "pidio_demo", "dolor_principal", "tipo_lead",
    "ticket_estimado", "qualified", "estilo_consulta", "dominio_tecnico",
]


# ── Fuente Chatwoot (API) ────────────────────────────────────────────────────

def _cw_get(path: str, params: Optional[dict] = None) -> dict:
    url = f"{CHATWOOT_HOST}/api/v1/accounts/{CHATWOOT_ACCOUNT}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"api_access_token": CHATWOOT_TOKEN})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def cw_list_conversations() -> list[dict]:
    """Lista todas las conversaciones del inbox de WhatsApp (paginado)."""
    convs, page = [], 1
    while True:
        data = _cw_get("/conversations", {
            "status": "all", "assignee_type": "all",
            "inbox_id": CHATWOOT_INBOX, "page": page,
        })
        payload = (data.get("data") or {}).get("payload") or []
        if not payload:
            break
        convs.extend(payload)
        page += 1
    return convs


def cw_messages(conv_id: int) -> list[dict]:
    """Trae TODOS los mensajes de una conversacion (paginado hacia atras)."""
    msgs: list[dict] = []
    before: Optional[int] = None
    while True:
        params = {"before": before} if before else None
        data = _cw_get(f"/conversations/{conv_id}/messages", params)
        payload = data.get("payload") or []
        if not payload:
            break
        msgs = payload + msgs
        before = min(m.get("id", 0) for m in payload)
        if len(payload) < 20:
            break
    return msgs


def _source_id_del_contacto(contact_id: Any) -> str:
    """El source_id del contacto en el inbox de WhatsApp ('PE.…'), o '' si no se pudo leer.

    WhatsApp ya no manda el telefono de los usuarios con nombre de usuario (BSUID). Para ellos
    el bot ('Message Extractor' en n8n) usa como lead_id el source_id del contacto en la
    bandeja, y el listado de conversaciones no lo trae: hay que pedir el detalle del contacto.
    """
    try:
        data = _cw_get(f"/contacts/{contact_id}")
    except Exception as e:  # noqa: BLE001 — un contacto no tumba la pasada
        print(f"[warn] contacto {contact_id}: no se pudo leer su source_id -> {e}")
        return ""
    contacto = data.get("payload") or data
    for ci in contacto.get("contact_inboxes") or []:
        if (ci.get("inbox") or {}).get("id") == CHATWOOT_INBOX and ci.get("source_id"):
            return str(ci["source_id"]).strip()
    return ""


def conversaciones_por_lead(convs: list[dict], desde: Optional[float] = None) -> dict[str, list[int]]:
    """Agrupa las conversaciones del inbox por lead_id, con la misma llave que usa el bot.

    Un lead puede tener varias conversaciones: se juntan todas. La llave es el telefono sin
    '+' o, si el contacto no tiene telefono, su source_id en la bandeja. Antes solo se miraba
    el telefono y esos leads (el 15 % de diciembre) se quedaban sin conversacion guardada.
    No se cae a sender.identifier ni a 'cw-<id>' como hace el bot en ultimo caso: el upsert del
    backfill crearia con esa llave un lead que no es el que el bot tiene en la tabla.

    desde (epoch): solo los leads con alguna conversacion movida desde entonces. Asi la pasada
    corta pide el detalle de contacto solo para los pocos que escribieron hace poco.
    """
    por_contacto: dict[tuple, list[dict]] = {}
    for cv in convs:
        if cv.get("inbox_id") != CHATWOOT_INBOX:
            continue
        sender = (cv.get("meta") or {}).get("sender") or {}
        phone = (sender.get("phone_number") or "").replace("+", "").strip()
        clave = ("tel", phone) if phone else ("contacto", sender.get("id"))
        if clave[1] in (None, ""):
            continue
        por_contacto.setdefault(clave, []).append(cv)

    salida: dict[str, list[int]] = {}
    for (tipo, valor), lista in por_contacto.items():
        if desde is not None and not any(
                isinstance(t := cv.get("last_activity_at"), (int, float)) and t >= desde for cv in lista):
            continue
        lead_id = valor if tipo == "tel" else _source_id_del_contacto(valor)
        if lead_id:
            salida.setdefault(lead_id, []).extend(cv["id"] for cv in lista)
    return salida


LOCAL_TZ = os.getenv("LOCAL_TZ", "America/Lima")

# sender.id del bot detectado en la ultima pasada completa. La pasada corta de la feria trae
# pocas conversaciones y ahi el conteo puede equivocarse si un humano escribio mas que el bot.
_bot_id_detectado: Any = None


def transcript_con_hora(messages: list[dict], bot_id: Any) -> str:
    """La misma conversacion que transcript_from_chatwoot, con la hora de Lima en cada linea.

    Va a la columna transcript_ts, que solo lee el dashboard. No reemplaza a `transcript`: de
    ese texto sale la huella que decide si hay que volver a extraer con Claude, y cambiarle el
    formato haria re-extraer (y pagar) todos los leads de una vez.
    """
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        zona = ZoneInfo(LOCAL_TZ)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        zona = timezone(timedelta(hours=-5))   # Lima, sin horario de verano
    lines: list[str] = []
    for m in sorted(messages, key=lambda x: x.get("id", 0)):
        if m.get("private"):
            continue
        mt = m.get("message_type")
        content = (m.get("content") or "").strip()
        if not content or mt == 2:
            continue
        if mt == 0:
            speaker = "LEAD"
        else:
            sid = (m.get("sender") or {}).get("id")
            speaker = "BOT" if bot_id is not None and sid == bot_id else "AGENTE"
        ts = m.get("created_at")
        hora = datetime.fromtimestamp(ts, zona).strftime("%d/%m %H:%M") if isinstance(ts, (int, float)) else "--/-- --:--"
        lines.append(f"[{hora}] {speaker}: {content}")
    return "\n".join(lines)


async def guardar_transcript_ts(conn: asyncpg.Connection, lead_id: str, texto: str) -> bool:
    """Escribe la conversacion con hora. No toca updated_at: no es actividad del lead."""
    r = await conn.execute(
        "UPDATE leads_dataset SET transcript_ts = $2 "
        "WHERE lead_id = $1 AND transcript_ts IS DISTINCT FROM $2",
        lead_id, texto,
    )
    return r != "UPDATE 0"


def transcript_from_chatwoot(messages: list[dict], bot_id: Any) -> tuple[str, int, int, bool]:
    """Reconstruye (texto, total_mensajes, turnos_humanos_sustantivos, hubo_humano).

    message_type: 0=incoming(LEAD), 1=outgoing, 2=activity, 3=template.
    El bot publica via una cuenta de agente (sender.id == bot_id). Cualquier otro
    sender saliente es un AGENTE humano real. Se omiten notas privadas y actividad.
    """
    lines: list[str] = []
    total = substantive = 0
    hubo_humano = False
    for m in sorted(messages, key=lambda x: x.get("id", 0)):
        if m.get("private"):
            continue
        mt = m.get("message_type")
        content = (m.get("content") or "").strip()
        if not content or mt == 2:
            continue
        total += 1
        if mt == 0:
            speaker = "LEAD"
            if len(content) >= SUBSTANTIVE_MIN_CHARS:
                substantive += 1
        else:
            sid = (m.get("sender") or {}).get("id")
            if bot_id is not None and sid == bot_id:
                speaker = "BOT"
            else:
                speaker = "AGENTE"
                hubo_humano = True
        lines.append(f"{speaker}: {content}")
    return "\n".join(lines), total, substantive, hubo_humano


# ── Fuente n8n (fallback) ────────────────────────────────────────────────────

def _msg_role_content(message: Any) -> tuple[Optional[str], str]:
    if not isinstance(message, dict):
        return None, ""
    role = message.get("type") or message.get("role")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    if not role:
        role = data.get("type") or data.get("role")
    content = message.get("content")
    if content is None:
        content = data.get("content")
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict)]
        content = " ".join(p for p in parts if p)
    if not isinstance(content, str):
        content = "" if content is None else str(content)
    return role, content.strip()


def transcript_from_n8n(rows: list[asyncpg.Record]) -> tuple[str, int, int]:
    lines: list[str] = []
    total = substantive = 0
    for r in rows:
        raw = r["message"]
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                continue
        role, content = _msg_role_content(raw)
        if not content:
            continue
        total += 1
        if role in ("human", "user"):
            speaker = "LEAD"
            if len(content) >= SUBSTANTIVE_MIN_CHARS:
                substantive += 1
        elif role in ("ai", "assistant"):
            speaker = "BOT"
        else:
            speaker = (role or "?").upper()
        lines.append(f"{speaker}: {content}")
    return "\n".join(lines), total, substantive


# ── Extraccion ───────────────────────────────────────────────────────────────

def extract_features(client: anthropic.Anthropic, transcript: str) -> tuple[dict, dict]:
    """Devuelve (features, consumo): lo extraido y lo que costo y tardo la llamada.

    El consumo sale de la propia respuesta de la API, que ya trae los tokens cobrados; lo
    guarda quien llama (ver app/consumo.py).
    """
    t0 = time.perf_counter()
    msg = client.messages.create(
        model=EXTRACT_MODEL,
        max_tokens=1024,
        system=SYSTEM_PROMPT,
        tools=[EXTRACT_TOOL],
        tool_choice={"type": "tool", "name": "registrar_lead"},
        messages=[{"role": "user", "content": f"Transcripcion:\n\n{transcript}"}],
    )
    consumo = {
        "modelo": EXTRACT_MODEL,
        "tokens_entrada": msg.usage.input_tokens,
        "tokens_salida": msg.usage.output_tokens,
        "duracion_ms": round((time.perf_counter() - t0) * 1000),
    }
    for block in msg.content:
        if block.type == "tool_use" and block.name == "registrar_lead":
            return dict(block.input), consumo
    raise RuntimeError("El modelo no devolvio tool_use registrar_lead")


def normalize(features: dict, *, message_count: int) -> dict:
    out: dict[str, Any] = {col: features.get(col) for col in FEATURE_COLS}
    out["modulos_interes"] = out.get("modulos_interes") or []
    out["pidio_demo"] = bool(out.get("pidio_demo"))
    out["qualified"] = bool(out.get("qualified"))
    out["message_count"] = message_count
    out["canal"] = "whatsapp"
    return out


# ── Upsert ───────────────────────────────────────────────────────────────────

UPSERT_SQL = """
INSERT INTO leads_dataset (
    lead_id, session_id,
    contact_name, email, company_name, tax_id, industry, segmento,
    num_rucs, volumen_comprobantes, modulos_interes, solucion_actual,
    objecion, urgencia, pidio_demo, dolor_principal, tipo_lead,
    ticket_estimado, qualified, message_count, canal, transcript, is_test,
    estilo_consulta, dominio_tecnico,
    captured_at, updated_at
) VALUES (
    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16,
    $17, $18, $19, $20, $21, $22, $23, $24, $25,
    COALESCE(to_timestamp($26), NOW()), NOW()
)
ON CONFLICT (lead_id) DO UPDATE SET
    -- Identidad y juicios del agente: el flujo n8n en vivo es autoritativo.
    session_id           = COALESCE(NULLIF(EXCLUDED.session_id, ''), leads_dataset.session_id),
    contact_name         = COALESCE(NULLIF(EXCLUDED.contact_name, ''), leads_dataset.contact_name),
    email                = COALESCE(NULLIF(EXCLUDED.email, ''), leads_dataset.email),
    company_name         = COALESCE(NULLIF(EXCLUDED.company_name, ''), leads_dataset.company_name),
    tax_id               = COALESCE(NULLIF(EXCLUDED.tax_id, ''), leads_dataset.tax_id),
    industry             = COALESCE(NULLIF(EXCLUDED.industry, ''), leads_dataset.industry),
    tipo_lead            = COALESCE(NULLIF(EXCLUDED.tipo_lead, ''), leads_dataset.tipo_lead),
    ticket_estimado      = COALESCE(NULLIF(EXCLUDED.ticket_estimado, ''), leads_dataset.ticket_estimado),
    qualified            = EXCLUDED.qualified OR COALESCE(leads_dataset.qualified, false),
    -- Features analiticas nuevas: el backfill es la UNICA fuente -> sobrescribe.
    segmento             = EXCLUDED.segmento,
    num_rucs             = EXCLUDED.num_rucs,
    volumen_comprobantes = EXCLUDED.volumen_comprobantes,
    modulos_interes      = EXCLUDED.modulos_interes,
    solucion_actual      = EXCLUDED.solucion_actual,
    objecion             = EXCLUDED.objecion,
    urgencia             = EXCLUDED.urgencia,
    pidio_demo           = EXCLUDED.pidio_demo,
    dolor_principal      = EXCLUDED.dolor_principal,
    -- COALESCE y no asignacion directa: si esta pasada no vio texto libre (null) pero la de
    -- app/estilo_leads.py si lo vio, borrarlo seria perder trabajo ya hecho.
    estilo_consulta      = COALESCE(EXCLUDED.estilo_consulta, leads_dataset.estilo_consulta),
    dominio_tecnico      = COALESCE(EXCLUDED.dominio_tecnico, leads_dataset.dominio_tecnico),
    message_count        = EXCLUDED.message_count,
    canal                = COALESCE(NULLIF(EXCLUDED.canal, ''), leads_dataset.canal),
    transcript           = EXCLUDED.transcript,
    -- Si la conversacion cambio, el score viejo se calculo con un texto incompleto y ya no
    -- vale: se anula para que score_leads (que busca justo los NULL) lo recalcule solo. Sin
    -- esto el porcentaje se quedaba viejo para siempre y sin forma de saber cuales.
    conversion_prob      = CASE WHEN leads_dataset.transcript IS DISTINCT FROM EXCLUDED.transcript
                                THEN NULL ELSE leads_dataset.conversion_prob END,
    is_test              = leads_dataset.is_test OR EXCLUDED.is_test,
    updated_at           = NOW()
-- NO se tocan: outcome_tags, outcome (derivado de ellas), outcome_date, outcome_source,
-- siguiente_paso* ni captured_at — son el trabajo manual del dashboard;
-- tampoco lead_notas, que es una tabla aparte y muere con el lead (ON DELETE CASCADE);
-- ni las columnas del flujo n8n (interest, domain, score, meet_url, utm_*, job_title...).
-- captured_at solo se fija en el INSERT (contacto que n8n nunca registro): se usa la
-- fecha del primer mensaje real, no NOW(), para no inventar un pico de captacion hoy.
"""


async def upsert_lead(conn: asyncpg.Connection, lead_id: str, session_id: str,
                      data: dict, transcript: str, first_ts: Optional[float]) -> None:
    await conn.execute(
        UPSERT_SQL,
        lead_id, session_id,
        data["contact_name"], data["email"], data["company_name"], data["tax_id"],
        data["industry"], data["segmento"], data["num_rucs"], data["volumen_comprobantes"],
        data["modulos_interes"], data["solucion_actual"], data["objecion"], data["urgencia"],
        data["pidio_demo"], data["dolor_principal"], data["tipo_lead"], data["ticket_estimado"],
        data["qualified"], data["message_count"], data["canal"], transcript,
        lead_id in TEST_LEADS, data["estilo_consulta"], data["dominio_tecnico"], first_ts,
    )


# ── Registro de la pasada ────────────────────────────────────────────────────

REGISTRO_SQL = """
INSERT INTO pasadas_backfill (
    origen, conversaciones, ultima_actividad,
    nuevos, sin_cambios, descartados, errores, fallo, duracion_s
) VALUES ($1, $2, to_timestamp($3::double precision), $4, $5, $6, $7, $8, $9)
"""


async def registrar_pasada(conn: asyncpg.Connection, origen: str, c: dict,
                           fallo: Optional[str] = None,
                           duracion_s: Optional[float] = None) -> None:
    """Deja constancia de la pasada: cuando corrio, que trajo y hasta cuando llega la fuente.

    Existe porque sin esto no hay forma de saber si el dashboard esta al dia. Paso de verdad:
    la entrada de leads estuvo tres dias parada y en pantalla todo se veia normal, porque el
    unico dato con pinta de reciente (updated_at) lo mueve el sync de planes cada mañana aunque
    no haya entrado un solo mensaje. La columna que importa es `ultima_actividad`.
    """
    await conn.execute(
        REGISTRO_SQL, origen, c.get("conversaciones"),
        float(ua) if (ua := c.get("ultima_actividad")) else None,
        c.get("ok", 0), c.get("igual", 0), c.get("skip", 0), c.get("err", 0), fallo, duracion_s,
    )


# ── Procesamiento comun (independiente de la fuente) ─────────────────────────

def _huella(transcript: str) -> str:
    """Hash del transcript, para detectar si la conversacion cambio sin guardar el texto."""
    return hashlib.sha1((transcript or "").encode("utf-8")).hexdigest()


async def process_one(args, conn, client, lead_id, transcript, total, substantive, c,
                      first_ts: Optional[float] = None) -> None:
    session_id = SESSION_PREFIX + lead_id
    if getattr(args, "skip_existing", False) and lead_id in args._existing:
        c["exist"] = c.get("exist", 0) + 1
        return
    # Conversacion identica a la ya guardada: re-extraer daria lo mismo y cuesta una llamada
    # a Claude por lead. Es lo que hace que la pasada diaria salga casi gratis: solo paga por
    # lo nuevo y por lo que de verdad siguio hablando.
    if not getattr(args, "reextraer", False) and _huella(transcript) == args._huellas.get(lead_id):
        c["igual"] = c.get("igual", 0) + 1
        return
    if substantive < MIN_SUBSTANTIVE_HUMAN_TURNS:
        print(f"[skip] {lead_id}: {substantive} turnos humanos sustantivos (< {MIN_SUBSTANTIVE_HUMAN_TURNS})")
        c["skip"] += 1
        return
    try:
        features, consumo = extract_features(client, transcript)
        data = normalize(features, message_count=total)
    except Exception as e:  # noqa: BLE001
        print(f"[err ] {lead_id}: extraccion fallo -> {e}")
        c["err"] += 1
        return

    tag = " [TEST]" if lead_id in TEST_LEADS else ""
    if args.dry_run:
        print(f"[dry ] {lead_id}{tag}  msgs={total}  ->")
        print("       " + json.dumps(data, ensure_ascii=False, default=str))
    else:
        await upsert_lead(conn, lead_id, session_id, data, transcript, first_ts)
        # Despues del upsert y no antes: la fila apunta al lead, y uno recien llegado aun no
        # existiria en la tabla.
        await registrar_consumo(conn, "extraccion", lead_id, getattr(args, "origen", "cli"), consumo)
        mods = ",".join(data["modulos_interes"]) or "-"
        print(f"[ok  ] {lead_id}{tag}  msgs={total}  seg={data['segmento'] or '-'}  "
              f"rucs={data['num_rucs']}  mods={mods}  qual={data['qualified']}")
    c["ok"] += 1


# ── Orquestacion por fuente ──────────────────────────────────────────────────

async def run_chatwoot(args, conn, client, c) -> None:
    if not CHATWOOT_TOKEN:
        raise SystemExit("Falta CHATWOOT_API_TOKEN en el entorno.")
    convs = [cv for cv in cw_list_conversations() if cv.get("inbox_id") == CHATWOOT_INBOX]

    # Ultima vez que se movio ALGO en el inbox. Sale de la lista que ya se acaba de traer, sin
    # una sola llamada extra, y es el unico dato que responde de verdad «¿cuando escribio el
    # ultimo lead?»: updated_at lo tocan el scoring y el sync de planes aunque no entre nada,
    # y captured_at solo se mueve con leads nuevos, no cuando una conversacion vieja sigue.
    # De aqui cuelga todo el aviso de frescura (ver registrar_pasada y app/alertas.py).
    marcas = [t for cv in convs
              if isinstance(t := cv.get("last_activity_at"), (int, float)) and t]
    c["conversaciones"] = len(convs)
    c["ultima_actividad"] = max(marcas) if marcas else None

    # La llave es el lead_id del bot: telefono, o source_id si WhatsApp no manda telefono.
    by_phone = conversaciones_por_lead(convs)

    # Pase 1: traer todos los mensajes y detectar al bot (sender saliente dominante).
    msgs_by_phone: dict[str, list[dict]] = {}
    tally: dict[Any, int] = {}
    for phone, conv_ids in by_phone.items():
        msgs: list[dict] = []
        for cid in conv_ids:
            try:
                msgs += cw_messages(cid)
            except Exception as e:  # noqa: BLE001
                print(f"[warn] {phone}: fallo trayendo conv {cid} -> {e}")
        msgs_by_phone[phone] = msgs
        for m in msgs:
            if m.get("message_type") == 1 and not m.get("private"):
                sid = (m.get("sender") or {}).get("id")
                if sid is not None:
                    tally[sid] = tally.get(sid, 0) + 1

    bot_id = os.getenv("CHATWOOT_BOT_AGENT_ID")
    bot_id = int(bot_id) if bot_id else (max(tally, key=tally.get) if tally else None)
    global _bot_id_detectado
    _bot_id_detectado = bot_id

    print(f"Contactos (telefonos) en inbox {CHATWOOT_INBOX}: {len(by_phone)}  "
          f"| bot sender.id detectado: {bot_id}  "
          f"(fuente=chatwoot, modelo={EXTRACT_MODEL}, dry_run={args.dry_run})\n")

    # Pase 2: etiquetar (BOT vs AGENTE humano), extraer y upsert.
    for phone, msgs in msgs_by_phone.items():
        if args.only_lead and phone != args.only_lead:
            continue
        if args.limit and c["ok"] >= args.limit:
            break
        transcript, total, substantive, hubo_humano = transcript_from_chatwoot(msgs, bot_id)
        if hubo_humano:
            c["humano"] = c.get("humano", 0) + 1
        # La conversacion con hora se guarda para TODOS los leads con al menos un mensaje,
        # tambien los que el filtro de turnos sustantivos deja sin extraer: es lo que el
        # dashboard muestra, y no cuesta ninguna llamada a Claude.
        if not args.dry_run and any(m.get("message_type") == 0 for m in msgs):
            if await guardar_transcript_ts(conn, phone, transcript_con_hora(msgs, bot_id)):
                c["con_hora"] = c.get("con_hora", 0) + 1
        # Fecha del primer mensaje (epoch): solo se usa si el lead aun no existe en la tabla.
        stamps = [m["created_at"] for m in msgs if isinstance(m.get("created_at"), (int, float))]
        await process_one(args, conn, client, phone, transcript, total, substantive, c,
                          min(stamps) if stamps else None)


async def run_n8n(args, conn, client, c) -> None:
    if args.only_lead:
        rows = await conn.fetch(
            "SELECT session_id, id, message FROM n8n_chat_histories "
            "WHERE session_id = $1 ORDER BY id", SESSION_PREFIX + args.only_lead)
    else:
        rows = await conn.fetch(
            "SELECT session_id, id, message FROM n8n_chat_histories ORDER BY session_id, id")
    sessions: dict[str, list] = {}
    for r in rows:
        sessions.setdefault(r["session_id"], []).append(r)

    print(f"Sesiones en n8n_chat_histories: {len(sessions)}  "
          f"(fuente=n8n, modelo={EXTRACT_MODEL}, dry_run={args.dry_run})\n")

    for session_id, srows in sessions.items():
        if args.limit and c["ok"] >= args.limit:
            break
        if not session_id or not session_id.startswith(SESSION_PREFIX):
            print(f"[skip] {session_id!r}: sin prefijo {SESSION_PREFIX}")
            c["skip"] += 1
            continue
        lead_id = session_id[len(SESSION_PREFIX):]
        transcript, total, substantive = transcript_from_n8n(srows)
        await process_one(args, conn, client, lead_id, transcript, total, substantive, c)


async def run(args: argparse.Namespace) -> None:
    inicio = time.monotonic()
    conn = await asyncpg.connect(
        host=os.getenv("DB_HOST", "postgres"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "n8n"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
    )
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    c = {"ok": 0, "skip": 0, "err": 0}

    # --skip-existing: omite leads que ya tienen transcript (evita re-llamar a Claude).
    args._existing = set()
    if args.skip_existing:
        rows = await conn.fetch(
            "SELECT lead_id FROM leads_dataset WHERE transcript IS NOT NULL AND length(transcript) > 0"
        )
        args._existing = {r["lead_id"] for r in rows}
        print(f"skip-existing: {len(args._existing)} leads ya tienen transcript, se omitiran.\n")

    # Huella del transcript guardado de cada lead, para no re-extraer lo que no cambio.
    args._huellas = {}
    if not getattr(args, "reextraer", False):
        args._huellas = {
            r["lead_id"]: _huella(r["transcript"])
            for r in await conn.fetch(
                "SELECT lead_id, transcript FROM leads_dataset WHERE transcript IS NOT NULL"
            )
        }

    fallo: Optional[str] = None
    completada = False
    try:
        if args.source == "chatwoot":
            await run_chatwoot(args, conn, client, c)
        else:
            await run_n8n(args, conn, client, c)

        if not args.dry_run and not args.only_lead:
            for tl in TEST_LEADS:
                await conn.execute("UPDATE leads_dataset SET is_test = true WHERE lead_id = $1", tl)

        humano = c.get("humano", 0)
        exist = c.get("exist", 0)
        igual = c.get("igual", 0)
        print(f"\nResumen: procesados={c['ok']}  sin-cambios={igual}  saltados={c['skip']}"
              f"  errores={c['err']}"
              + (f"  ya-existentes={exist}" if args.skip_existing else "")
              + (f"  | con intervencion humana={humano}" if args.source == "chatwoot" else ""))
        completada = True
        return c
    except (Exception, SystemExit) as e:  # noqa: BLE001 — se anota y se vuelve a lanzar
        fallo = f"{type(e).__name__}: {e}"
        raise
    finally:
        # Se registra tambien la pasada que revento: «no pudo correr» es justo lo que hay que
        # avisar, y sin dejar rastro se confundiria con «no habia nada nuevo», que es el mismo
        # silencio con causa opuesta. Las parciales quedan fuera (dry-run, --only-lead,
        # --limit): son una foto incompleta y falsearian la frescura.
        parcial = bool(args.dry_run or args.only_lead or args.limit)
        if (completada or fallo) and not parcial:
            try:
                await registrar_pasada(conn, getattr(args, "origen", "cli"), c, fallo,
                                       time.monotonic() - inicio)
            except Exception as e:  # noqa: BLE001 — anotar no puede tumbar la pasada
                print(f"[registro] no se pudo anotar la pasada: {e}", flush=True)
        await conn.close()


# Ventana de la pasada corta: leads con alguna conversacion movida en estas horas.
VENTANA_RECIENTES_HORAS = float(os.getenv("TRANSCRIPTS_VENTANA_HORAS", "48"))


async def actualizar_transcripts_recientes() -> dict:
    """Pasada corta: la conversacion con hora de los leads que escribieron hace poco.

    La pasada completa corre una vez al dia (07:00), y quien revisa los leads del dia (las
    campañas de Meta, la prueba de cada boton) no puede esperar a mañana para leerlos. Esta
    trae de Chatwoot solo las conversaciones movidas en las ultimas VENTANA_RECIENTES_HORAS y
    no llama a Claude: no extrae nada, solo copia el texto a transcript_ts.

    Antes cubria solo a los leads de la feria PBF 2026 (`origen`), todos y siempre; los que
    siguen escribiendo entran igual por la ventana.
    """
    conn = await asyncpg.connect(
        host=os.getenv("DB_HOST", "postgres"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "n8n"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
    )
    r = {"leads": 0, "actualizados": 0, "errores": 0}
    try:
        if not CHATWOOT_TOKEN:
            return r
        env_bot = os.getenv("CHATWOOT_BOT_AGENT_ID")
        bot_id = int(env_bot) if env_bot else _bot_id_detectado
        # Un lead puede tener varias conversaciones: se juntan, igual que en la pasada completa.
        por_telefono = conversaciones_por_lead(
            cw_list_conversations(), desde=time.time() - VENTANA_RECIENTES_HORAS * 3600)
        r["leads"] = len(por_telefono)
        for phone, conv_ids in por_telefono.items():
            try:
                msgs = [m for cid in conv_ids for m in cw_messages(cid)]
                if bot_id is None:
                    salientes = [(m.get("sender") or {}).get("id") for m in msgs
                                 if m.get("message_type") == 1 and not m.get("private")]
                    bot_id = max(set(salientes), key=salientes.count) if salientes else None
                if await guardar_transcript_ts(conn, phone, transcript_con_hora(msgs, bot_id)):
                    r["actualizados"] += 1
            except Exception as e:  # noqa: BLE001 — una conversacion no tumba las demas
                print(f"[transcripts-recientes] {phone}: {e}", flush=True)
                r["errores"] += 1
        return r
    finally:
        await conn.close()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill de leads_dataset (fuente: Chatwoot o n8n)")
    p.add_argument("--source", choices=["chatwoot", "n8n"], default="chatwoot",
                   help="Fuente de los transcripts (default: chatwoot, la completa).")
    p.add_argument("--dry-run", action="store_true", help="No escribe en DB; imprime lo que extraeria.")
    p.add_argument("--limit", type=int, default=0, help="Procesa como maximo N leads (0 = todos).")
    p.add_argument("--only-lead", type=str, default=None, help="Procesa solo este telefono (lead_id).")
    p.add_argument("--skip-existing", action="store_true",
                   help="Omite leads que ya tienen transcript (solo procesa los nuevos; ahorra llamadas a Claude).")
    p.add_argument("--reextraer", action="store_true",
                   help="Re-extrae aunque la conversacion no haya cambiado (util si cambio el prompt o el modelo).")
    # Quien lanzo la pasada. Queda en pasadas_backfill para poder distinguir, al mirar el
    # historial, la automatica de las 07:00 de un boton pulsado a mano.
    p.set_defaults(origen="cli")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(run(parse_args()))

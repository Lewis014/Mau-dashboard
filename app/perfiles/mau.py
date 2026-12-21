"""Perfil MAU: el negocio por defecto del dashboard (Contatech vende MAU).

Todo lo que el dashboard sabe de MAU como negocio vive aqui: etiquetas del embudo, marca,
catalogo del brief, extraccion de la conversacion y motivos de los avisos urgentes. El resto
del codigo lo lee de app/perfil.py y no nombra a MAU. Otra instancia (PERFIL=crece) trae su
propio modulo con los mismos nombres.

Se movio tal cual desde main.py, catalog.py, backfill.py, alertas.py y static/app.js (commit
6d1dbb5). tests/test_perfil_mau.py comprueba contra la foto de ese commit que nada cambio:
si una prueba falla aqui, MAU dejaria de comportarse como hoy.
"""

ID = "mau"

# Textos de la marca. Salen en la barra lateral, el login, el titulo de la pestaña, el
# brief y los correos de aviso.
MARCA = {
    "nombre": "MAU",
    "sub": "Lead Scoring · Contatech",
    "titulo": "MAU — Leads Dashboard",
    "resumen": "Resumen del pipeline de leads de MAU.",
    "remitente": "MAU · Contatech",
    "brief_pie": "Generado automáticamente por MAU Lead Scoring — uso interno del equipo comercial.",
}

# Funciones propias de MAU. Otra instancia las apaga en su perfil:
#   puntaje  -- score de conversion (modelo entrenado con conversaciones de MAU) y el reparto
#               ordenado por ese score
#   plan_mau -- cruce con las cuentas de bot.contatech.lat (pruebas gratis, pagos)
#   afinidad -- reparto por afinidad (metodo 2) y la pantalla Vendedores
#   feria    -- campos y filtros de la feria PBF 2026
FUNCIONES = {"puntaje": True, "plan_mau": True, "afinidad": True, "feria": True}

# Etiquetas de lead, agrupadas por categoria. Un lead puede llevar varias a la vez y de
# grupos distintos ("demo agendada" + "diego" + "meta"): por eso no son un enum sino un
# text[]. Es la unica fuente de verdad, del backend y del frontend: v = slug guardado en BD,
# l = etiqueta visible, c = sufijo de las clases badge-/sel-/dot-. El orden importa porque
# es el que se usa al normalizar la lista que manda la UI.
ETIQUETAS = [
    {"key": "estado", "label": "Estado", "tags": [
        {"v": "lead_interesado",     "l": "Lead interesado",     "c": "blue"},
        {"v": "llamada",             "l": "Llamada",             "c": "cyan"},
        {"v": "llamada_no_responde", "l": "Llamada no responde", "c": "gray"},
        {"v": "insistir",            "l": "Insistir",            "c": "amber"},
        {"v": "demo_agendada",       "l": "Demo agendada",       "c": "purple"},
        {"v": "demo_realizada",      "l": "Demo realizada",      "c": "indigo"},
        {"v": "cotizacion",          "l": "Cotización",          "c": "orange"},
        {"v": "free_trial",          "l": "Free trial",          "c": "teal"},
        {"v": "cliente",             "l": "Cliente/Convertido",  "c": "green"},
        {"v": "perdido",             "l": "Perdido",             "c": "red"},
    ]},
    {"key": "responsable", "label": "Responsable", "tags": [
        {"v": "alyssa", "l": "Alyssa", "c": "slate"},
        {"v": "diego",  "l": "Diego",  "c": "slate"},
        {"v": "jhon",   "l": "Jhon",   "c": "slate"},
    ]},
    {"key": "canal", "label": "Canal", "tags": [
        {"v": "meta",     "l": "Meta",     "c": "brown"},
        {"v": "organico", "l": "Orgánico", "c": "brown"},
        {"v": "tiktok",   "l": "TikTok",   "c": "brown"},
    ]},
]
# Quien entra en el reparto por defecto (REPARTO_VENDEDORES manda). Jhon es administrador:
# lleva leads sueltos, pero no le toca parte del lote.
REPARTO_VENDEDORES = "alyssa,diego"

# Embudo, del final hacia atras: la primera etiqueta que aparezca aqui es el "estado
# principal" que se guarda en outcome. 'perdido' va segundo a proposito — un lead con
# free_trial + perdido se fugo, y el modelo de la tesis tiene que contarlo como negativo.
OUTCOME_PRIORITY = (
    "cliente", "perdido", "free_trial", "cotizacion", "demo_realizada",
    "demo_agendada", "llamada", "insistir", "lead_interesado", "llamada_no_responde",
)

# Equivalencias de las etiquetas viejas (columna outcome de un solo valor) a las nuevas.
# Las que no aparecen aqui conservan su slug: demo_agendada, cliente y perdido.
OUTCOME_LEGACY = {"trial_iniciado": "free_trial", "en_seguimiento": "insistir"}


# ── Brief ────────────────────────────────────────────────────────────────────

# Catalogo estructurado de servicios MAU para la generacion del brief (plantilla).

# Modulos indexados por la clave que emite la extraccion (modulos_interes).
MODULOS = {
    "comunica": {
        "nombre": "MAU Comunica",
        "desc": "Centraliza las notificaciones SUNAT de multiples RUCs en un solo dashboard, con alertas automaticas.",
    },
    "valida": {
        "nombre": "MAU Valida",
        "desc": "Valida masivamente comprobantes electronicos contra SUNAT, reduciendo el riesgo de perder credito fiscal.",
    },
    "procesa": {
        "nombre": "MAU Procesa",
        "desc": "Automatiza el registro contable de comprobantes, con integracion a CONCAR, EXIGE, Contasis, Starsoft y Odoo.",
    },
}

LINK_TRIAL = "https://bot.contatech.lat/"
LINK_DEMO = "https://calendly.com/contatech/45min"


def _es_lead_grande(lead: dict) -> bool:
    """Regla de negocio: lead mediano/grande (>10 RUCs, >=1000 comprobantes o pidió demo)."""
    rucs = lead.get("num_rucs") or 0
    vol = lead.get("volumen_comprobantes") or 0
    return bool(lead.get("pidio_demo")) or rucs > 10 or vol >= 1000


def ficha_brief(lead: dict) -> dict:
    """La parte del brief que depende del negocio: perfil, contexto, modulos y la accion
    sugerida. El resto (seguimiento, ultima nota, datos de contacto) lo arma main.build_brief.
    """
    perfil: list[dict] = []
    if lead.get("segmento"):
        perfil.append({"label": "Segmento", "value": str(lead["segmento"])})
    if lead.get("industry"):
        perfil.append({"label": "Industria", "value": str(lead["industry"])})
    if lead.get("num_rucs"):
        perfil.append({"label": "N° de RUCs", "value": str(lead["num_rucs"])})
    if lead.get("volumen_comprobantes"):
        perfil.append({"label": "Volumen", "value": f"{lead['volumen_comprobantes']} comprobantes/mes"})

    contexto: list[dict] = []
    if lead.get("solucion_actual"):
        contexto.append({"label": "Solución actual", "value": str(lead["solucion_actual"])})
    if lead.get("dolor_principal"):
        contexto.append({"label": "Dolor principal", "value": str(lead["dolor_principal"])})
    if lead.get("objecion") and lead["objecion"] != "ninguna":
        contexto.append({"label": "Objeción a manejar", "value": str(lead["objecion"])})
    if lead.get("urgencia"):
        contexto.append({"label": "Urgencia", "value": str(lead["urgencia"])})
    if lead.get("pidio_demo"):
        contexto.append({"label": "Pidió demo", "value": "Sí"})

    modulos = [{"nombre": MODULOS[m]["nombre"], "desc": MODULOS[m]["desc"]}
               for m in (lead.get("modulos_interes") or []) if m in MODULOS]

    if _es_lead_grande(lead):
        siguiente = {"accion": "Agendar demo de 45 minutos", "link": LINK_DEMO}
    else:
        siguiente = {"accion": "Invitar a la prueba gratuita", "link": LINK_TRIAL}

    return {"perfil": perfil, "contexto": contexto, "modulos": modulos, "siguiente_paso": siguiente}


# Campos del lead en la ficha del detalle, en orden: [columna, etiqueta]. Los vacios no salen.
CAMPOS_DETALLE = [
    ["contact_name", "Nombre"], ["company_name", "Empresa"], ["email", "Email"],
    ["tax_id", "RUC"], ["wa_display_name", "Nombre WhatsApp"], ["segmento", "Segmento"],
    ["industry", "Industria"], ["num_rucs", "N° RUCs"], ["volumen_comprobantes", "Comprobantes/mes"],
    ["solucion_actual", "Solución actual"], ["dolor_principal", "Dolor principal"],
    ["objecion", "Objeción"], ["urgencia", "Urgencia"], ["tipo_lead", "Tipo de lead"],
    ["ticket_estimado", "Ticket estimado"], ["message_count", "N° mensajes"],
    # Feria PBF 2026: solo aparecen en los leads que llegaron por el stand.
    ["origen", "Origen (feria)"], ["color", "Semáforo"], ["puntaje", "Puntaje"], ["perfil", "Perfil"],
    ["num_ruc_rango", "RUCs (rango)"], ["consentimiento", "Consentimiento"], ["estado_pbf", "Estado (feria)"],
    ["oferta", "Eligió"], ["cita_dia", "Cita: día"], ["cita_franja", "Cita: franja"],
    ["motivo", "Motivo"], ["fecha_recontacto", "Recontactar"], ["premio_ruleta", "Premio ruleta"],
    ["prioridad", "Prioridad"], ["prioridad_motivo", "Motivo de la prioridad"],
]
# Columnas del CSV: (cabecera, columna SQL, formateador). El orden es el de la tabla en
# pantalla, y detras van los campos que la tabla no muestra pero que hacen falta para
# cruzar con HubSpot o Meta Ads (RUC, industria, canal, fechas del plan).
EXPORT_COLUMNAS = [
    ("telefono",             "lead_id",              "telefono"),
    ("nombre",               "contact_name",         "texto"),
    ("empresa",              "company_name",         "texto"),
    ("correo",               "email",                "texto"),
    ("ruc",                  "tax_id",               "texto"),
    ("industria",            "industry",             "texto"),
    ("segmento",             "segmento",             "texto"),
    ("tipo_lead",            "tipo_lead",            "texto"),
    ("calificado",           "qualified",            "si_no"),
    ("prob_conversion_pct",  "conversion_prob",      "porcentaje"),
    ("estado",               "outcome",              "texto"),
    ("etiquetas",            "outcome_tags",         "lista"),
    ("plan_estado",          "plan_estado",          "texto"),
    ("plan_nombre",          "plan_nombre",          "texto"),
    ("plan_inicia",          "plan_inicia",          "fecha_local"),
    ("plan_expira",          "plan_expira",          "fecha_local"),
    ("siguiente_paso",       "siguiente_paso",       "texto"),
    ("siguiente_paso_fecha", "siguiente_paso_fecha", "fecha"),
    ("canal",                "canal",                "texto"),
    ("mensajes",             "message_count",        "texto"),
    ("fecha_captura",        "captured_at",          "fecha_hora_local"),
    # Feria PBF 2026 (v4 §13). Vacias en los leads que no vienen de la feria.
    ("pbf_origen",           "origen",               "texto"),
    ("pbf_semaforo",         "color",                "texto"),
    ("pbf_perfil",           "perfil",               "texto"),
    ("pbf_rucs",             "num_ruc_rango",        "texto"),
    ("pbf_consentimiento",   "consentimiento",       "texto"),
    ("pbf_estado",           "estado_pbf",           "texto"),
    ("pbf_cita",             "cita_dia",             "texto"),
    ("pbf_franja",           "cita_franja",          "texto"),
    ("prioridad",            "prioridad",            "texto"),
    ("prioridad_motivo",     "prioridad_motivo",     "texto"),
    ("no_escribir",          "opt_out",              "si_no"),
]

# Etiqueta de la columna de lista (modulos_interes) en el detalle. Vacia = no se enseña.
ETIQUETA_LISTA = "Módulos de interés"


# ── Extraccion (app/backfill.py) ─────────────────────────────────────────────

# Cuenta y bandeja de WhatsApp de MAU en Chatwoot: las primeras de la instalacion. Los ids de
# bandeja son de toda la instalacion, asi que ningun otro perfil puede heredar estos.
CHATWOOT_POR_DEFECTO = {"cuenta": "1", "bandeja": 1}

SESSION_PREFIX = "sales-bot-"
TEST_LEADS = {"51934226756"}          # primer lead capturado (Douglas / correo de Piero)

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

# Columnas de tipo lista: la extraccion puede devolverlas vacias o ausentes y se guardan [].
COLUMNAS_LISTA = ("modulos_interes",)

# Columnas que este perfil necesita y la tabla base no trae. MAU no necesita ninguna.
COLUMNAS_PROPIAS: tuple[str, ...] = ()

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


def upsert_args(lead_id: str, session_id: str, data: dict, transcript: str,
                es_prueba: bool, first_ts) -> tuple:
    """Los parametros de UPSERT_SQL, en su orden."""
    return (
        lead_id, session_id,
        data["contact_name"], data["email"], data["company_name"], data["tax_id"],
        data["industry"], data["segmento"], data["num_rucs"], data["volumen_comprobantes"],
        data["modulos_interes"], data["solucion_actual"], data["objecion"], data["urgencia"],
        data["pidio_demo"], data["dolor_principal"], data["tipo_lead"], data["ticket_estimado"],
        data["qualified"], data["message_count"], data["canal"], transcript,
        es_prueba, data["estilo_consulta"], data["dominio_tecnico"], first_ts,
    )


# ── Avisos urgentes (app/alertas.py) ─────────────────────────────────────────

# Dueño por defecto de cada aviso. ALERTAS_URGENTES_DUENO y ALERTAS_CAMPANA_DUENO mandan.
URGENTES_DUENO = "jhon"
CAMPANA_DUENO = "diego"

MOTIVOS_URGENTES = {
    "confirmar_hora": "Pidió cita: confirmarle la hora exacta y mandarle el enlace",
    "pase_a_diego": "Pidió hablar con alguien (o volvió a pedir el precio). El bot le dijo que le escribes hoy desde el +51 974 615 342",
    "hora_llamada": "Dijo a qué hora quiere que lo llames. El bot no la confirmó: escríbele para fijarla",
    "ya_agendo": "Dice que ya agendó o que no le llegó la confirmación. El bot le dijo que le escribes en un rato",
    "campana_empresa_p1": "Lead prioritario (equipo propio, más de 300 comprobantes o varias empresas). Ya tiene el enlace de la llamada",
    "campana_mediana": "Empresa mediana (más de 5 razones sociales o usa un ERP): no ofrecerle la prueba. Ya tiene el enlace de la llamada",
    "campana_startup_p1": "Startup que factura S/1 M o más al año. Ya tiene el enlace de la llamada",
    "campana_sin_contador": "Empresa sin contador, o pidió regularizar o que le lleven la contabilidad. Ya tiene el enlace de la llamada",
    "campana_contador_p1": "Contador o estudio con 10 RUCs o más. Ya tiene el enlace de la llamada",
}
MOTIVOS_CAMPANA = set(MOTIVOS_URGENTES) - {"confirmar_hora"}
ASUNTO_URGENTE = {
    "confirmar_hora": "pidió cita",
    "pase_a_diego": "quiere hablar con alguien",
    "hora_llamada": "dijo a qué hora llamarlo",
    "ya_agendo": "dice que ya agendó",
    "campana_contador_p1": "contador con 10 RUCs o más",
}

# Lo que dice el aviso fuera de la campaña (la feria) y el pie de cada uno.
PLAZO_FUERA_DE_CAMPANA = " (plazo: 2 horas hábiles)"
PIE_URGENTE_CAMPANA = "Aviso automático del bot comercial (campaña de dueños dic-2026). Llega en cuanto pasa."
PIE_URGENTE_OTRO = "Aviso automático del bot de la feria PBF 2026. Llega en cuanto el lead pide la cita."

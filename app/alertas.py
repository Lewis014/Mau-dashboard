"""
Alertas automaticas: pruebas gratis por vencer y pagos atascados en verificacion.

Que problema resuelve: hoy nadie se entera de que una prueba vence pasado mañana salvo que
alguien entre al dashboard y mire. La alerta llega sola a un canal fijo, sin que nadie
consulte nada.

SOBRE "PAGO FALLIDO": mau-web NO reporta pagos rechazados. Su endpoint /api/leads/plan-state
devuelve seis estados y ninguno es "rechazado" — los pagos los aprueba un administrador a
mano y un rechazo no deja rastro consultable. Lo que si se puede detectar, y es el agujero
real de dinero, es el pago ATASCADO: el cliente subio su comprobante y lleva dias sin que
nadie lo revise. Eso es lo que avisa `pago_estancado`. Para el rechazo de verdad haria falta
que mau-web expusiera el estado 'Rechazado' en ese endpoint.

QUIEN ACTUA: el responsable sale de las etiquetas del lead (alyssa/diego/jhon). Un lead sin
responsable usa ALERTAS_DUENO_DEFECTO, y si esa variable esta vacia NO SE AVISA de ese lead:
una alerta que no tiene a quien ir dirigida no la atiende nadie, y solo sirve para acostumbrar
al grupo a ignorar avisos.

CON CUANTA ANTELACION: ALERTAS_TRIAL_DIAS (3 por defecto) para las pruebas y ALERTAS_PAGO_DIAS
(2 por defecto) para los pagos. Los dos numeros van escritos dentro del propio mensaje.

El canal es un webhook de n8n, que ya vive en el mismo stack y ya habla con WhatsApp: aqui
solo se manda el JSON con el texto ya formateado.

ALERTAS DEL EQUIPO (las enciende el perfil; MAU no las trae): «seguimiento vencido», cuando la
fecha del siguiente paso de un lead abierto ya paso, y «lead sin atender», cuando un lead lleva
ALERTAS_SIN_ATENDER_HORAS sin que el equipo deje rastro en el dashboard. La primera va en el
correo de la pasada diaria; la segunda se mide en horas y sale cada 5 minutos dentro del horario
del equipo (ALERTAS_HORARIO, ALERTAS_DIAS).
"""

import asyncio
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Optional

import asyncpg

from app import correo
from app.perfil import PERFIL, activa
from app.main import (FUENTE_MUDA_HORAS, LOCAL_TZ, OUTCOME_CERRADO, SYNC_PLANES_HORA,
                      TAG_GROUPS, _tz_local, estado_fuente, hoy_local, parse_pares)

ALERTAS_WEBHOOK_URL = os.getenv("ALERTAS_WEBHOOK_URL", "")
ALERTAS_WEBHOOK_TOKEN = os.getenv("ALERTAS_WEBHOOK_TOKEN", "")
ALERTAS_TRIAL_DIAS = int(os.getenv("ALERTAS_TRIAL_DIAS") or "3")
ALERTAS_PAGO_DIAS = int(os.getenv("ALERTAS_PAGO_DIAS") or "2")
ALERTAS_DUENO_DEFECTO = os.getenv("ALERTAS_DUENO_DEFECTO", "").strip().lower()
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "").rstrip("/")

# Correo de cada responsable: 'alyssa:uno@x.com;otro@y.com,diego:d@x.com'. La coma separa
# personas (mismo formato que DASHBOARD_USERS, por eso reusa parse_pares) y el ';' las
# direcciones de una misma persona, que pueden ser varias.
ALERTAS_CORREOS = parse_pares(os.getenv("ALERTAS_CORREOS", ""))

TIMEOUT = 30

# Marca de los correos y mensajes: la del perfil de la instancia.
NOMBRE = PERFIL.MARCA["nombre"]
SUB = PERFIL.MARCA["sub"]

RESPONSABLES = set(TAG_GROUPS["responsable"])

# ── Alertas del equipo: seguimiento vencido y lead sin atender ──
# Encenderlas o no lo decide el perfil, no una variable: es una decision del negocio. MAU no
# las declara y quedan apagadas. El umbral de horas si se mueve por variable (0 la apaga).
SEGUIMIENTO_VENCIDO = bool(getattr(PERFIL, "ALERTA_SEGUIMIENTO_VENCIDO", False))
_SIN_ATENDER_PERFIL = int(getattr(PERFIL, "ALERTA_SIN_ATENDER_HORAS", 0) or 0)
SIN_ATENDER_HORAS = (int(os.getenv("ALERTAS_SIN_ATENDER_HORAS") or _SIN_ATENDER_PERFIL)
                     if _SIN_ATENDER_PERFIL else 0)
# Las dos miran solo los ultimos dias. Encenderlas en una base con historia mandaria de golpe
# todo lo atrasado, y un correo con cuarenta leads viejos no lo lee nadie.
VENTANA_DIAS = 7

DIAS_SEMANA = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _dia_semana(nombre: str) -> int:
    """'lun', 'Miércoles', 'sab'... -> 0..6 (0 = lunes)."""
    corto = nombre.strip().lower().translate(str.maketrans("áéí", "aei"))[:3]
    return [d.translate(str.maketrans("áéí", "aei"))[:3] for d in DIAS_SEMANA].index(corto)


def _leer_horario(horas: str, dias: str) -> tuple[int, int, frozenset[int]]:
    """'8-20' y 'lun-sab' (o 'lun,mie,vie') -> (8, 20, {0..5}). ValueError si no se entiende."""
    desde, hasta = (int(x) for x in horas.split("-"))
    if not 0 <= desde < hasta <= 24:
        raise ValueError(horas)
    elegidos: set[int] = set()
    for trozo in dias.split(","):
        if "-" in trozo:
            a, b = (_dia_semana(x) for x in trozo.split("-"))
            if a > b:
                raise ValueError(dias)
            elegidos.update(range(a, b + 1))
        else:
            elegidos.add(_dia_semana(trozo))
    return desde, hasta, frozenset(elegidos)


# Horario del equipo para «sin atender». Un lead que se queda sin atender a las 23:00 se avisa
# a la mañana siguiente, al abrir el horario, y no a las 2 de la madrugada.
try:
    HORA_DESDE, HORA_HASTA, DIAS_EQUIPO = _leer_horario(os.getenv("ALERTAS_HORARIO") or "8-20",
                                                        os.getenv("ALERTAS_DIAS") or "lun-sab")
    HORARIO_ERROR = ""
except ValueError:
    HORA_DESDE, HORA_HASTA, DIAS_EQUIPO = _leer_horario("8-20", "lun-sab")
    HORARIO_ERROR = "ALERTAS_HORARIO o ALERTAS_DIAS no se entienden; se usa 8-20, lun-sab"


def _texto_horario() -> str:
    """'de 8:00 a 20:00, de lunes a sábado', para el log, el dashboard y el pie del correo."""
    d = sorted(DIAS_EQUIPO)
    if len(d) == 7:
        dias = "todos los días"
    elif d == list(range(d[0], d[-1] + 1)) and len(d) > 2:
        dias = f"de {DIAS_SEMANA[d[0]]} a {DIAS_SEMANA[d[-1]]}"
    else:
        nombres = [DIAS_SEMANA[i] + ("s" if i >= 5 else "") for i in d]   # sábados, domingos
        dias = "los " + (nombres[0] if len(nombres) == 1
                         else ", ".join(nombres[:-1]) + " y " + nombres[-1])
    return f"de {HORA_DESDE}:00 a {HORA_HASTA}:00, {dias}"


def en_horario(ahora: Optional[datetime] = None) -> bool:
    ahora = ahora or datetime.now(_tz_local())
    return ahora.weekday() in DIAS_EQUIPO and HORA_DESDE <= ahora.hour < HORA_HASTA


TIPOS = {}
if activa("plan_mau"):
    # Las dos leen el plan de la cuenta en MAU: sin ese cruce no hay nada que evaluar.
    TIPOS["trial_por_vencer"] = "Prueba gratis por vencer"
    TIPOS["pago_estancado"] = "Pago sin aprobar"
if SEGUIMIENTO_VENCIDO:
    TIPOS["seguimiento_vencido"] = "Seguimiento vencido"
if SIN_ATENDER_HORAS:
    TIPOS["lead_sin_atender"] = "Lead sin atender"

# Las del correo de la pasada diaria. «Sin atender» no: se mide en horas, y a la hora de la
# pasada (07:00) llegaria con casi un dia de retraso. Sale aparte (revisar_sin_atender).
DIARIAS = tuple(t for t in TIPOS if t != "lead_sin_atender")

# Avisos de sistema: no son de ningun lead ni de ningun vendedor. Van a quien pueda ARREGLARLOS,
# que no es el equipo comercial — Ali no puede renovar un token de Meta ni levantar n8n, y
# mandarle un aviso sobre el que no puede actuar solo la entrena para ignorar los que si.
ALERTAS_TECNICO_CORREOS = [c.strip() for c in os.getenv("ALERTAS_TECNICO_CORREOS", "").split(";") if c.strip()]

TIPOS_SISTEMA = {
    "fuente_muda": "Sin actividad en el inbox",
    "pasada_fallida": "La actualización diaria falló",
}


def correos_de(dueno: str) -> list[str]:
    """Direcciones de esa persona. Varias separadas por ';' (una del trabajo, otra personal)."""
    return [c.strip() for c in ALERTAS_CORREOS.get(dueno, "").split(";") if c.strip()]


def estado_config() -> str:
    """Resumen de la configuracion, para el log de arranque.

    Dice explicitamente QUIEN se queda sin recibir nada: una alerta que no sale no da error
    en ningun sitio, y sin esta linea el fallo solo se nota cuando ya se perdio un cliente.
    """
    # El aviso tecnico se informa siempre, tenga o no canal el resto: es el que avisa de que
    # NO ESTAN ENTRANDO LEADS, y quedarse sin el es peor que quedarse sin los comerciales.
    tecnico = (f"fuente muda ({FUENTE_MUDA_HORAS}h) -> {', '.join(ALERTAS_TECNICO_CORREOS)}"
               if ALERTAS_TECNICO_CORREOS and correo.configurado()
               else "fuente muda: SIN DESTINATARIO (falta ALERTAS_TECNICO_CORREOS"
                    + ("" if correo.configurado() else " y la configuración de correo") + ")")

    canales = []
    if correo.configurado():
        con = sorted(d for d in TAG_GROUPS["responsable"] if correos_de(d))
        sin = sorted(d for d in TAG_GROUPS["responsable"] if not correos_de(d))
        canales.append(f"correo a {', '.join(con) or 'nadie'}"
                       + (f" (SIN correo: {', '.join(sin)})" if sin else ""))
    if ALERTAS_WEBHOOK_URL:
        canales.append("webhook")
    if not canales:
        return ("desactivadas: no hay canal (falta ALERTAS_CORREOS + MAIL_* , "
                f"o ALERTAS_WEBHOOK_URL). Las reglas se evalúan pero nadie recibe nada. | {tecnico}")
    dueno = ALERTAS_DUENO_DEFECTO or "(ninguno: los leads sin responsable no generan alerta)"
    reglas = []
    if activa("plan_mau"):
        reglas += [f"trial: {ALERTAS_TRIAL_DIAS} días antes", f"pago: {ALERTAS_PAGO_DIAS} días sin aprobar"]
    if SEGUIMIENTO_VENCIDO:
        reglas.append(f"seguimiento vencido: a las {SYNC_PLANES_HORA:02d}:00"
                      if SYNC_PLANES_HORA >= 0 else "seguimiento vencido: APAGADO (SYNC_PLANES_HORA=-1)")
    if SIN_ATENDER_HORAS:
        reglas.append(f"sin atender: {SIN_ATENDER_HORAS} h, {_texto_horario()}"
                      + (f" ({HORARIO_ERROR})" if HORARIO_ERROR else ""))
    return " | ".join([" + ".join(canales), *reglas, f"dueño por defecto: {dueno}", tecnico])


def _responsable(tags: Optional[list[str]]) -> Optional[str]:
    """El responsable del lead segun sus etiquetas, o el de defecto, o None.

    None significa exactamente «nadie tiene asignado actuar»: ese lead no genera alerta.
    """
    for t in (tags or []):
        if t in RESPONSABLES:
            return t
    return ALERTAS_DUENO_DEFECTO or None


def _nombre(r: asyncpg.Record) -> str:
    return r["contact_name"] or r["wa_display_name"] or f"+{r['lead_id']}"


SQL_TRIAL = """
SELECT lead_id, contact_name, wa_display_name, company_name, outcome_tags,
       plan_nombre, siguiente_paso,
       'trial_por_vencer'                              AS tipo,
       (plan_expira AT TIME ZONE $1::text)::date       AS fecha,
       (plan_expira AT TIME ZONE $1::text)::date - $2::date AS dias
  FROM leads_dataset
 WHERE is_test = false
   AND plan_estado = 'trial_activo'
   AND plan_expira IS NOT NULL
   AND (plan_expira AT TIME ZONE $1::text)::date BETWEEN $2::date AND $2::date + $3::int
"""

SQL_PAGO = """
SELECT lead_id, contact_name, wa_display_name, company_name, outcome_tags,
       plan_nombre, siguiente_paso,
       'pago_estancado'                                     AS tipo,
       (plan_estado_desde AT TIME ZONE $1::text)::date       AS fecha,
       $2::date - (plan_estado_desde AT TIME ZONE $1::text)::date AS dias
  FROM leads_dataset
 WHERE is_test = false
   AND plan_estado = 'pago_en_verificacion'
   AND plan_estado_desde IS NOT NULL
   AND (plan_estado_desde AT TIME ZONE $1::text)::date <= $2::date - $3::int
"""


def _atendido(p: int) -> str:
    """Condicion SQL «el equipo ya dejo rastro en este lead»; $p son las etiquetas de etapa.

    Solo rastros de una persona: una etapa (contactado, perdido...), una nota, o un siguiente
    paso escrito por alguien que no es el bot. No vale updated_at, que el bot mueve en cada
    turno, ni el siguiente paso del bot. Tener responsable tampoco: es estar asignado, no
    atendido. Lo que el vendedor conteste directo en Chatwoot no se ve desde aqui: para que el
    aviso no salte, el lead tiene que tener al menos su etapa en el dashboard.
    """
    return (f"(l.outcome_tags && ${p}::text[]"
            " OR COALESCE(l.siguiente_paso_autor, 'bot') <> 'bot'"
            " OR EXISTS (SELECT 1 FROM lead_notas n WHERE n.lead_id = l.lead_id))")


# Desde cuando le toca a alguien: la llegada del lead o, si despues se asigno, la asignacion
# (por el reparto o a mano, que mueve outcome_date). Asignar un lead de hace tres dias no
# hace que el vendedor lleve tres dias sin atenderlo.
_DESDE = ("GREATEST(l.captured_at, l.outcome_date, (SELECT MAX(a.asignado_at) "
          "FROM reparto_asignaciones a WHERE a.lead_id = l.lead_id))")

# El siguiente paso de un lead abierto paso su fecha. La clave del antiduplicado es esa fecha:
# no se repite cada mañana, pero si el vendedor la mueve y se le vuelve a pasar, avisa otra vez.
SQL_SEGUIMIENTO = """
SELECT l.lead_id, l.contact_name, l.wa_display_name, l.company_name, l.outcome_tags,
       NULL::text AS plan_nombre, l.siguiente_paso, l.siguiente_paso_autor,
       'seguimiento_vencido'                 AS tipo,
       l.siguiente_paso_fecha                AS fecha,
       $1::date - l.siguiente_paso_fecha     AS dias
  FROM leads_dataset l
 WHERE l.is_test = false
   AND l.siguiente_paso_fecha < $1::date
   AND l.siguiente_paso_fecha >= $1::date - $2::int
   AND NOT (l.outcome_tags && $3::text[])
"""
# Con «sin atender» encendida, el lead que nadie toco queda para esa alerta: el bot fecha su
# «Confirmar la reunión» el mismo dia, y avisar dos veces del mismo lead es ruido. Pero solo
# si «sin atender» lo va a mirar, es decir, si esta dentro de su ventana; el que llego o se
# asigno hace mas y vuelve a escribir no lo veria ninguna de las dos.
SQL_SEGUIMIENTO_SIN_DOBLE = (SQL_SEGUIMIENTO + f"   AND ({_atendido(4)}\n"
                             f"        OR {_DESDE} <= NOW() - make_interval(days => $2::int))\n")

SQL_SIN_ATENDER = f"""
SELECT l.lead_id, l.contact_name, l.wa_display_name, l.company_name, l.outcome_tags,
       NULL::text AS plan_nombre, l.siguiente_paso, l.siguiente_paso_autor,
       'lead_sin_atender' AS tipo,
       d.desde,
       FLOOR(EXTRACT(EPOCH FROM NOW() - d.desde) / 3600)::int AS horas
  FROM leads_dataset l
 CROSS JOIN LATERAL (SELECT {_DESDE} AS desde) d
 WHERE l.is_test = false
   AND d.desde <= NOW() - make_interval(hours => $1::int)
   AND d.desde >  NOW() - make_interval(days => $2::int)
   AND NOT {_atendido(3)}
"""

# Las que se listan de la mas atrasada a la menos. Las de MAU siguen como estaban.
MAS_VIEJA_PRIMERO = {"seguimiento_vencido", "lead_sin_atender"}


async def _filas(conn: asyncpg.Connection, tipo: str, hoy) -> list:
    if tipo == "trial_por_vencer":
        return list(await conn.fetch(SQL_TRIAL, LOCAL_TZ, hoy, ALERTAS_TRIAL_DIAS))
    if tipo == "pago_estancado":
        return list(await conn.fetch(SQL_PAGO, LOCAL_TZ, hoy, ALERTAS_PAGO_DIAS))
    if tipo == "seguimiento_vencido":
        if SIN_ATENDER_HORAS:
            return list(await conn.fetch(SQL_SEGUIMIENTO_SIN_DOBLE, hoy, VENTANA_DIAS,
                                         list(OUTCOME_CERRADO), TAG_GROUPS["estado"]))
        return list(await conn.fetch(SQL_SEGUIMIENTO, hoy, VENTANA_DIAS, list(OUTCOME_CERRADO)))
    return list(await conn.fetch(SQL_SIN_ATENDER, SIN_ATENDER_HORAS, VENTANA_DIAS,
                                 TAG_GROUPS["estado"]))


def _alerta(r: asyncpg.Record, dueno: str) -> dict:
    a = {
        "tipo": r["tipo"],
        "lead_id": r["lead_id"],
        "telefono": f"+{r['lead_id']}",
        "nombre": _nombre(r),
        "empresa": r["company_name"],
        "responsable": dueno,
        "plan": r["plan_nombre"],
        "dias": int(r["horas"] // 24) if r["tipo"] == "lead_sin_atender" else int(r["dias"]),
        # Vencimiento del trial, dia en que entro el pago en verificacion, fecha del siguiente
        # paso, o dia desde el que el lead espera.
        "fecha": (r["desde"].astimezone(_tz_local()).date() if r["tipo"] == "lead_sin_atender"
                  else r["fecha"]).isoformat(),
        "siguiente_paso": r["siguiente_paso"],
        "url": f"{DASHBOARD_URL}/#detail/{r['lead_id']}" if DASHBOARD_URL else None,
    }
    if r["tipo"] in MAS_VIEJA_PRIMERO:   # las dos del equipo
        asignado = next((t for t in (r["outcome_tags"] or []) if t in RESPONSABLES), None)
        # Sin responsable, el aviso va al dueño por defecto, y el correo tiene que decirlo.
        a.update({"autor": r["siguiente_paso_autor"], "sin_responsable": asignado is None})
    if r["tipo"] == "lead_sin_atender":
        a.update({
            "horas": int(r["horas"]),
            "desde": r["desde"].isoformat(),
            # Un aviso por lead y por persona: el que nadie tomo va una vez al dueño por
            # defecto, y si despues se asigna y tampoco se atiende, una vez a quien lo tiene.
            "clave": asignado or "sin-responsable",
        })
    return a


def _umbrales(tipos) -> dict:
    u = {}
    if "trial_por_vencer" in tipos or "pago_estancado" in tipos:
        u.update({"trial_dias": ALERTAS_TRIAL_DIAS, "pago_dias": ALERTAS_PAGO_DIAS})
    if "lead_sin_atender" in tipos:
        u.update({"sin_atender_horas": SIN_ATENDER_HORAS, "horario": _texto_horario()})
    return u


async def evaluar(conn: asyncpg.Connection, tipos: Optional[tuple] = None) -> dict:
    """Evalua las reglas y devuelve las alertas que corresponderian HOY.

    No escribe ni envia nada: es lo que alimenta el boton «Ver alertas de hoy» y tambien el
    primer paso del envio real. `tipos` acota las reglas (la pasada diaria no evalua «sin
    atender»); sin el, todas las de este perfil.
    """
    tipos = [t for t in (TIPOS if tipos is None else tipos) if t in TIPOS]
    hoy = hoy_local()
    filas = []
    for tipo in tipos:
        filas += await _filas(conn, tipo, hoy)

    alertas, sin_dueno = [], 0
    for r in filas:
        dueno = _responsable(list(r["outcome_tags"] or []))
        if not dueno:
            sin_dueno += 1
            continue
        alertas.append(_alerta(r, dueno))

    alertas.sort(key=lambda a: (a["responsable"], a["tipo"],
                                -a.get("horas", a["dias"]) if a["tipo"] in MAS_VIEJA_PRIMERO
                                else a["dias"]))
    por_tipo = {t: sum(1 for a in alertas if a["tipo"] == t) for t in tipos}
    return {
        "generado": datetime.now(timezone.utc).isoformat(),
        "reglas": tipos,
        "umbrales": _umbrales(tipos),
        # La hora y la zona salen de aqui para que la regla escrita en el dashboard sea la
        # que de verdad rige, y no unos numeros copiados a mano en el HTML.
        "hora": SYNC_PLANES_HORA,
        "zona": LOCAL_TZ,
        "por_tipo": por_tipo,
        "sin_dueno": sin_dueno,
        "alertas": alertas,
        # Canales que de verdad pueden entregar algo. El dashboard lo usa para no prometer
        # en pantalla un aviso que en realidad no sale de aqui.
        "canales": ([f"correo ({correo.MAIL_FROM})"] if correo.configurado() else [])
                   + (["webhook"] if ALERTAS_WEBHOOK_URL else []),
        "sin_correo": sorted(d for d in TAG_GROUPS["responsable"] if not correos_de(d)),
        "configurado": bool(ALERTAS_WEBHOOK_URL) or correo.configurado(),
    }


def _dia(iso: str) -> str:
    """'2026-12-18' -> '18/12/2026'."""
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m/%Y")


def _hace_dias(n: int) -> str:
    return "ayer" if n == 1 else f"hace {n} días"


def _detalle_equipo(a: dict) -> str:
    """Que pasa con el lead, para las dos alertas del equipo. Texto plano, sin escapar."""
    if a["tipo"] == "seguimiento_vencido":
        detalle = f"El siguiente paso era para el {_dia(a['fecha'])} y venció {_hace_dias(a['dias'])}"
    else:
        detalle = f"Sin atender desde el {_local(a['desde'])} ({_hace(a['horas'])})"
    if a.get("sin_responsable"):
        detalle += ". No tiene responsable: asígnalo o tómalo"
    return detalle


def _paso(a: dict) -> str:
    """El siguiente paso, avisando cuando lo dejo el bot y no una persona."""
    return a["siguiente_paso"] + (" (lo anotó el agente)" if a.get("autor") == "bot" else "")


def _linea(a: dict) -> str:
    quien = a["nombre"] + (f" ({a['empresa']})" if a["empresa"] else "")
    if a["tipo"] == "trial_por_vencer":
        cuando = "vence HOY" if a["dias"] == 0 else f"vence en {a['dias']} día{'s' if a['dias'] != 1 else ''}"
        detalle = f"{cuando} ({a['fecha']})"
    elif a["tipo"] == "pago_estancado":
        detalle = f"{a['dias']} días esperando aprobación (desde {a['fecha']})"
    else:
        detalle = _detalle_equipo(a)
    paso = f"\n     Siguiente paso: {_paso(a)}" if a.get("siguiente_paso") else ""
    url = f"\n     {a['url']}" if a.get("url") else ""
    return f"  • {quien} — {a['telefono']}\n     {detalle}{paso}{url}"


# Que regla dispara cada aviso, dicha en el pie. Las de MAU con el texto de siempre.
FRASE_PIE = {
    "trial_por_vencer": lambda u: f"pruebas que vencen en {u['trial_dias']} días o menos",
    "pago_estancado": lambda u: f"pagos que llevan {u['pago_dias']} días o más sin aprobarse",
    "seguimiento_vencido": lambda u: "leads abiertos cuyo siguiente paso ya pasó de fecha",
    "lead_sin_atender": lambda u: (f"leads que llevan {u['sin_atender_horas']} horas o más sin una "
                                   "etapa, una nota ni un siguiente paso del equipo en el dashboard"),
}


def _pie(datos: dict, alertas: Optional[list[dict]] = None) -> str:
    """Por que te llega esto y por que hoy. Va en TODOS los mensajes.

    El encargo pedia que quedara escrito con cuanta antelacion se avisa y quien actua. En la
    configuracion no vale: quien recibe el aviso no lee el .env.
    """
    u = datos["umbrales"]
    frases = [FRASE_PIE[t](u) for t in (datos.get("reglas") or TIPOS)]
    lista = frases[0] if len(frases) == 1 else ", ".join(frases[:-1]) + ", y " + frases[-1]
    por_que = "Te llega a ti porque figuras como responsable de estos leads en el dashboard."
    if any(a.get("sin_responsable") for a in alertas or []):
        por_que = ("Te llega a ti porque figuras como responsable de estos leads en el dashboard, "
                   "o porque recibes los que todavía no tienen responsable.")
    return f"Aviso automático de {NOMBRE}: {lista}.\n{por_que}"


def formatear(datos: dict, alertas: list[dict], dueno: str) -> str:
    """Mensaje de UNA persona, con sus leads y nada mas.

    Un solo mensaje con los leads de todos no tiene destinatario: en un grupo de cuatro,
    cada uno da por hecho que lo mira otro. Por eso se reparte por responsable.
    """
    partes = [f"*{NOMBRE} · {len(alertas)} por atender — {hoy_local().isoformat()}*"]
    for tipo, titulo in TIPOS.items():
        del_tipo = [a for a in alertas if a["tipo"] == tipo]
        if del_tipo:
            partes.append(f"\n_{titulo}_")
            partes += [_linea(a) for a in del_tipo]
    partes.append("\n" + _pie(datos, alertas))
    return "\n".join(partes)


ASUNTO = {
    "trial_por_vencer": ("prueba por vencer", "pruebas por vencer"),
    "pago_estancado": ("pago sin aprobar", "pagos sin aprobar"),
    "seguimiento_vencido": ("seguimiento vencido", "seguimientos vencidos"),
    "lead_sin_atender": ("lead sin atender", "leads sin atender"),
}


def _asunto(alertas: list[dict]) -> str:
    """Asunto que se entiende sin abrir el correo, desde la lista de la bandeja."""
    trozos = []
    for tipo, (uno, varios) in ASUNTO.items():
        n = sum(1 for a in alertas if a["tipo"] == tipo)
        if n:
            trozos.append(f"{n} {uno if n == 1 else varios}")
    lista = " y ".join(trozos) if len(trozos) < 3 else ", ".join(trozos[:-1]) + " y " + trozos[-1]
    return f"{NOMBRE} · " + lista


def _cuantos(n: int, html: bool = False) -> str:
    """«Este lead necesita» / «Estos 3 leads necesitan», sin el clasico 'Estos 1 leads'."""
    if n == 1:
        return "este lead necesita" if html else "Este lead necesita"
    num = f"<b>{n}</b>" if html else str(n)
    return f"{'estos' if html else 'Estos'} {num} leads necesitan"


def texto_correo(datos: dict, alertas: list[dict], dueno: str) -> str:
    """Version en texto plano. No es relleno: es lo que se ve en la previsualizacion del
    movil y en los clientes que bloquean el HTML, que es justo cuando se mira de reojo."""
    partes = [f"Hola {dueno.capitalize()}:", "",
              f"{_cuantos(len(alertas))} que hagas algo hoy.", ""]
    for tipo, titulo in TIPOS.items():
        del_tipo = [a for a in alertas if a["tipo"] == tipo]
        if del_tipo:
            partes.append(titulo.upper())
            partes += [_linea(a) for a in del_tipo]
            partes.append("")
    partes += ["--", _pie(datos, alertas)]
    return "\n".join(partes)


def _esc(v) -> str:
    """Escapa para HTML. El nombre de un lead sale de WhatsApp y puede traer < o &."""
    return (str(v or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def html_correo(datos: dict, alertas: list[dict], dueno: str) -> str:
    """Version HTML. Estilos en linea y nada de CSS externo ni imagenes: los clientes de
    correo descartan lo primero y bloquean lo segundo."""
    bloques = []
    for tipo, titulo in TIPOS.items():
        del_tipo = [a for a in alertas if a["tipo"] == tipo]
        if not del_tipo:
            continue
        bloques.append(
            f'<h3 style="font:600 12px/1.4 Arial,sans-serif;letter-spacing:.08em;'
            f'text-transform:uppercase;color:#1e3a8a;margin:22px 0 8px">{_esc(titulo)}</h3>'
        )
        for a in del_tipo:
            if a["tipo"] == "trial_por_vencer":
                detalle = ("vence <b>HOY</b>" if a["dias"] == 0
                           else f"vence en <b>{a['dias']} día{'s' if a['dias'] != 1 else ''}</b>")
                detalle += f" ({_esc(a['fecha'])})"
                color = "#dc2626" if a["dias"] <= 1 else "#d97706"
            elif a["tipo"] == "pago_estancado":
                detalle = (f"<b>{a['dias']} días</b> esperando aprobación "
                           f"(desde {_esc(a['fecha'])})")
                color = "#dc2626"
            else:
                detalle = _esc(_detalle_equipo(a))
                color = "#d97706" if a["tipo"] == "seguimiento_vencido" and a["dias"] <= 1 else "#dc2626"
            empresa = f" · {_esc(a['empresa'])}" if a["empresa"] else ""
            paso = (f'<div style="font:13px/1.5 Arial,sans-serif;color:#475569;margin-top:4px">'
                    f'Siguiente paso: {_esc(_paso(a))}</div>') if a.get("siguiente_paso") else ""
            enlace = (f'<div style="margin-top:6px"><a href="{_esc(a["url"])}" '
                      f'style="font:13px Arial,sans-serif;color:#2563eb">Abrir en el dashboard</a></div>'
                      ) if a.get("url") else ""
            bloques.append(
                f'<div style="border-left:3px solid {color};padding:2px 0 2px 12px;margin-bottom:14px">'
                f'<div style="font:600 15px/1.4 Arial,sans-serif;color:#1e293b">'
                f'{_esc(a["nombre"])}{empresa}</div>'
                f'<div style="font:13px/1.5 Arial,sans-serif;color:#64748b">{_esc(a["telefono"])}</div>'
                f'<div style="font:14px/1.5 Arial,sans-serif;color:#1e293b;margin-top:3px">{detalle}</div>'
                f'{paso}{enlace}</div>'
            )
    return (
        '<div style="max-width:600px;margin:0 auto;padding:24px;background:#ffffff">'
        f'<div style="font:800 20px Georgia,serif;color:#1e3a8a">{_esc(NOMBRE)}</div>'
        '<div style="font:10px/1.4 Arial,sans-serif;letter-spacing:.12em;text-transform:uppercase;'
        f'color:#64748b;margin-bottom:20px">{_esc(SUB)}</div>'
        f'<p style="font:15px/1.6 Arial,sans-serif;color:#1e293b">Hola <b>{_esc(dueno.capitalize())}</b>: '
        f'{_cuantos(len(alertas), html=True)} que hagas algo hoy.</p>'
        + "".join(bloques) +
        '<p style="font:12px/1.6 Arial,sans-serif;color:#94a3b8;border-top:1px solid #e2e8f0;'
        f'padding-top:12px;margin-top:24px">{_esc(_pie(datos, alertas)).replace(chr(10), "<br>")}</p>'
        '</div>'
    )


def _enviar(payload: dict) -> None:
    """POST al webhook de n8n. urllib y no httpx: el repo no añade dependencias."""
    req = urllib.request.Request(
        ALERTAS_WEBHOOK_URL,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={
            "Authorization": ALERTAS_WEBHOOK_TOKEN,
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            r.read()
    except urllib.error.HTTPError as e:
        detalle = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"el webhook respondio {e.code}: {detalle}") from e


def _clave(a: dict) -> str:
    """Identifica el HECHO del que se avisa, no el dia en que se avisa.

    Para un trial es su fecha de vencimiento y para un pago el dia en que entro en
    verificacion: asi el mismo aviso no se repite cada mañana, pero un trial renovado
    (vencimiento nuevo) o un pago que vuelve a atascarse si generan una alerta nueva. Para un
    seguimiento, la fecha del siguiente paso. «Sin atender» trae la suya: quien lo tiene.
    """
    return a.get("clave") or a["fecha"]


async def _reservar(conn: asyncpg.Connection, alertas: list[dict]) -> list[dict]:
    """Aparta las que todavia no se han avisado. Reservar ANTES de enviar es lo que evita
    que dos ejecuciones solapadas manden el mismo aviso dos veces."""
    nuevas = []
    for a in alertas:
        if await conn.fetchval(
            "INSERT INTO lead_alertas (lead_id, tipo, clave) VALUES ($1, $2, $3) "
            "ON CONFLICT DO NOTHING RETURNING lead_id",
            a["lead_id"], a["tipo"], _clave(a),
        ):
            nuevas.append(a)
    return nuevas


async def _soltar(conn: asyncpg.Connection, alertas: list[dict]) -> None:
    """Devuelve las reservas para reintentar mañana.

    Se hace cuando NINGUN canal pudo entregar. Perder del todo el aviso de una prueba que
    vence porque el correo estaba caido es peor que el riesgo contrario, que es un unico
    duplicado si el servidor recibio el mensaje y luego dio error.
    """
    await conn.executemany(
        "DELETE FROM lead_alertas WHERE lead_id=$1 AND tipo=$2 AND clave=$3",
        [(a["lead_id"], a["tipo"], _clave(a)) for a in alertas],
    )


async def revisar_y_avisar(conn: asyncpg.Connection) -> dict:
    """Evalua, descarta lo ya avisado y reparte lo que queda. Idempotente.

    Se manda UN mensaje por responsable, con sus leads y nada mas. Un unico mensaje con los
    de todos no tiene destinatario: cada uno da por hecho que lo mira otro.

    Cada persona se procesa por separado, asi que si falla el correo de una, las demas se
    envian igual y solo se reintenta la suya.

    Evalua las reglas de la pasada diaria; «sin atender» va aparte (revisar_sin_atender).
    """
    return await _repartir(conn, await evaluar(conn, DIARIAS))


async def revisar_sin_atender(conn: asyncpg.Connection,
                              ahora: Optional[datetime] = None) -> Optional[dict]:
    """Avisa los leads que llevan SIN_ATENDER_HORAS sin rastro del equipo. Corre cada 5 minutos.

    Fuera del horario del equipo no manda nada: lo que se quede sin atender de noche sale en
    la primera vuelta de la mañana, con las horas que de verdad lleva esperando. None si la
    alerta esta apagada en este perfil.
    """
    if not SIN_ATENDER_HORAS:
        return None
    if not en_horario(ahora):
        return {"en_horario": False, "enviadas": 0, "fallos": []}
    return {"en_horario": True, **await _repartir(conn, await evaluar(conn, ("lead_sin_atender",)))}


async def _repartir(conn: asyncpg.Connection, datos: dict) -> dict:
    """Manda a cada responsable sus alertas nuevas, por los canales que tenga."""
    r = {**datos, "enviadas": 0, "repetidas": 0, "sin_canal": 0,
         "por_tipo": {t: 0 for t in datos["reglas"]}, "fallos": []}

    for dueno in sorted({a["responsable"] for a in datos["alertas"]}):
        suyas = [a for a in datos["alertas"] if a["responsable"] == dueno]
        destinos = correos_de(dueno)

        canales = []
        if correo.configurado() and destinos:
            canales.append("correo")
        if ALERTAS_WEBHOOK_URL:
            canales.append("webhook")
        if not canales:
            # Sin correo ni webhook no hay por donde avisarle: no se reserva nada, para que
            # el aviso siga pendiente el dia que si haya canal.
            r["sin_canal"] += len(suyas)
            continue

        nuevas = await _reservar(conn, suyas)
        r["repetidas"] += len(suyas) - len(nuevas)
        if not nuevas:
            continue

        entregado = False
        for canal in canales:
            try:
                if canal == "correo":
                    await asyncio.to_thread(
                        correo.enviar, destinos, _asunto(nuevas),
                        texto_correo(datos, nuevas, dueno), html_correo(datos, nuevas, dueno),
                    )
                else:
                    await asyncio.to_thread(_enviar, {
                        "generado": datos["generado"],
                        "umbrales": datos["umbrales"],
                        "responsable": dueno,
                        "resumen": {t: sum(1 for a in nuevas if a["tipo"] == t) for t in datos["reglas"]},
                        "texto": formatear(datos, nuevas, dueno),
                        "alertas": nuevas,
                    })
                entregado = True
            except Exception as e:  # noqa: BLE001 — SMTP caido, n8n reiniciandose, red...
                r["fallos"].append(f"{dueno}/{canal}: {e}")

        if entregado:
            r["enviadas"] += len(nuevas)
            for a in nuevas:
                r["por_tipo"][a["tipo"]] += 1
        else:
            await _soltar(conn, nuevas)

    return r


# ── Aviso de sistema: la fuente dejo de traer leads ──────────────────────────

def _hace(horas: Optional[float]) -> str:
    """«hace 5 horas» / «hace 3 días», para no obligar a nadie a restar fechas de cabeza."""
    if horas is None:
        return "nunca"
    if horas < 48:
        h = int(round(horas))
        return f"hace {h} hora{'s' if h != 1 else ''}"
    return f"hace {int(horas // 24)} días"


def _local(iso: Optional[str]) -> str:
    """ISO en UTC -> '20/08/2026 a las 17:07' en hora de Lima.

    El contenedor corre en UTC: sin convertir, el correo diria que la ultima conversacion fue
    a las 22:07 y quien lo lea buscaria en el sitio equivocado del historial.
    """
    if not iso:
        return "—"
    return datetime.fromisoformat(iso).astimezone(_tz_local()).strftime("%d/%m/%Y a las %H:%M")


def _mensaje_fuente(tipo: str, f: dict) -> tuple[str, str, str]:
    """(asunto, texto, html) del aviso. Dice que pasa, desde cuando y que mirar."""
    revisada = f"{_local(f['ultima_pasada'])} ({f['origen'] or 'automática'})"
    if tipo == "pasada_fallida":
        titulo = "La actualización diaria falló"
        cuerpo = [
            "La pasada que trae las conversaciones de Chatwoot no pudo correr.",
            f"Motivo: {f['fallo']}",
            "",
            f"Último intento: {revisada}",
            f"Última conversación que sí llegó a entrar: {_local(f['ultima_actividad'])} "
            f"({_hace(f['horas_sin_actividad'])}).",
            "",
            "El dashboard sigue mostrando lo último que se trajo. Se reintenta solo mañana.",
        ]
    else:
        # El titulo y el cuerpo dicen el HECHO y dejan la causa abierta. Antes afirmaban que la
        # fuente estaba rota, y la primera vez que esto salto de verdad la causa era una campaña
        # de anuncios parada: no habia nada averiado. Un aviso que exagera se deja de creer en
        # cuanto alguien lo pilla una vez, y entonces deja de servir para lo que se hizo.
        titulo = "Sin actividad en el inbox"
        cuerpo = [
            f"La última conversación con actividad es del {_local(f['ultima_actividad'])} "
            f"({_hace(f['horas_sin_actividad'])}), y el dashboard muestra lo mismo desde entonces.",
            "",
            f"El inbox se leyó sin problemas ({f['conversaciones']} conversaciones), así que la "
            "conexión con Chatwoot y su API funcionan. Lo que no hay son mensajes nuevos. Desde "
            "aquí no se puede distinguir si es que no está escribiendo nadie o si algo se cortó "
            "antes de llegar a Chatwoot.",
            "",
            f"Última revisión: {revisada}",
            f"Leads nuevos o modificados: {f['nuevos']}",
            "",
            "Qué mirar, por orden:",
            "  1. La campaña Click-to-WhatsApp en Meta Ads Manager: estado y presupuesto. Si los "
            "leads entran por anuncios, una campaña parada da exactamente esto y no hay nada roto. "
            "Fue la causa la primera vez que llegó este aviso.",
            "  2. Si Meta sigue entregando mensajes de leads, y no solo acuses de entrega:",
            "     docker logs --since 48h chatwoot_web | grep '\"from\" =>' | wc -l",
            "     Si sale 0 pero hay POST a /webhooks/whatsapp, la tubería va y no escribe nadie.",
            "  3. El token de WhatsApp del inbox (caduca) y el workflow de n8n.",
        ]

    pie = (f"Aviso técnico automático de {NOMBRE}. Salta cuando pasan {f['umbral_horas']} horas sin "
           f"que nadie escriba (ALERTAS_FUENTE_HORAS) y se repite una vez al día mientras siga "
           f"así. Te llega a ti porque figuras en ALERTAS_TECNICO_CORREOS.")
    texto = f"{NOMBRE} · {titulo}\n\n" + "\n".join(cuerpo) + f"\n\n{pie}"
    if DASHBOARD_URL:
        texto += f"\n{DASHBOARD_URL}/"

    lineas = "".join(
        f'<p style="font:15px/1.6 Arial,sans-serif;color:#1e293b;margin:0 0 10px">{_esc(l)}</p>'
        if l else '<div style="height:6px"></div>' for l in cuerpo
    )
    html = (
        '<div style="max-width:600px;margin:0 auto;padding:24px;background:#ffffff">'
        f'<div style="font:800 20px Georgia,serif;color:#1e3a8a">{_esc(NOMBRE)}</div>'
        '<div style="font:10px/1.4 Arial,sans-serif;letter-spacing:.12em;text-transform:uppercase;'
        f'color:#64748b;margin-bottom:20px">{_esc(SUB)}</div>'
        f'<p style="font:600 17px Arial,sans-serif;color:#b91c1c;margin:0 0 14px">{_esc(titulo)}</p>'
        + lineas +
        '<p style="font:12px/1.6 Arial,sans-serif;color:#94a3b8;border-top:1px solid #e2e8f0;'
        f'padding-top:12px;margin-top:24px">{_esc(pie)}</p>'
        '</div>'
    )
    return f"{NOMBRE} · {titulo}", texto, html


async def _reservar_sistema(conn: asyncpg.Connection, tipo: str, clave: str) -> bool:
    """True si este aviso concreto no se habia mandado ya. Reservar antes de enviar evita
    que dos ejecuciones solapadas manden el mismo correo dos veces."""
    return bool(await conn.fetchval(
        "INSERT INTO sistema_alertas (tipo, clave) VALUES ($1, $2) "
        "ON CONFLICT DO NOTHING RETURNING tipo", tipo, clave))


async def revisar_fuente(conn: asyncpg.Connection) -> dict:
    """Avisa cuando dejan de entrar leads, o cuando la pasada que los trae no pudo correr.

    Es el unico aviso que mira el SISTEMA y no los leads. Todos los demas se disparan por algo
    que le pasa a una fila, y ahi esta el punto ciego: cuando la fuente se calla no aparece
    ninguna fila nueva de la que sospechar, asi que no salta nada y el dashboard sigue
    enseñando la foto de ayer con toda normalidad. Paso de verdad — tres dias congelado, y se
    descubrio mirando a mano, no porque el sistema lo dijera.

    La clave del antiduplicado lleva dentro los dias de silencio, asi que sale un correo por
    cada dia que la averia sigue viva. Es deliberado y no contradice la regla de no acostumbrar
    a nadie a ignorar avisos: esto no es un recordatorio, es una averia que cuesta ~7 leads al
    dia y que solo para cuando alguien la arregla.
    """
    f = await estado_fuente(conn)
    r = {**f, "tipo": None, "enviada": False,
         "destinos": len(ALERTAS_TECNICO_CORREOS), "resumen": ""}

    if not f["conocido"]:
        r["resumen"] = "aún no hay ninguna pasada registrada"
        return r

    if f["fallo"]:
        tipo, clave = "pasada_fallida", f["ultima_pasada"][:10]
    elif f["muda"]:
        tipo = "fuente_muda"
        clave = f"{f['ultima_actividad'] or 'sin-actividad'}/{int((f['horas_sin_actividad'] or 0) // 24)}"
    else:
        r["resumen"] = (f"al día: última conversación {_hace(f['horas_sin_actividad'])}, "
                        f"{f['nuevos']} nuevos en la última pasada")
        return r

    r["tipo"] = tipo
    if not (correo.configurado() and ALERTAS_TECNICO_CORREOS):
        # Sin canal no se reserva nada, para que el aviso siga pendiente el dia que si lo haya.
        falta = "ALERTAS_TECNICO_CORREOS" if correo.configurado() else "MAIL_* y ALERTAS_TECNICO_CORREOS"
        r["resumen"] = f"{TIPOS_SISTEMA[tipo]} — SIN AVISAR A NADIE: falta {falta}"
        return r

    if not await _reservar_sistema(conn, tipo, clave):
        r["resumen"] = f"{TIPOS_SISTEMA[tipo]} — ya avisado hoy"
        return r

    asunto, texto, html = _mensaje_fuente(tipo, f)
    try:
        await asyncio.to_thread(correo.enviar, ALERTAS_TECNICO_CORREOS, asunto, texto, html)
    except Exception as e:  # noqa: BLE001 — SMTP caido, red...
        # Se devuelve la reserva: perder el aviso de que no entran leads por un fallo puntual
        # del correo es justo lo que no puede pasar. Manana se reintenta.
        await conn.execute("DELETE FROM sistema_alertas WHERE tipo=$1 AND clave=$2", tipo, clave)
        r["resumen"] = f"{TIPOS_SISTEMA[tipo]} — el correo falló: {e}"
        return r

    r["enviada"] = True
    r["resumen"] = f"{TIPOS_SISTEMA[tipo]} — avisado a {', '.join(ALERTAS_TECNICO_CORREOS)}"
    return r


# ── Leads urgentes de la feria PBF 2026 ──────────────────────────────────────
#
# El bot de la feria marca prioridad='urgente' cuando un lead pide cita por dia y franja
# (todavia no hay Calendly de 30 minutos). Alguien tiene que confirmarle la hora exacta en
# 2 horas habiles (v4 §7), y John solo mira el dashboard a las 12:00 y a las 18:00: con eso
# solo, un lead que agenda a las 12:30 esperaria hasta la tarde. Por eso el urgente sale por
# correo apenas aparece, sin esperar a la pasada diaria. El resto de prioridades se queda en
# el dashboard.

URGENTES_DUENO = os.getenv("ALERTAS_URGENTES_DUENO", PERFIL.URGENTES_DUENO).strip().lower()

# Campaña de dueños dic-2026 (MAU_bot_flujo_campanas_dic26.md §1 y §3). El bot marca urgente
# cuando le pasa un lead a Diego, cuando el lead dice que ya agendo y cuando el cierre cae en
# una etiqueta que pide aviso inmediato. Esos avisos son de Diego, que es quien escribe y
# llama; no del dueño de las citas de la feria.
CAMPANA_DUENO = os.getenv("ALERTAS_CAMPANA_DUENO", PERFIL.CAMPANA_DUENO).strip().lower()

SQL_URGENTES = """
SELECT lead_id, contact_name, wa_display_name, company_name, perfil, num_ruc_rango, num_rucs,
       origen, color, oferta, cita_dia, cita_franja, prioridad_motivo, prioridad_at, is_test,
       fuente_anuncio, tipo_confirmado, quien_lleva, comprobantes_mes, facturacion_anual,
       meses_atrasado, dolor, ruteo
  FROM leads_dataset
 WHERE prioridad = 'urgente'
   AND prioridad_at > NOW() - INTERVAL '2 days'
"""

# Que dice cada motivo, cuales son de la campaña y el asunto corto: del perfil.
MOTIVOS_URGENTES = PERFIL.MOTIVOS_URGENTES
MOTIVOS_CAMPANA = PERFIL.MOTIVOS_CAMPANA
ASUNTO_URGENTE = PERFIL.ASUNTO_URGENTE


def dueno_urgente(motivo: str | None) -> str:
    return CAMPANA_DUENO if motivo in MOTIVOS_CAMPANA else URGENTES_DUENO


def _datos_urgente(r: asyncpg.Record) -> dict:
    rucs = r["num_rucs"] or r["num_ruc_rango"]
    campana = " · ".join(x for x in (
        r["fuente_anuncio"] if r["fuente_anuncio"] and r["fuente_anuncio"] != "sin_identificar" else None,
        r["tipo_confirmado"] if r["tipo_confirmado"] and r["tipo_confirmado"] != "por_confirmar" else None,
        f"lleva la contabilidad: {r['quien_lleva']}" if r["quien_lleva"] else None,
        f"{r['comprobantes_mes']} comprobantes al mes" if r["comprobantes_mes"] is not None else None,
        f"factura: {r['facturacion_anual']}" if r["facturacion_anual"] else None,
        f"atrasado: {r['meses_atrasado']}" if r["meses_atrasado"] else None,
        f"quiere: {r['dolor']}" if r["dolor"] else None,
        f"ruteo {r['ruteo']}" if r["ruteo"] else None) if x)
    return {
        "lead_id": r["lead_id"],
        "tipo": "lead_urgente",
        # La clave es el momento en que se marco: si el mismo lead vuelve a pedir cita,
        # es un aviso nuevo; si no, no se repite en cada vuelta del bucle.
        "fecha": r["prioridad_at"].isoformat(),
        "telefono": f"+{r['lead_id']}",
        "nombre": _nombre(r),
        "empresa": r["company_name"],
        "que": MOTIVOS_URGENTES.get(r["prioridad_motivo"], r["prioridad_motivo"] or "Urgente"),
        "cita": " · ".join(x for x in (r["oferta"], r["cita_dia"], r["cita_franja"]) if x),
        "ficha": " · ".join(x for x in (r["perfil"], f"{rucs} RUCs" if rucs else None,
                                       f"Semáforo {r['color']}" if r["color"] else None,
                                       f"origen {r['origen']}" if r["origen"] else None) if x),
        "campana": campana,
        "motivo": r["prioridad_motivo"],
        "prueba": bool(r["is_test"]),
        "url": f"{DASHBOARD_URL}/#detail/{r['lead_id']}" if DASHBOARD_URL else None,
    }


def _texto_urgente(a: dict) -> tuple[str, str, str]:
    marca = "[PRUEBA] " if a["prueba"] else ""
    de_campana = a.get("motivo") in MOTIVOS_CAMPANA
    asunto = f"{marca}{NOMBRE} · URGENTE · {a['nombre']} {ASUNTO_URGENTE.get(a.get('motivo'), 'lead prioritario de la campaña')}"
    # El plazo de 2 horas habiles es de la feria (v4 §7); en la campaña el aviso es "al instante".
    que = a["que"] if de_campana else f"{a['que']}{PERFIL.PLAZO_FUERA_DE_CAMPANA}"
    lineas = [f"{que}.", "",
              f"{a['nombre']}" + (f" — {a['empresa']}" if a["empresa"] else ""),
              f"WhatsApp: {a['telefono']}"]
    if a["cita"]:
        lineas.append(f"Pidió: {a['cita']}")
    if a.get("campana"):
        lineas.append(a["campana"])
    if a["ficha"]:
        lineas.append(a["ficha"])
    if a["url"]:
        lineas += ["", a["url"]]
    pie = PERFIL.PIE_URGENTE_CAMPANA if de_campana else PERFIL.PIE_URGENTE_OTRO
    lineas += ["", "--", pie]
    texto = "\n".join(lineas)
    html = (
        '<div style="max-width:600px;margin:0 auto;padding:24px;background:#ffffff">'
        f'<div style="font:800 20px Georgia,serif;color:#1e3a8a">{_esc(NOMBRE)}</div>'
        '<p style="font:600 15px/1.5 Arial,sans-serif;color:#dc2626;margin:16px 0 8px">'
        f'{_esc(que)}.</p>'
        '<div style="border-left:3px solid #dc2626;padding:2px 0 2px 12px">'
        f'<div style="font:600 15px/1.4 Arial,sans-serif;color:#1e293b">{_esc(a["nombre"])}'
        + (f' · {_esc(a["empresa"])}' if a["empresa"] else "") + '</div>'
        f'<div style="font:13px/1.5 Arial,sans-serif;color:#64748b">{_esc(a["telefono"])}</div>'
        + (f'<div style="font:14px/1.5 Arial,sans-serif;color:#1e293b">Pidió: {_esc(a["cita"])}</div>' if a["cita"] else "")
        + (f'<div style="font:13px/1.5 Arial,sans-serif;color:#475569">{_esc(a["campana"])}</div>' if a.get("campana") else "")
        + (f'<div style="font:13px/1.5 Arial,sans-serif;color:#475569">{_esc(a["ficha"])}</div>' if a["ficha"] else "")
        + (f'<div style="margin-top:6px"><a href="{_esc(a["url"])}" style="font:13px Arial,sans-serif;'
           f'color:#2563eb">Abrir en el dashboard</a></div>' if a["url"] else "")
        + '</div></div>'
    )
    return asunto, texto, html


async def revisar_urgentes(conn: asyncpg.Connection) -> dict:
    """Avisa por correo los leads urgentes nuevos. Idempotente: corre cada pocos minutos."""
    filas = await conn.fetch(SQL_URGENTES)
    r = {"urgentes": len(filas), "enviadas": 0, "fallos": []}
    if not filas:
        return r
    por_dueno: dict[str, list] = {}
    for f in filas:
        por_dueno.setdefault(dueno_urgente(f["prioridad_motivo"]), []).append(f)
    for dueno, suyas in por_dueno.items():
        destinos = correos_de(dueno)
        if not (correo.configurado() and destinos):
            # Sin canal no se reserva nada: el aviso queda pendiente para cuando lo haya.
            r["fallos"].append(f"sin correo para {dueno} (ALERTAS_CORREOS / MAIL_*)")
            continue
        for a in await _reservar(conn, [_datos_urgente(f) for f in suyas]):
            asunto, texto, html = _texto_urgente(a)
            try:
                await asyncio.to_thread(correo.enviar, destinos, asunto, texto, html)
                r["enviadas"] += 1
            except Exception as e:  # noqa: BLE001 — SMTP caido, red...
                await _soltar(conn, [a])
                r["fallos"].append(f"{a['lead_id']}: {e}")
    return r

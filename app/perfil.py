"""Perfil de negocio de esta instancia del dashboard.

El mismo codigo sirve a mas de un negocio: MAU (Contatech) y Crece Group, cada uno en su
propio contenedor y con su propia base. La variable PERFIL elige el modulo de app/perfiles/
(por defecto "mau"), y de ahi salen las etiquetas del embudo, la marca, el catalogo del brief,
la extraccion de la conversacion y los avisos urgentes.

Se resuelve AL IMPORTAR, no en el arranque de la app: alertas.py, backfill.py y
sync_planes.py toman sus constantes de modulo en la importacion, y un perfil que se eligiera
despues llegaria tarde para ellos.

Un perfil que no trae algo que el codigo da por hecho (los grupos estado/responsable/canal,
las etiquetas cliente y perdido...) hace fallar el arranque con el motivo, en vez de dejar
una pantalla a medias.
"""

import importlib
import os
import re

PERFIL_ID = (os.getenv("PERFIL") or "mau").strip().lower()
if not re.fullmatch(r"[a-z][a-z0-9_]*", PERFIL_ID):
    raise RuntimeError(f"PERFIL={PERFIL_ID!r} no es un nombre de perfil valido")

try:
    PERFIL = importlib.import_module(f"app.perfiles.{PERFIL_ID}")
except ModuleNotFoundError as e:
    raise RuntimeError(f"PERFIL={PERFIL_ID!r}: no existe app/perfiles/{PERFIL_ID}.py") from e

# Lo que todo perfil debe declarar. Los nombres son los de app/perfiles/mau.py.
REQUERIDOS = (
    "ID", "MARCA", "FUNCIONES", "ETIQUETAS", "OUTCOME_PRIORITY", "OUTCOME_LEGACY",
    "MODULOS", "LINK_TRIAL", "LINK_DEMO", "ficha_brief", "CAMPOS_DETALLE", "EXPORT_COLUMNAS",
    "SESSION_PREFIX", "TEST_LEADS", "SYSTEM_PROMPT", "EXTRACT_TOOL", "FEATURE_COLS",
    "COLUMNAS_LISTA", "COLUMNAS_PROPIAS", "UPSERT_SQL", "upsert_args",
    "URGENTES_DUENO", "CAMPANA_DUENO", "MOTIVOS_URGENTES", "MOTIVOS_CAMPANA",
    "ASUNTO_URGENTE", "PLAZO_FUERA_DE_CAMPANA", "PIE_URGENTE_CAMPANA", "PIE_URGENTE_OTRO",
)
MARCA_CLAVES = ("nombre", "sub", "titulo", "resumen", "brief_pie")
# El codigo nombra estos grupos y estas etiquetas: las estadisticas cuentan 'cliente', el
# reparto no toca los leads 'cliente'/'perdido', el responsable decide a quien va un aviso.
GRUPOS_OBLIGATORIOS = ("estado", "responsable", "canal")
ESTADOS_OBLIGATORIOS = ("cliente", "perdido")
# Interruptores conocidos. Uno que el perfil no mencione queda encendido: es lo que hace
# que el perfil MAU, que los enciende todos, se comporte igual que antes de existir esto.
FUNCIONES_CONOCIDAS = ("puntaje", "plan_mau", "afinidad", "feria")
SLUG = re.compile(r"[a-z][a-z0-9_]*")
# Colores que styles.css sabe pintar (badge-/sel-/dot-<color>). Otro sale sin color.
COLORES = {"amber", "blue", "brown", "cyan", "gray", "green", "indigo", "orange", "purple",
           "red", "slate", "teal"}
# Formatos de celda que sabe escribir el CSV (main._csv_valor).
FORMATOS_CSV = {"telefono", "texto", "si_no", "porcentaje", "lista", "fecha", "fecha_local",
                "fecha_hora_local"}
# Identificador SQL simple, para las columnas que un perfil agrega al arrancar.
COLUMNA_DDL = re.compile(r"[a-z_][a-z0-9_]* [a-z][a-z0-9_ \[\]()']*")


def _validar() -> None:
    faltan = [n for n in REQUERIDOS if not hasattr(PERFIL, n)]
    if faltan:
        raise RuntimeError(f"perfil {PERFIL_ID}: faltan {', '.join(faltan)}")
    if (m := [k for k in MARCA_CLAVES if not PERFIL.MARCA.get(k)]):
        raise RuntimeError(f"perfil {PERFIL_ID}: MARCA sin {', '.join(m)}")
    if (ajenas := sorted(set(PERFIL.FUNCIONES) - set(FUNCIONES_CONOCIDAS))):
        raise RuntimeError(f"perfil {PERFIL_ID}: funciones desconocidas {', '.join(ajenas)}")

    grupos = [g["key"] for g in PERFIL.ETIQUETAS]
    if (f := [g for g in GRUPOS_OBLIGATORIOS if g not in grupos]):
        raise RuntimeError(f"perfil {PERFIL_ID}: faltan los grupos de etiquetas {', '.join(f)}")
    vistas: set[str] = set()
    for g in PERFIL.ETIQUETAS:
        for t in g["tags"]:
            if not SLUG.fullmatch(t["v"]) or not t.get("l") or t.get("c") not in COLORES:
                raise RuntimeError(f"perfil {PERFIL_ID}: etiqueta mal formada {t!r}")
            if t["v"] in vistas:
                raise RuntimeError(f"perfil {PERFIL_ID}: la etiqueta {t['v']} esta repetida")
            vistas.add(t["v"])
    estados = {t["v"] for g in PERFIL.ETIQUETAS if g["key"] == "estado" for t in g["tags"]}
    if (f := [e for e in ESTADOS_OBLIGATORIOS if e not in estados]):
        raise RuntimeError(f"perfil {PERFIL_ID}: el grupo estado debe traer {', '.join(f)}")
    if set(PERFIL.OUTCOME_PRIORITY) != estados:
        raise RuntimeError(f"perfil {PERFIL_ID}: OUTCOME_PRIORITY debe ordenar exactamente "
                           f"las etiquetas de estado")
    # El cruce con los planes de MAU escribe estas tres (PLAN_ESTADO_TAG en main.py).
    if PERFIL.FUNCIONES.get("plan_mau", True) and "free_trial" not in estados:
        raise RuntimeError(f"perfil {PERFIL_ID}: plan_mau escribe free_trial y el grupo "
                           f"estado no la trae")
    # Opcional: el origen automatico del lead. El nombre va a la base, al filtro y al HTML.
    origenes = [o["nombre"] for o in getattr(PERFIL, "ORIGENES", [])]
    if len(set(origenes)) != len(origenes):
        raise RuntimeError(f"perfil {PERFIL_ID}: ORIGENES repite un nombre")
    for o in getattr(PERFIL, "ORIGENES", []):
        if not re.fullmatch(r"\w[\w ]*", o["nombre"]) or o.get("color") not in COLORES:
            raise RuntimeError(f"perfil {PERFIL_ID}: origen mal formado {o!r}")
    for cab, col, fmt in PERFIL.EXPORT_COLUMNAS:
        # La columna va tal cual en el SELECT del CSV: solo nombres simples.
        if not SLUG.fullmatch(col) or fmt not in FORMATOS_CSV or not cab:
            raise RuntimeError(f"perfil {PERFIL_ID}: columna del CSV no valida {(cab, col, fmt)!r}")
    for ddl in PERFIL.COLUMNAS_PROPIAS:
        if not COLUMNA_DDL.fullmatch(ddl):
            raise RuntimeError(f"perfil {PERFIL_ID}: columna propia no valida {ddl!r}")


_validar()

FUNCIONES: dict[str, bool] = {f: bool(PERFIL.FUNCIONES.get(f, True)) for f in FUNCIONES_CONOCIDAS}


def activa(funcion: str) -> bool:
    """¿Esta instancia usa esa funcion? Una funcion desconocida es un error de codigo."""
    return FUNCIONES[funcion]


def tag_groups() -> dict[str, list[str]]:
    """Las etiquetas por grupo, solo los slugs: la forma que usa el backend."""
    return {g["key"]: [t["v"] for t in g["tags"]] for g in PERFIL.ETIQUETAS}


def datos_front() -> dict:
    """Lo que el frontend necesita saber del perfil. Se inyecta en index.html.

    Nada de esto es secreto: hasta ahora vivia escrito en app/static/app.js, que se sirve
    sin sesion. No lleva correos, claves ni nada de la configuracion del servidor.
    """
    datos = {
        "id": PERFIL.ID,
        "marca": dict(PERFIL.MARCA),
        "funciones": dict(FUNCIONES),
        "etiquetas": PERFIL.ETIQUETAS,
        "campos_detalle": PERFIL.CAMPOS_DETALLE,
        "etiqueta_lista": getattr(PERFIL, "ETIQUETA_LISTA", ""),
    }
    # Solo si el perfil los declara: sin ellos no hay filtro ni lista de origen en pantalla.
    if (origenes := getattr(PERFIL, "ORIGENES", None)):
        datos["origenes"] = [{"v": o["nombre"], "c": o["color"]} for o in origenes]
    return datos

"""El perfil MAU tiene que dejar el dashboard exactamente como estaba antes de los perfiles.

tests/fixtures/perfil_mau_antes.json es la foto de las constantes de negocio tomada del commit
6d1dbb5, el ultimo sin perfiles: las del backend tal como las exponian main.py, catalog.py,
backfill.py y alertas.py, y las etiquetas y campos del detalle que tenia escritos app.js.
Si una de estas pruebas falla, el cambio movio algo de MAU, no solo de sitio.
"""
import json
import os
import re
import subprocess
import sys

from conftest import RAIZ

from app import afinidad, alertas, backfill, main, reparto
from app.perfil import FUNCIONES, PERFIL, datos_front

with open(os.path.join(RAIZ, "tests", "fixtures", "perfil_mau_antes.json"), encoding="utf-8") as f:
    ANTES = json.load(f)


def _foto_actual() -> dict:
    """Las mismas constantes que la foto, leidas de donde las sirve el codigo de ahora."""
    return {
        "TAG_GROUPS": main.TAG_GROUPS,
        "OUTCOME_PRIORITY": list(main.OUTCOME_PRIORITY),
        "OUTCOME_LEGACY": main.OUTCOME_LEGACY,
        "PLAN_ESTADO_TAG": main.PLAN_ESTADO_TAG,
        "MODULOS": PERFIL.MODULOS,
        "LINK_TRIAL": PERFIL.LINK_TRIAL,
        "LINK_DEMO": PERFIL.LINK_DEMO,
        "SYSTEM_PROMPT": backfill.SYSTEM_PROMPT,
        "EXTRACT_TOOL": backfill.EXTRACT_TOOL,
        "FEATURE_COLS": backfill.FEATURE_COLS,
        "SESSION_PREFIX": backfill.SESSION_PREFIX,
        "TEST_LEADS": sorted(backfill.TEST_LEADS),
        "UPSERT_SQL": backfill.UPSERT_SQL,
        "MOTIVOS_URGENTES": alertas.MOTIVOS_URGENTES,
        "MOTIVOS_CAMPANA": sorted(alertas.MOTIVOS_CAMPANA),
        "ASUNTO_URGENTE": alertas.ASUNTO_URGENTE,
        "URGENTES_DUENO": alertas.URGENTES_DUENO,
        "CAMPANA_DUENO": alertas.CAMPANA_DUENO,
        "TIPOS": alertas.TIPOS,
        "DIMENSIONES": afinidad.dimensiones_json(),
        "EXPORT_COLUMNAS": main.EXPORT_COLUMNAS,
    }


def test_constantes_del_backend_iguales():
    # Por JSON y no directo: la foto tiene listas donde el codigo tiene tuplas.
    actual = json.loads(json.dumps(_foto_actual(), ensure_ascii=False))
    for clave, antes in ANTES["backend"].items():
        assert actual[clave] == antes, clave
    assert set(actual) == set(ANTES["backend"])


def test_etiquetas_y_campos_del_front_iguales():
    front = json.loads(json.dumps(datos_front(), ensure_ascii=False))
    assert front["etiquetas"] == ANTES["frontend"]["TAG_GROUPS"]
    assert front["campos_detalle"] == ANTES["frontend"]["DETAIL_FIELDS"]
    assert front["etiqueta_lista"] == "Módulos de interés"


def test_mau_usa_todas_las_funciones():
    assert FUNCIONES == {"puntaje": True, "plan_mau": True, "afinidad": True, "feria": True}
    assert main.METODOS == ("serpiente", "afinidad")
    assert main.REPARTO_VENDEDORES == ["alyssa", "diego"]


def test_mau_conserva_su_cuenta_y_bandeja_de_chatwoot():
    if os.getenv("CHATWOOT_ACCOUNT_ID") or os.getenv("CHATWOOT_INBOX_ID"):
        return  # el entorno las fija; aqui solo se prueba el valor por defecto
    assert (backfill.CHATWOOT_ACCOUNT, backfill.CHATWOOT_INBOX) == ("1", 1)
    assert "CHATWOOT_ACCOUNT_ID" not in backfill.CHATWOOT_FALTA
    assert "CHATWOOT_INBOX_ID" not in backfill.CHATWOOT_FALTA


def test_index_html_lleva_la_marca_y_el_perfil():
    html = main.index_html()
    assert "<title>MAU — Leads Dashboard</title>" in html
    assert html.count('<span class="wordmark">MAU</span>') == 2
    assert html.count('<span class="brand-sub">Lead Scoring · Contatech</span>') == 2
    assert "Resumen del pipeline de leads de MAU." in html
    assert "{{MARCA_" not in html and "<!--PERFIL-->" not in html
    m = re.search(r"<script>window\.PERFIL = (.*?);</script>", html)
    assert m and json.loads(m.group(1)) == json.loads(json.dumps(datos_front(), ensure_ascii=False))
    # El perfil va antes de app.js, que lo lee al cargar.
    assert html.index("window.PERFIL") < html.index('src="/static/app.js"')


def test_index_html_escapa_lo_que_inyecta():
    marca = dict(PERFIL.MARCA)
    try:
        PERFIL.MARCA["nombre"] = "</script><b>X&Y"
        html = main.index_html()
    finally:
        PERFIL.MARCA.clear()
        PERFIL.MARCA.update(marca)
    assert "&lt;/script&gt;&lt;b&gt;X&amp;Y" in html
    # Dentro del <script> no puede aparecer un </script> que lo cierre antes de tiempo.
    bloque = html[html.index("<script>window.PERFIL"):]
    assert bloque.index("</script>") == bloque.index(";</script>") + 1


def test_serpiente_por_score_y_por_llegada():
    leads = [{"lead_id": "c", "conversion_prob": None}, {"lead_id": "a", "conversion_prob": 0.2},
             {"lead_id": "b", "conversion_prob": 0.9}]
    por_score = reparto.serpiente(leads, ["x", "y"])
    assert [a["lead_id"] for a in por_score["asignaciones"]] == ["b", "a", "c"]
    por_llegada = reparto.serpiente(leads, ["x", "y"], por_score=False)
    assert [a["lead_id"] for a in por_llegada["asignaciones"]] == ["c", "a", "b"]
    assert [a["vendedor"] for a in por_llegada["asignaciones"]] == ["x", "y", "y"]


def _importar_con(perfil: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PERFIL=perfil)
    return subprocess.run([sys.executable, "-c", "import app.perfil"], cwd=RAIZ, env=env,
                          capture_output=True, text=True)


def test_perfil_con_nombre_raro_no_arranca():
    r = _importar_con("../mau")
    assert r.returncode != 0 and "no es un nombre de perfil valido" in r.stderr


def test_perfil_que_no_existe_no_arranca():
    r = _importar_con("no_existe")
    assert r.returncode != 0 and "no existe app/perfiles/no_existe.py" in r.stderr

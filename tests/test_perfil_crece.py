"""El perfil Crece arranca, apaga lo que es de MAU y no deja rastro de la marca MAU.

Corre en un proceso aparte: el perfil se fija al importar app.perfil, y este proceso de
pruebas ya importo el de MAU (tests/conftest.py).
"""
import json
import os
import subprocess
import sys

from conftest import RAIZ

REVISION = r'''
import asyncio, json, re
from app import backfill, alertas, estilo_leads, main, reparto
from app.perfil import FUNCIONES, PERFIL, datos_front

r = {}
r["funciones"] = FUNCIONES
r["metodos"] = list(main.METODOS)
r["vendedores"] = main.REPARTO_VENDEDORES
r["responsables"] = main.TAG_GROUPS["responsable"]
r["prefijo"] = backfill.SESSION_PREFIX
html = main.index_html()
r["titulo"] = re.search(r"<title>(.*?)</title>", html).group(1)
r["mau_en_html"] = [l.strip() for l in html.splitlines()
                    if "MAU" in l and "<!--" not in l and "MAU Comunica" not in l
                    and "window.PERFIL" not in l]
r["props"] = sorted(backfill.EXTRACT_TOOL["input_schema"]["properties"])
r["feature_cols"] = sorted(backfill.FEATURE_COLS)
r["enum_servicios"] = backfill.EXTRACT_TOOL["input_schema"]["properties"]["modulos_interes"]["items"]["enum"]
r["servicios"] = list(PERFIL.MODULOS)
r["front_origenes"] = [o["v"] for o in datos_front()["origenes"]]
r["filtro_origen"] = [list(main._filtros_leads(*[None] * 10, fuente=v)) for v in ("Web", "sin_identificar", None)]
r["front_etiquetas"] = [g["key"] for g in datos_front()["etiquetas"]]

data = backfill.normalize({"segmento": "empresa", "trabajadores": 4, "modulos_interes": None,
                           "pidio_demo": True, "qualified": True}, message_count=6)
class Conn:
    async def execute(self, sql, *args):
        self.sql, self.args = sql, args
c = Conn()
asyncio.run(backfill.upsert_lead(c, "51900000001", "crece-bot-51900000001", data, "T", None))
r["placeholders"] = max(int(n) for n in re.findall(r"\$(\d+)", c.sql))
r["args"] = len(c.args)

brief = main.build_brief({"lead_id": "51900000001", "contact_name": "Ana", "segmento": "empresa",
                          "modulos_interes": ["planilla", "x"], "qualified": False})
r["brief"] = {k: brief[k] for k in ("perfil", "modulos", "siguiente_paso")}

a = alertas._datos_urgente({
    "lead_id": "51900000001", "contact_name": "Ana", "wa_display_name": None,
    "company_name": None, "perfil": None, "num_ruc_rango": None, "num_rucs": None,
    "origen": None, "color": None, "oferta": None, "cita_dia": None, "cita_franja": None,
    "prioridad_motivo": "pide_reunion", "is_test": False, "prioridad_at": main.datetime.now(),
    "fuente_anuncio": None, "tipo_confirmado": None, "quien_lleva": None,
    "comprobantes_mes": None, "facturacion_anual": None, "meses_atrasado": None,
    "dolor": None, "ruteo": None})
r["urgente"] = list(alertas._texto_urgente(a))
r["candidatos_orden"] = [x["lead_id"] for x in reparto.serpiente(
    [{"lead_id": "z", "conversion_prob": None}, {"lead_id": "a", "conversion_prob": None}],
    ["ana", "beto"], por_score=FUNCIONES["puntaje"])["asignaciones"]]
from app import correo
r["chatwoot"] = [backfill.CHATWOOT_ACCOUNT, backfill.CHATWOOT_INBOX]
r["chatwoot_falta"] = backfill.CHATWOOT_FALTA
r["remitente"] = correo.MAIL_FROM_NAME
r["modelo"] = backfill.EXTRACT_MODEL
r["csv"] = [col for _c, col, _f in main.EXPORT_COLUMNAS]
try:
    asyncio.run(estilo_leads.run(None))
    r["estilo"] = "corrio"
except SystemExit as e:
    r["estilo"] = str(e)
print(json.dumps(r, ensure_ascii=False, default=str))
'''


def _revisar(env_extra: dict) -> dict:
    # PYTHONIOENCODING: en Windows el hijo escribiria en cp1252 y la salida no se leeria.
    env = dict(os.environ, PERFIL="crece", PYTHONIOENCODING="utf-8")
    for k in ("REPARTO_VENDEDORES", "ALERTAS_URGENTES_DUENO", "ALERTAS_CAMPANA_DUENO", "TEST_LEADS",
              "CHATWOOT_API_TOKEN", "CHATWOOT_ACCOUNT_ID", "CHATWOOT_INBOX_ID"):
        env.pop(k, None)
    env.update(env_extra)
    p = subprocess.run([sys.executable, "-c", REVISION], cwd=RAIZ, env=env,
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_perfil_crece():
    r = _revisar({"RESPONSABLES": "ana, Beto"})
    assert r["funciones"] == {"puntaje": False, "plan_mau": False, "afinidad": False, "feria": False}
    assert r["metodos"] == ["serpiente"]
    assert r["responsables"] == ["ana", "beto"]
    # Sin REPARTO_VENDEDORES entran todos los responsables.
    assert r["vendedores"] == ["ana", "beto"]
    assert r["prefijo"] == "crece-bot-"
    assert r["titulo"] == "Crece Group — Leads"
    assert r["mau_en_html"] == []
    assert r["props"] == r["feature_cols"]
    assert r["enum_servicios"] == r["servicios"]
    assert r["front_etiquetas"] == ["estado", "responsable", "canal"]
    assert r["front_origenes"] == ["Anuncio", "Web", "Facebook", "Instagram"]
    (web, args), (sin, sin_args), (todo, _) = r["filtro_origen"]
    assert web.endswith("fuente_anuncio = $1") and args == ["Web"]
    assert sin.endswith("fuente_anuncio IS NULL") and sin_args == []
    assert "fuente_anuncio" not in todo
    assert r["placeholders"] == r["args"] == 28
    assert r["brief"]["modulos"] == [{"nombre": "Planilla", "desc": r["brief"]["modulos"][0]["desc"]}]
    assert r["brief"]["siguiente_paso"]["link"] == ""
    asunto, texto, html = r["urgente"]
    assert asunto.startswith("Crece Group · URGENTE · Ana pidió reunión")
    assert "MAU" not in texto and "MAU" not in html and "PBF" not in texto
    # Sin score el reparto respeta el orden de llegada que le da la consulta.
    assert r["candidatos_orden"] == ["z", "a"]
    assert "no usa el reparto por afinidad" in r["estilo"]


def test_perfil_crece_sin_responsables_arranca():
    r = _revisar({"RESPONSABLES": ""})
    assert r["responsables"] == [] and r["vendedores"] == []


def test_variables_en_blanco_cuentan_como_sin_definir():
    # Asi llegan desde el env_file de docker-compose.crece.yml cuando se dejan vacias.
    r = _revisar({"RESPONSABLES": "ana,beto", "REPARTO_VENDEDORES": "", "CHATWOOT_INBOX_ID": "",
                  "CHATWOOT_ACCOUNT_ID": "", "REPARTO_CAPACIDAD": "", "SYNC_PLANES_HORA": "",
                  "ALERTAS_FUENTE_HORAS": "", "MAIL_PORT": "", "MAIL_FROM_NAME": "",
                  "EXTRACT_MODEL": "", "CHATWOOT_API_TOKEN": "x"})
    assert r["vendedores"] == ["ana", "beto"]
    # Crece no hereda la cuenta ni la bandeja de MAU: quedan sin definir y se avisa.
    assert r["chatwoot"] == ["", None]
    assert r["chatwoot_falta"] == ["CHATWOOT_ACCOUNT_ID", "CHATWOOT_INBOX_ID"]


def test_crece_lee_la_bandeja_que_se_le_da():
    r = _revisar({"CHATWOOT_API_TOKEN": "x", "CHATWOOT_ACCOUNT_ID": "6", "CHATWOOT_INBOX_ID": "7"})
    assert r["chatwoot"] == ["6", 7]
    assert r["chatwoot_falta"] == []
    assert r["remitente"] == "Crece Group"
    assert r["modelo"] == "claude-sonnet-4-6"


def test_el_csv_de_crece_lleva_su_calificacion():
    r = _revisar({"RESPONSABLES": "ana"})
    for col in ("regimen", "trabajadores", "ciudad", "quien_lleva", "meses_atrasado",
                "facturacion_anual", "comprobantes_mes", "modulos_interes"):
        assert col in r["csv"], col
    assert not {"conversion_prob", "plan_estado", "origen", "estado_pbf"} & set(r["csv"])

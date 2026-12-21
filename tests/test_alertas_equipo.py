"""Alertas del equipo (seguimiento vencido y lead sin atender): encendidas en Crece, ausentes en MAU.

Lo de MAU corre en este proceso; lo de Crece en uno aparte, porque el perfil se fija al importar.
La logica de las consultas (que lead cuenta como atendido, desde cuando se mide) se prueba
contra Postgres fuera de esta suite, que no levanta base.
"""
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from conftest import RAIZ

from app import alertas


class ConnFalsa:
    """Anota las consultas y no devuelve filas."""

    def __init__(self):
        self.consultas = []

    async def fetch(self, sql, *args):
        self.consultas.append((sql, args))
        return []


def test_mau_no_trae_las_alertas_del_equipo():
    assert alertas.SEGUIMIENTO_VENCIDO is False and alertas.SIN_ATENDER_HORAS == 0
    assert list(alertas.TIPOS) == ["trial_por_vencer", "pago_estancado"]
    assert alertas.DIARIAS == ("trial_por_vencer", "pago_estancado")

    c = ConnFalsa()
    datos = asyncio.run(alertas.evaluar(c))
    assert [sql for sql, _ in c.consultas] == [alertas.SQL_TRIAL, alertas.SQL_PAGO]
    assert datos["umbrales"] == {"trial_dias": alertas.ALERTAS_TRIAL_DIAS,
                                 "pago_dias": alertas.ALERTAS_PAGO_DIAS}
    assert datos["por_tipo"] == {"trial_por_vencer": 0, "pago_estancado": 0}
    assert asyncio.run(alertas.revisar_sin_atender(ConnFalsa())) is None


def test_mau_estado_config_sin_reglas_nuevas(monkeypatch):
    monkeypatch.setattr(alertas.correo, "configurado", lambda: True)
    texto = alertas.estado_config()
    assert (f" | trial: {alertas.ALERTAS_TRIAL_DIAS} días antes | pago: {alertas.ALERTAS_PAGO_DIAS} "
            "días sin aprobar | dueño por defecto: ") in texto
    assert "seguimiento" not in texto and "sin atender" not in texto


REVISION = r'''
import asyncio, json
from datetime import datetime, timedelta, timezone
from app import alertas

class ConnFalsa:
    def __init__(self):
        self.consultas = []
    async def fetch(self, sql, *args):
        self.consultas.append((sql, len(args)))
        return []

r = {"tipos": list(alertas.TIPOS), "diarias": list(alertas.DIARIAS),
     "horas": alertas.SIN_ATENDER_HORAS, "horario": alertas._texto_horario(),
     "error_horario": alertas.HORARIO_ERROR, "config": alertas.estado_config()}

c = ConnFalsa()
datos = asyncio.run(alertas.evaluar(c))
r["consultas"] = [(sql == alertas.SQL_SIN_ATENDER, "lead_notas" in sql, n) for sql, n in c.consultas]
r["umbrales"] = datos["umbrales"]
r["reglas"] = datos["reglas"]
c = ConnFalsa()
r["diaria"] = asyncio.run(alertas.revisar_y_avisar(c))["por_tipo"]
r["diaria_consultas"] = len(c.consultas)

lima = timezone(timedelta(hours=-5))
r["en_horario"] = [alertas.en_horario(datetime(2026, 12, d, h, m, tzinfo=lima)) for d, h, m in
                   ((21, 8, 0), (21, 19, 59), (21, 20, 0), (21, 7, 59), (19, 10, 0), (20, 10, 0))]
c = ConnFalsa()
r["fuera"] = asyncio.run(alertas.revisar_sin_atender(c, datetime(2026, 12, 20, 10, 0, tzinfo=lima)))
r["fuera_consultas"] = len(c.consultas)

desde = datetime(2026, 12, 18, 15, 7, tzinfo=timezone.utc)
avisos = [
    {"tipo": "lead_sin_atender", "lead_id": "51900000001", "telefono": "+51900000001",
     "nombre": "Ana <b>", "empresa": "Estudio & Co", "responsable": "ana", "plan": None,
     "dias": 0, "fecha": "2026-12-18", "siguiente_paso": None, "url": "http://d/#detail/1",
     "horas": 5, "desde": desde.isoformat(), "sin_responsable": True, "clave": "sin-responsable"},
    {"tipo": "seguimiento_vencido", "lead_id": "51900000002", "telefono": "+51900000002",
     "nombre": "Beto", "empresa": None, "responsable": "ana", "plan": None, "dias": 1,
     "fecha": "2026-12-19", "siguiente_paso": "Confirmar la reunión", "autor": "bot", "url": None},
    {"tipo": "seguimiento_vencido", "lead_id": "51900000003", "telefono": "+51900000003",
     "nombre": "Caro", "empresa": None, "responsable": "ana", "plan": None, "dias": 3,
     "fecha": "2026-12-17", "siguiente_paso": "Mandar propuesta", "autor": "ana", "url": None},
]
datos = {"umbrales": {"sin_atender_horas": 2, "horario": "x"},
         "reglas": ["seguimiento_vencido", "lead_sin_atender"]}
r["asunto"] = alertas._asunto(avisos)
r["asunto_uno"] = alertas._asunto(avisos[:1])
r["texto"] = alertas.texto_correo(datos, avisos, "ana")
r["html"] = alertas.html_correo(datos, avisos, "ana")
r["pie_sin_resp"] = alertas._pie({"umbrales": {}, "reglas": ["seguimiento_vencido"]}, avisos[1:])
r["claves"] = [alertas._clave(a) for a in avisos]
print(json.dumps(r, ensure_ascii=False, default=str))
'''


def _revisar(env_extra: dict) -> dict:
    # Correo de mentira: sin el, estado_config solo dice «desactivadas». Aqui no se envia nada.
    env = dict(os.environ, PERFIL="crece", PYTHONIOENCODING="utf-8", RESPONSABLES="ana,beto",
               MAIL_HOST="smtp.invalid", MAIL_USERNAME="alertas@ejemplo.invalid", MAIL_PASSWORD="x")
    for k in ("ALERTAS_SIN_ATENDER_HORAS", "ALERTAS_HORARIO", "ALERTAS_DIAS",
              "ALERTAS_DUENO_DEFECTO", "SYNC_PLANES_HORA"):
        env.pop(k, None)
    env.update(env_extra)
    p = subprocess.run([sys.executable, "-c", REVISION], cwd=RAIZ, env=env,
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_crece_enciende_las_dos():
    r = _revisar({})
    assert r["tipos"] == ["seguimiento_vencido", "lead_sin_atender"]
    # «Sin atender» no va en el correo diario: sale cada 5 minutos dentro del horario.
    assert r["diarias"] == ["seguimiento_vencido"]
    assert r["horas"] == 2
    assert r["horario"] == "de 8:00 a 20:00, de lunes a sábado"
    assert r["error_horario"] == ""
    assert "seguimiento vencido: a las 07:00" in r["config"]
    assert "sin atender: 2 h, de 8:00 a 20:00, de lunes a sábado" in r["config"]
    assert "trial" not in r["config"]
    # Con «sin atender» encendida, el vencido solo mira leads que alguien toco (lead_notas).
    assert r["consultas"] == [[False, True, 4], [True, True, 3]]
    assert r["umbrales"] == {"sin_atender_horas": 2, "horario": r["horario"]}
    assert r["diaria"] == {"seguimiento_vencido": 0} and r["diaria_consultas"] == 1


def test_crece_horario():
    r = _revisar({})
    # Lunes 21/12 a las 8:00 y 19:59 si; a las 20:00 y 7:59 no; sabado 19 si; domingo 20 no.
    assert r["en_horario"] == [True, True, False, False, True, False]
    assert r["fuera"] == {"en_horario": False, "enviadas": 0, "fallos": []}
    assert r["fuera_consultas"] == 0


def test_crece_horario_por_variable():
    r = _revisar({"ALERTAS_HORARIO": "9-18", "ALERTAS_DIAS": "lun,mié,vie"})
    assert r["horario"] == "de 9:00 a 18:00, los lunes, miércoles y viernes"
    r = _revisar({"ALERTAS_DIAS": "sab-dom"})
    assert r["horario"] == "de 8:00 a 20:00, los sábados y domingos"
    r = _revisar({"ALERTAS_DIAS": "Lunes-Domingo"})
    assert r["horario"] == "de 8:00 a 20:00, todos los días"


def test_crece_horario_mal_escrito_no_tumba_el_arranque():
    r = _revisar({"ALERTAS_HORARIO": "20-8", "ALERTAS_DIAS": "lun-sab"})
    assert r["horario"] == "de 8:00 a 20:00, de lunes a sábado"
    assert "no se entienden" in r["error_horario"] and "no se entienden" in r["config"]
    r = _revisar({"ALERTAS_DIAS": "feriados"})
    assert "no se entienden" in r["error_horario"]


def test_crece_umbral_por_variable_y_apagado():
    assert _revisar({"ALERTAS_SIN_ATENDER_HORAS": "4"})["horas"] == 4
    assert _revisar({"ALERTAS_SIN_ATENDER_HORAS": ""})["horas"] == 2
    r = _revisar({"ALERTAS_SIN_ATENDER_HORAS": "0"})
    assert r["horas"] == 0 and r["tipos"] == ["seguimiento_vencido"]
    # Apagada «sin atender», el vencido avisa tambien los leads que nadie toco.
    assert r["consultas"] == [[False, False, 3]]
    assert r["fuera"] is None


def test_crece_textos_del_correo():
    r = _revisar({})
    assert r["asunto"] == "Crece Group · 2 seguimientos vencidos y 1 lead sin atender"
    assert r["asunto_uno"] == "Crece Group · 1 lead sin atender"
    texto = r["texto"]
    assert texto.startswith("Hola Ana:\n\nEstos 3 leads necesitan que hagas algo hoy.")
    assert "SEGUIMIENTO VENCIDO" in texto and "LEAD SIN ATENDER" in texto
    assert "El siguiente paso era para el 19/12/2026 y venció ayer" in texto
    assert "El siguiente paso era para el 17/12/2026 y venció hace 3 días" in texto
    assert "Siguiente paso: Confirmar la reunión (lo anotó el agente)" in texto
    assert "Siguiente paso: Mandar propuesta\n" in texto
    # 15:07 UTC son las 10:07 en Lima.
    assert ("Sin atender desde el 18/12/2026 a las 10:07 (hace 5 horas). "
            "No tiene responsable: asígnalo o tómalo") in texto
    assert ("leads abiertos cuyo siguiente paso ya pasó de fecha, y leads que llevan 2 horas o más "
            "sin una etapa") in texto
    assert "o porque recibes los que todavía no tienen responsable" in texto
    assert "MAU" not in texto and "prueba" not in texto.lower() and "pago" not in texto
    html = r["html"]
    assert "Ana &lt;b&gt;" in html and "Estudio &amp; Co" in html and "Ana <b>" not in html
    assert "venció ayer" in html and "(lo anotó el agente)" in html
    # Un correo sin leads huerfanos no habla del dueño por defecto.
    assert "todavía no tienen responsable" not in r["pie_sin_resp"]
    assert r["claves"] == ["sin-responsable", "2026-12-19", "2026-12-17"]

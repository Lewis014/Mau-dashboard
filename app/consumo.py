"""Cuanto cuesta y cuanto tarda cada llamada de pago: la extraccion con Claude y los embeddings.

Ese dato se tiraba: la API devuelve los tokens de cada respuesta y nadie los guardaba, asi que
la unica forma de saber cuanto cuesta procesar un lead era estimarlo por el tamaño del texto.
Aqui queda una fila por llamada, con su duracion, para poder responder «cuanto cuesta un lead»
y «cuanto tarda» con lo que de verdad paso, sin gastar una sola llamada mas en medirlo.

Lo usan el backfill (etapa «extraccion») y el scoring, tanto el de la pasada como el boton
«Calcular» del dashboard (etapa «scoring»). La tabla se crea al arrancar la app (app/main.py).
"""

REGISTRO_SQL = """
INSERT INTO consumo_api (
    lead_id, etapa, origen, modelo, tokens_entrada, tokens_salida, duracion_ms
) VALUES ($1, $2, $3, $4, $5, $6, $7)
"""


async def registrar_consumo(conn, etapa: str, lead_id: str, origen: str, consumo: dict) -> None:
    """Anota una llamada. `conn` puede ser una conexion o el pool: solo se usa execute().

    Nunca lanza: es contabilidad, y perder una fila no justifica tumbar la pasada ni dejar al
    vendedor sin su score. Si la tabla aun no existe (codigo nuevo sin reiniciar la app) se
    avisa por consola y se sigue.
    """
    try:
        await conn.execute(
            REGISTRO_SQL, lead_id, etapa, origen, consumo["modelo"],
            consumo.get("tokens_entrada"), consumo.get("tokens_salida"), consumo["duracion_ms"],
        )
    except Exception as e:  # noqa: BLE001 — anotar no puede tumbar lo que se estaba haciendo
        print(f"[consumo] no se pudo anotar {etapa} de {lead_id}: {e}", flush=True)

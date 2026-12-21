"""Scoring de conversion: transcript -> P(conversion) con el modelo entrenado.

Modelo portable (`leads_model.json`): coeficientes de la regresion logistica +
metadatos del encoder. Se puntua en Python puro (sigmoid), SIN sklearn, para no
acoplar la version de sklearn del contenedor con la de Colab y evitar dependencias
pesadas (scipy). Para una LogReg binaria, sigmoid(w.x + b) reproduce EXACTAMENTE
`predict_proba(...)[:,1]`.

Pipeline (identico al de entrenamiento y validacion del notebook):
    transcript -> OpenAI text-embedding-3-large (3072d) -> L2-normalize -> sigmoid(w.x + b)
De la conversacion solo se puntua el tramo previo a la oferta de la demo (ver tramo_puntuable).

Formato de leads_model.json (lo exporta la seccion 6 del notebook):
    {"coef": [...3072 floats...], "intercept": float,
     "l2_normalize": true, "encoder": "text-embedding-3-large", "emb_dim": 3072}

Env:
    MODEL_PATH   -> ruta al json (default app/models/leads_model.json; en Docker /models/leads_model.json)
    EMBED_MODEL  -> encoder (default text-embedding-3-large; DEBE coincidir con el del entrenamiento)
    OPENAI_API_KEY
"""
import json
import math
import os
import re
import time
from functools import lru_cache
from typing import Optional

MODEL_PATH = os.getenv(
    "MODEL_PATH",
    os.path.join(os.path.dirname(__file__), "models", "leads_model.json"),
)
EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-large")
MAX_CHARS = 8000  # recorte defensivo por request de embeddings
# Como se reconoce en la conversacion la oferta de la demo: por el enlace de reserva (LINK_DEMO
# en app/perfiles/mau.py). Es la misma expresion con la que se valido el modelo; si el enlace cambia
# de servicio, hay que cambiarla aqui y volver a validar.
OFERTA_DEMO = re.compile(r"calendly", re.I)


def tramo_puntuable(transcript: str) -> str:
    """Lo que se puntua de una conversacion: todo lo anterior a la oferta de la demo.

    Corta justo antes de la primera linea con el enlace de reserva o de la primera intervencion
    de un agente humano, lo que ocurra primero; si no hay ninguna de las dos, va entera. Es el
    mismo recorte con el que se valido el modelo sobre conversaciones reales. Lo que viene
    despues ya contiene el desenlace (la confirmacion de la cita, el seguimiento del vendedor):
    puntuarlo le sube el score a quien ya recibio la oferta, que es justo el lead que menos
    falta hace subir en la lista, y deja de ser el numero que se valido.
    """
    lineas = [l for l in (transcript or "").split("\n") if l.strip()]
    corte = next((i for i, l in enumerate(lineas)
                  if l.startswith("AGENTE:") or OFERTA_DEMO.search(l)), len(lineas))
    return "\n".join(lineas[:corte])


@lru_cache(maxsize=1)
def _load_model() -> dict:
    with open(MODEL_PATH, "r", encoding="utf-8") as f:
        m = json.load(f)
    m["coef"] = [float(x) for x in m["coef"]]
    m["intercept"] = float(m["intercept"])
    return m


def _embed(text: str) -> tuple[list[float], int]:
    """Embedding del texto y los tokens que cobro OpenAI por el."""
    from openai import OpenAI  # import perezoso: la API solo se necesita al puntuar

    client = OpenAI()  # usa OPENAI_API_KEY del entorno
    resp = client.embeddings.create(model=EMBED_MODEL, input=[text[:MAX_CHARS]])
    return resp.data[0].embedding, resp.usage.total_tokens


def _l2(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def score_text(transcript: str) -> tuple[Optional[float], Optional[dict]]:
    """Devuelve (P(conversion) en [0,1], consumo), o (None, None) si no hay nada que puntuar.

    Puntua solo el tramo previo a la oferta (ver tramo_puntuable). `consumo` es lo que costo y
    tardo la llamada de embeddings, la unica de pago del scoring; lo guarda quien llama (ver
    app/consumo.py).
    """
    texto = tramo_puntuable(transcript)
    if not texto:
        return None, None
    m = _load_model()
    t0 = time.perf_counter()
    emb, tokens = _embed(texto)
    consumo = {
        "modelo": EMBED_MODEL,
        "tokens_entrada": tokens,
        "tokens_salida": None,  # un embedding no genera texto
        "duracion_ms": round((time.perf_counter() - t0) * 1000),
    }
    if len(emb) != len(m["coef"]):
        raise ValueError(
            f"Dim del embedding ({len(emb)}) != dim del modelo ({len(m['coef'])}); "
            f"revisa EMBED_MODEL ({EMBED_MODEL})."
        )
    x = _l2(emb) if m.get("l2_normalize", True) else emb
    z = m["intercept"] + sum(w * xi for w, xi in zip(m["coef"], x))
    return 1.0 / (1.0 + math.exp(-z)), consumo

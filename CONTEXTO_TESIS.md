# Contexto de tesis — Sistema de Lead Scoring + Briefs para MAU

> Documento de handoff para Claude Code. Resume el proyecto, lo construido, los esquemas y los pendientes.

---

## 1. Contexto académico

- **Autor:** Piero — último año de Ingeniería de Sistemas, UNSA (Arequipa, Perú). Advisor: Dr. Víctor Manuel Cornejo Aparicio. También CTO/Fullstack en Mau Comunica.
- **Tesis:** sistema inteligente de *lead scoring* + generación de *briefs* de venta para **MAU**, el chatbot comercial B2B de **Contatech** (Asistente Contable Virtual, Perú/LATAM), desplegado en WhatsApp vía Chatwoot.
- **Workflow del sistema:**
  1. Entrenar un modelo de predicción de conversión.
  2. Extraer y estructurar features desde conversaciones reales de Chatwoot/WhatsApp.
  3. Puntuar leads por probabilidad de conversión.
  4. Generar briefs personalizados cruzando leads de alto score contra el catálogo de servicios.
- **Marco de defensa:** cada decisión (dataset, features, metodología) debe ser defendible ante jurado. El **dataset propio etiquetado de Chatwoot es la contribución empírica central**.

---

## 2. Enfoque de ML (estado actual)

- Pivote: de XGBoost sobre features lexicales hechas a mano → **transfer learning con embeddings semánticos multilingües**.
- Encoder: `text-embedding-3-large` (3072 dims) → PCA a ~100. Entrenamiento sobre el dataset sintético en inglés `DeepMostInnovations/saas-sales-conversations` (HuggingFace, Apache-2.0), transferido a conversaciones reales en español.
- Justificación: el encoder multilingüe mapea frases equivalentes ("¿precio?" ≈ "pricing?") al mismo espacio → basta **validar** con 30–50 conversaciones reales etiquetadas, no reentrenar desde cero.
- **Criterio de éxito (vara de la tesis):** que funcione, no que sea óptimo. Si en la muestra real da AUC > ~0.65–0.70 → transfiere, se defiende tal cual. Si da ~0.50 → plan B.

### Aprendizajes que restringen las decisiones (no re-litigar)
- Features lexicales hechas a mano ≈ aleatorias (AUC ~0.55). Embeddings semánticos solos ≈ AUC 0.86. La fusión aporta poco.
- Métricas de engagement pre-calculadas (`customer_engagement`, `sales_effectiveness`) = **data leakage** (AUC 0.99 irreproducible en producción). No usar.
- La etiqueta de entrenamiento debe ser el **resultado de negocio**, no un heurístico del LLM. Entrenar contra el `qualified` del LLM = predecir el juicio del LLM, no la conversión (fallo vulnerable ante jurado).
- **Paridad feature-despliegue:** las features de entrenamiento deben ser extraíbles de un chat en vivo. Esto descartó X Education (analytics web) e IBM Watson (métricas de pipeline CRM) como datasets directos.
- **Leads abiertos se excluyen del entrenamiento** (sesgo de censura).
- `num_rucs`, `volumen_comprobantes` (proxy de deal size) y `canal` (route to market) son features defendibles, respaldadas por la investigación de predictores de IBM Watson.

---

## 3. Arquitectura del sistema

**Infra (Docker en VM `mau-vm-bot-procesa-005`, proyecto `~/contatech-aegis`):** n8n, Chatwoot, WhatsApp, **Postgres** (compartido con n8n Chat Memory), Redis (debounce), Qdrant (RAG/KB), MinIO, Telegram, HubSpot.

**Flujo n8n (4 fases):**
1. Sincronización RAG (MinIO → Qdrant, embeddings OpenAI).
2. Recepción + debounce (Chatwoot → Redis, ventana 8s).
3. Cerebro del agente: `AI Sales Agent` (Postgres Chat Memory + Claude Chat Model + tools Qdrant) → `Parse Agent Output` (separa texto de respuesta del JSON de seguimiento).
4. Calificación + CRM (gate `Lead Qualified?` → Telegram + HubSpot upsert/deal/note + nota en Chatwoot).

**Capa de datos para la tesis (lo nuevo):**
- **`leads_dataset`** (Postgres, misma instancia): un snapshot de features por lead, upsert por `lead_id`.
- **Nodo Upsert** insertado **después de `Parse Agent Output`, antes del gate `Lead Qualified?`** → registra TODA conversación (no solo las calificadas; se necesita la clase negativa).
- **Dashboard** (FastAPI + Vue 3): lista leads, etiqueta `outcome` manualmente, genera briefs. Desplegado tras el mismo nginx que n8n, unido a la red Docker de n8n, alcanza Postgres por el nombre de contenedor `postgres`.

### Clave de join
- `n8n_chat_histories.session_id` = `sales-bot-<telefono>`.
- `lead_id` = teléfono = `session_id` sin el prefijo `sales-bot-`.

---

## 4. Decisiones clave de esta iteración

1. **El JSON viejo era para handoff a CRM, no para predecir.** Capturaba identidad (PII) pero tiraba las señales crudas de tamaño (`num_rucs`, `volumen_comprobantes`), guardando solo el resultado digerido (`ticket_estimado`, `tipo_lead`, que son juicios del LLM). Por eso los 97 históricos son débiles.
2. **`qualified` ≠ `converted`.** `qualified` es un FEATURE (heurístico del agente / "ya hay contacto"), no la etiqueta. La etiqueta real es el resultado downstream.
3. **Schema de features rediseñado:** +11 campos estructurados con enums/números/booleanos, regla anti-alucinación (nunca inventar `num_rucs`/`volumen_comprobantes`), y se eliminó el ambiguo `domain`.
4. **Etiquetas múltiples (`outcome_tags`), no un enum:** un lead lleva a la vez su estado de venta, su responsable y su canal de origen (p. ej. `demo_agendada` + `diego` + `meta`), así que la etiqueta es un `TEXT[]` y no un valor único. Para la tesis se sigue derivando un **estado principal** en `outcome` (la etiqueta más avanzada del embudo: `cliente > perdido > free_trial > cotizacion > demo_realizada > demo_agendada > llamada > insistir > lead_interesado > llamada_no_responde`, o `nuevo` sin ninguna). Solo `cliente`/`free_trial` (positivos) y `perdido` (negativo) entran al entrenamiento; los estados en curso son censura y se excluyen. `perdido` va por delante de `free_trial` a propósito: un trial que se fuga es un negativo. Etiqueta atada a hecho objetivo cuando se pueda.
5. **`is_test`** para excluir conversaciones de prueba (el primer lead capturado, `51934226756` "Douglas" con el correo del propio Piero, ya está marcado).
6. **Backfill re-extrae desde texto crudo**, no confía en el JSON viejo: los 97 son heterogéneos (algunos de un prompt B2B genérico anterior, ni siquiera contable; otros basura tipo "Hola"/"Hola"). Filtra sesiones con < 2 turnos humanos sustantivos.

---

## 5. Esquemas y comandos

### `leads_dataset` (DDL aplicado)
```sql
CREATE TABLE IF NOT EXISTS leads_dataset (
  lead_id VARCHAR(255) PRIMARY KEY,        -- telefono (session_id sin 'sales-bot-')
  session_id VARCHAR(255),
  -- Identidad / CRM
  contact_name TEXT, email TEXT, company_name TEXT, tax_id TEXT, wa_display_name TEXT,
  -- Features de contenido (extraccion NLP)
  industry TEXT,
  segmento TEXT,                  -- independiente | estudio | empresa
  num_rucs INTEGER,
  volumen_comprobantes INTEGER,
  modulos_interes TEXT[],         -- {comunica,valida,procesa}
  solucion_actual TEXT,           -- manual | concar | exige | contasis | starsoft | odoo | otro | ninguno
  objecion TEXT,                  -- precio | tiene_personal | integracion | pensarlo | ninguna
  urgencia TEXT,                  -- alta | media | baja
  pidio_demo BOOLEAN,
  dolor_principal TEXT,
  -- Features de comportamiento
  canal TEXT DEFAULT 'whatsapp',
  message_count INTEGER,
  was_debounced BOOLEAN,
  -- Juicios del agente (features, NO label)
  tipo_lead TEXT, ticket_estimado TEXT, qualified BOOLEAN,
  -- Etiquetas (se llenan desde el dashboard). Un lead puede llevar varias y de grupos
  -- distintos, por eso son un array y no un enum:
  --   estado      lead_interesado|llamada|llamada_no_responde|insistir|demo_agendada|
  --               demo_realizada|cotizacion|free_trial|cliente|perdido
  --   responsable alyssa|diego|jhon
  --   canal       meta|organico|tiktok
  outcome_tags TEXT[] NOT NULL DEFAULT '{}',
  -- Estado principal DERIVADO de outcome_tags (no se edita a mano): la etiqueta de estado
  -- mas avanzada del embudo, o 'nuevo' si aun no tiene ninguna. Existe para que el KPI de
  -- clientes y el pipeline de la tesis sigan teniendo un valor unico por lead.
  outcome TEXT DEFAULT 'nuevo',
  outcome_date TIMESTAMPTZ, outcome_source TEXT,   -- manual | auto
  -- Estado comercial traido de mau-web por app/sync_planes.py (no se edita a mano).
  -- Deriva de user_plan_history: 'Aprobado' = un pago. user_plans.state NO sirve, porque
  -- su cron lleva a 'Expirado' tanto al que agoto la prueba como al cliente que no renovo.
  plan_estado TEXT,     -- cliente_activo|ex_cliente|trial_activo|trial_vencido|pago_en_verificacion|sin_cuenta
  plan_nombre TEXT, plan_inicia TIMESTAMPTZ, plan_expira TIMESTAMPTZ,
  plan_pagos INTEGER,   -- nº de pagos aprobados; 0 = probo y nunca compro
  plan_user_id INTEGER, plan_match TEXT, plan_sync_at TIMESTAMPTZ,
  plan_estado_desde TIMESTAMPTZ,  -- desde cuando esta en ese plan_estado; sin esto no se
                                  -- puede saber cuanto lleva un pago sin aprobarse
  -- Seguimiento: QUE toca hacer y CUANDO. Uno por lead (se reemplaza, no se acumula), por
  -- eso vive aqui y no en una tabla: asi se filtra y se ordena sin join.
  siguiente_paso TEXT,            -- max 140 caracteres; si necesita mas, es una nota
  siguiente_paso_fecha DATE,      -- obligatoria si hay texto: lo que no puede vencer no se ve
  siguiente_paso_autor TEXT, siguiente_paso_at TIMESTAMPTZ,
  captured_at TIMESTAMPTZ DEFAULT now(),
  updated_at TIMESTAMPTZ DEFAULT now(),
  is_test BOOLEAN DEFAULT false
);

-- Contrasenas que cada persona se cambio a si misma, derivadas con scrypt (nunca en claro).
-- Solo aparece quien la haya cambiado; el resto entra con la de DASHBOARD_USERS, que es la
-- credencial INICIAL. Esa variable sigue mandando sobre QUIEN puede entrar; esta tabla solo
-- sobre cual es su clave. Borrar una fila = devolverle su contrasena inicial.
CREATE TABLE dashboard_usuarios (
  usuario        TEXT PRIMARY KEY,
  clave_hash     TEXT NOT NULL,     -- scrypt$n$r$p$sal$hash (parametros dentro del propio hash)
  actualizado_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Notas por lead: varias, en orden cronologico. El autor NO lo manda el cliente, sale del
-- token de sesion (un usuario por vendedor, DASHBOARD_USERS). El CASCADE es lo que
-- garantiza que las notas se borran con el lead a nivel de base de datos.
CREATE TABLE lead_notas (
  id        BIGSERIAL PRIMARY KEY,
  lead_id   VARCHAR(255) NOT NULL REFERENCES leads_dataset(lead_id) ON DELETE CASCADE,
  texto     TEXT NOT NULL,
  autor     TEXT NOT NULL,
  creado_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Alertas ya enviadas (app/alertas.py). La PK es el antiduplicado: `clave` identifica el
-- HECHO del que se avisa (fecha de vencimiento del trial, o dia en que el pago entro en
-- verificacion), no el dia del aviso, para no repetir el mismo mensaje cada mañana.
CREATE TABLE lead_alertas (
  lead_id    VARCHAR(255) NOT NULL REFERENCES leads_dataset(lead_id) ON DELETE CASCADE,
  tipo       TEXT NOT NULL,     -- trial_por_vencer | pago_estancado
  clave      TEXT NOT NULL,
  enviada_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (lead_id, tipo, clave)
);

-- Reparto de leads entre vendedores (app/reparto.py). Existen por dos razones: de aqui sale
-- el cursor de rotacion de la serpiente (`abrio` = quien abrio el lote anterior), y la
-- etiqueta de responsable se SOBRESCRIBE, asi que sin historial se pierde quien recibio
-- que, cuando y en que puesto del ranking. Sin eso no se puede evaluar el reparto despues.
CREATE TABLE reparto_lotes (
  id          BIGSERIAL PRIMARY KEY,
  metodo      TEXT NOT NULL,           -- 'serpiente' (metodo 1)
  creado_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  autor       TEXT NOT NULL,           -- del token de sesion, no del cliente
  inicio      INTEGER NOT NULL,        -- indice del asiento que abrio la ronda 1
  abrio       TEXT,                    -- y su NOMBRE: el equipo cambia entre lotes
  vendedores  TEXT[] NOT NULL DEFAULT '{}',
  capacidad   INTEGER,                 -- tope aplicado; NULL/0 = sin tope
  leads       INTEGER NOT NULL DEFAULT 0,
  sin_asignar INTEGER NOT NULL DEFAULT 0
);

-- Perfil de afinidad del vendedor (metodo 2, app/afinidad.py): con que clientes trabaja mejor,
-- una fila por (vendedor, dimension, clave), de 0 a 1. `origen` esta en la clave primaria para
-- que lo calculado desde conversaciones cerradas conviva algun dia con lo que se puso a mano.
CREATE TABLE vendedor_perfil (
  vendedor        TEXT NOT NULL,
  dimension       TEXT NOT NULL,   -- segmento | modulo | tamano | estilo | objecion | migracion
  clave           TEXT NOT NULL,   -- estudio | procesa | grande | tarea | precio | concar ...
  afinidad        REAL NOT NULL CHECK (afinidad >= 0 AND afinidad <= 1),
  origen          TEXT NOT NULL DEFAULT 'manual',   -- manual | observado
  actualizado_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  actualizado_por TEXT,
  PRIMARY KEY (vendedor, dimension, clave, origen)
);

-- Ajustes por vendedor que no son afinidad: UN valor por persona, no uno por dimension.
CREATE TABLE vendedor_ajustes (
  vendedor        TEXT PRIMARY KEY,
  capacidad       INTEGER CHECK (capacidad IS NULL OR capacidad >= 0),  -- NULL = global; 0 = sin tope
  notas           TEXT,
  actualizado_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  actualizado_por TEXT
);

CREATE TABLE reparto_asignaciones (
  id          BIGSERIAL PRIMARY KEY,
  lote_id     BIGINT NOT NULL REFERENCES reparto_lotes(id) ON DELETE CASCADE,
  lead_id     VARCHAR(255) NOT NULL REFERENCES leads_dataset(lead_id) ON DELETE CASCADE,
  vendedor    TEXT NOT NULL,
  ronda       INTEGER NOT NULL,
  posicion    INTEGER NOT NULL,        -- puesto en el ranking del lote
  score       REAL,                    -- el conversion_prob del momento del reparto
  asignado_at TIMESTAMPTZ NOT NULL DEFAULT now()   -- base del futuro SLA de primer contacto
);

-- Una fila por llamada de pago (app/consumo.py): la extraccion con Claude y los embeddings
-- del scoring, con los tokens que devolvio la API y lo que tardo. De aqui salen el costo y el
-- tiempo reales por lead. SET NULL y no CASCADE: es contabilidad y sobrevive al lead, pero
-- sin quedarse con su telefono. (pasadas_backfill.duracion_s guarda lo que tardo la pasada.)
CREATE TABLE consumo_api (
  id             BIGSERIAL PRIMARY KEY,
  creado_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  lead_id        VARCHAR(255) REFERENCES leads_dataset(lead_id) ON DELETE SET NULL,
  etapa          TEXT NOT NULL,     -- extraccion | scoring
  origen         TEXT NOT NULL,     -- diaria | manual | cli
  modelo         TEXT NOT NULL,
  tokens_entrada INTEGER,
  tokens_salida  INTEGER,           -- NULL en scoring: un embedding no genera texto
  duracion_ms    INTEGER NOT NULL
);

-- Quien consulto el brief de que lead, y cuando (boton «Generar brief»). El brief se arma
-- al vuelo y no se guarda: esta tabla es el unico rastro de su uso. El usuario sale del token
-- de sesion, no del cliente.
CREATE TABLE brief_consultas (
  id        BIGSERIAL PRIMARY KEY,
  lead_id   VARCHAR(255) REFERENCES leads_dataset(lead_id) ON DELETE SET NULL,
  usuario   TEXT NOT NULL,
  creado_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### `n8n_chat_histories` (existente, de n8n)
```
id          integer  PK
session_id  varchar(255)   -- 'sales-bot-<telefono>'
message     jsonb          -- formato LangChain: {"type":"human"|"ai","content":"..."}
```

### Dashboard — estructura del proyecto
```
mau-dashboard/
├── docker-compose.yml      # une la red externa de n8n (N8N_NETWORK, ~ contatech-aegis_default)
├── Dockerfile
├── requirements.txt        # fastapi, uvicorn, psycopg2-binary, anthropic, pydantic, python-dotenv
├── .env                    # DB_*, ANTHROPIC_API_KEY, BRIEF_MODEL, APP_TOKEN, N8N_NETWORK
└── app/
    ├── main.py             # GET /api/leads · PATCH /api/leads/{id}/outcome · POST /api/leads/{id}/brief · static
    ├── db.py               # get_conn() via env vars (DB_HOST=postgres)
    ├── catalog.py          # catalogo MAU seed (3 modulos) — TODO: poblar desde Qdrant
    ├── backfill.py         # re-extraccion de features desde transcripts -> upsert leads_dataset
    │                       #   (Claude tool-use / JSON forzado, default claude-sonnet-4-6,
    │                       #    anti-alucinacion num_rucs/volumen, filtro <2 turnos sustantivos,
    │                       #    preserva outcome/is_test en el upsert)
    └── static/index.html   # SPA vanilla JS con hash-routing y sidebar: Dashboard (KPIs via
                            #   GET /api/stats), Leads (tabla), Detalle de lead (features +
                            #   transcript + brief + score) y Etiquetado (cola outcome=nuevo)
```

### Comandos
```bash
# Correr el backfill dentro del contenedor del dashboard (ya tiene deps, env y red):
docker compose up -d --build                                   # rebuild con backfill.py
docker compose exec dashboard python -m app.backfill --dry-run --limit 5   # ensayo, no escribe
docker compose exec dashboard python -m app.backfill           # corrida real (upsert)
# Opcional para depurar una sola conversacion:
# docker compose exec dashboard python -m app.backfill --only-session sales-bot-51999999999

# Diagnostico de senal aprovechable en los historicos:
SELECT count(*) total,
       count(num_rucs) con_rucs,
       count(*) FILTER (WHERE segmento <> '') con_segmento,
       count(volumen_comprobantes) con_volumen,
       count(*) FILTER (WHERE dolor_principal <> '') con_dolor
FROM leads_dataset WHERE is_test = false;
```

---

## 6. Pendientes (orden de ataque)

1. **Correr el backfill** de los ~97 históricos (`docker compose exec dashboard python backfill.py`) y ejecutar el `SELECT` de diagnóstico. → Decidir si los 97 sirven como set de **validación** o solo de prueba.
2. **Definir y cablear el `outcome`:** cómo se sabe quién convirtió — Calendly (demo agendada), registro en `bot.contatech.lat` (trial), o stage del Deal en HubSpot. Hoy se etiqueta **manualmente** desde el dashboard; evaluar wiring automático.
3. **Etiquetar** outcomes (los 97 + leads nuevos) hasta juntar dataset entrenable. Resolver censura (no tratar `en_seguimiento` como negativo).
4. **Entrenar el modelo:** embeddings multilingües sobre el proxy sintético → transferir → validar en los reales etiquetados. Objetivo AUC > 0.65–0.70.
5. ~~**Dashboard v2:** agregar columna de **score**.~~ ✅ **HECHO**: scoring en vivo cableado (ver "Scoring en producción" abajo). Falta solo la validación real (bloqueada por #3). Integrar briefs con KB de Qdrant queda diferido (hoy plantilla).
6. **Documento de tesis — inconsistencias a resolver:** dos versiones del objetivo principal, dos definiciones de la variable dependiente, conflicto "exploratorio" vs otro tipo de investigación.
7. **Defensa — interpretabilidad:** SHAP sobre componentes PCA no es interpretable → alternativa recomendada: **trayectoria de probabilidad por turno** de la conversación.
8. ~~**Confirmar** el encoder exacto que genera los embeddings de 3072 dims.~~ ✅ **RESUELTO**: el proxy `saas-sales-conversations` trae `embedding_0..3071` precalculados → encoder = `text-embedding-3-large` (3072 dims). La validación real debe usar el MISMO encoder.

### Progreso de entrenamiento (ml/Leads_Tesis.ipynb)
- **Cambio de modelo (decisión metodológica):** se descartó XGBoost como modelo final. En embeddings densos la señal es linealmente separable y un **linear probe** transfiere mejor ante el cambio de dominio inglés→español (menos varianza, menos sobreajuste a quirks del proxy sintético). XGBoost ≈ 0.864 ≈ "embeddings solos" → no aporta sobre un lineal.
- **Pipeline final:** `text-embedding-3-large` (3072) **L2-normalizado** → **regresión logística L2 calibrada** (`C` por CV). XGBoost y SVM lineal quedan como **baselines de comparación** en una tabla (LogReg/SVM/XGB × full-dim/PCA-100) que **justifica empíricamente** la elección. PCA pasa a ablación opcional, no obligatoria.
- **Mejoras de rigor añadidas:** curva de calibración + Brier (score = probabilidad real, no ranking); **IC 95% bootstrap del AUC** (crítico por N real chico); **evaluación por prefijos + trayectoria de probabilidad por turno** (refleja despliegue real, resuelve que `full_text` "filtra" el cierre, y cubre interpretabilidad #7 sin SHAP-sobre-PCA).
- **Resultado proxy previo (baseline XGBoost):** AUC 0.864 / AP 0.856 — confirma que el pipeline embeddings→clasificador aprende la conversión. La tabla comparativa del notebook nuevo fija cuál lineal gana.
- **Pendiente para cerrar #4:** etiquetar `outcome` real (lista de convertidos vía HubSpot/Calendly/registro) y correr la sección 7 → AUC real con IC = métrica central.

### Scoring en producción (cableado)
- **Modelo portable:** la sección 6 del notebook exporta `leads_model.json` (coeficientes de la LogReg + metadatos). El dashboard puntúa en **Python puro** (`sigmoid(w·x + b)`), sin sklearn → evita acoplar versiones (Colab 1.6.1 vs contenedor) y dependencias pesadas. Reproduce `predict_proba` con diff ~1e-16.
- **`app/scoring.py`:** `score_text(transcript)` → OpenAI `text-embedding-3-large` (3072d) → L2-normalize → prob. Env: `OPENAI_API_KEY`, `MODEL_PATH` (default `/models/leads_model.json`, montado como volumen `./models:ro`), `EMBED_MODEL`.
- **`app/score_leads.py`:** batch que crea la columna `leads_dataset.conversion_prob` (real) y puntúa los leads con transcript. `python -m app.score_leads` (solo faltantes) · `--all` · `--only-lead` · `--dry-run`.
- **API:** `POST /api/leads/{id}/score` puntúa un lead on-demand; `GET /api/leads?sort=score` ordena por `conversion_prob DESC`.
- **Dashboard:** columna **P(conv.)** con barra + % (verde ≥60, ámbar ≥30, gris), botón "Calcular" por lead, y orden "Prob. conversión".
- **Despliegue:** copiar `leads_model.json` a `mau-dashboard/models/` en el servidor, `OPENAI_API_KEY` en `.env`, `docker compose up -d --build`, luego `docker compose exec dashboard python -m app.score_leads`.
- **CAVEAT:** el modelo está entrenado en el proxy (inglés) y **aún no validado** en los reales (español). El score es utilizable pero su calidad se confirma con la sección 7 una vez existan las etiquetas.

### Reparto de leads entre vendedores — Método 1: serpiente (`app/reparto.py`)

El ranking de `conversion_prob` dice a quién atender primero; el reparto dice **quién** lo
atiende. Hasta ahora el responsable se ponía a mano como etiqueta.

**El método.** Se ordenan los candidatos por probabilidad y se reparten por rondas
invirtiendo el orden en cada una (*snake draft*): `A B C / C B A / A B C…`. El asiento que
abre la ronda 1 **rota un puesto en cada lote**, y ese cursor sale del historial
(`reparto_lotes.abrio`), no de una tabla de ajustes.

**Por qué invertir, con números.** Sobre un top 20 con una curva de scores realista (0.86 →
0.30, 10.97 conversiones esperadas en total), las tres carteras salen 7/7/6 leads con valores
3.79 / 3.74 / 3.44. La brecha entre el mejor y el peor es **0.35**; con round-robin simple
(1-2-3 siempre) es **0.67**. Ninguno de los dos crea ni destruye valor —la suma es la misma—,
solo deciden quién se lo lleva; la serpiente lo reparte el doble de parejo. Reproducible con
`python -m app.reparto`, que imprime el reparto, las carteras y ambas brechas.

**Por qué no algo más sofisticado.** Maximizar conversiones totales es formalmente un
problema de asignación (húngaro / min-cost flow) sobre una matriz `valor[lead][vendedor]`.
Eso exige saber que un vendedor cierra mejor cierto tipo de lead, y con 3 vendedores y ~53
leads etiquetables esa matriz es ruido: harían falta del orden de 30–50 cierres **por
vendedor y por segmento**. Además tiene una trampa de realimentación: dar los buenos leads al
mejor closer sube su tasa, lo que "justifica" seguir dándoselos. Y como `conversion_prob`
correlaciona con el resultado por construcción, quien reciba leads mejor puntuados mostrará
mejor tasa sin importar su habilidad — comparar vendedores exige hacerlo **a igual score**.
Un método así necesitaría exploración deliberada (ε-greedy o Thompson sampling) para que los
datos no confirmen la propia decisión.

**Límite conocido del método 1:** reparte partes IGUALES; no mira la carga que cada uno ya
arrastra. `REPARTO_CAPACIDAD` solo corta por arriba. Equilibrar por carga acumulada —dar cada
lead que entra a quien tenga el valor acumulado más bajo, que además funciona en vivo y no
por lotes— sería el método 2.

**Quién entra al reparto:** `REPARTO_VENDEDORES` (env, hoy `alyssa,diego`), que es un
**subconjunto** de `TAG_GROUPS["responsable"]`. La distinción importa: llevar un lead y estar
en la cola de reparto no son lo mismo. **Jhon es administrador, no vendedor** — puede quedarse
con un lead puntual, por eso sigue siendo una etiqueta de responsable válida, pero no le toca
su parte del lote y el endpoint rechaza asignárselo. Con dos personas la serpiente degenera en
alternancia pura (A B / B A), que es el reparto perfectamente parejo. Sumar a alguien pide
además añadirlo a `TAG_GROUPS` en `main.py` y en `app.js`, de donde salen etiqueta, color y
filtros; el arranque lo dice en el log (`[reparto] serpiente entre … | fuera del reparto: …`).

**Qué entra al reparto:** leads con `conversion_prob`, sin etiqueta de responsable, sin
cerrar (`cliente`/`perdido`) y con `is_test = false`. Los que ya tienen dueño se excluyen a
propósito: reasignar por lotes le quitaría a alguien un lead que quizá ya trabajó.

**Capacidad.** `REPARTO_CAPACIDAD` (env, por defecto **0 = sin tope**) es el máximo de leads
abiertos por persona. Los huecos libres se calculan contra la carga real. Lo que no cabe se
queda sin asignar y se muestra: con 9/4/6 abiertos y tope 12, un top 20 se reparte 3/8/6 y
tres leads esperan al próximo lote. El defecto es 0 a propósito — inventar aquí un número que
nadie ha medido dejaría leads sin repartir por una cifra falsa.

**Flujo y endpoints.** Siempre se previsualiza antes de aplicar; aplicar escribe el
responsable de leads reales y de esa etiqueta salen las alertas por correo de cada persona.
- `GET /api/reparto/preview?limit=&vendedores=&capacidad=` — calcula sin escribir nada.
  Devuelve `equipo` (todos los del reparto, para pintar sus tarjetas) y `vendedores` (los que
  participan en ESE lote): el frontend no deduce el equipo, se lo dice el backend.
- `POST /api/reparto/aplicar` — recibe **el lote que se vio**, no unos filtros para
  recalcular. Revalida lead por lead (`FOR UPDATE`); lo que cambió entre mirar y aplicar se
  omite diciendo por qué, y el resto se aplica igual. No toca `outcome` ni `outcome_date`: el
  responsable no es un hito del embudo y fecharlo como tal falsearía el Scoreboard.
- `GET /api/reparto/historial` — los últimos lotes.

**Tablas nuevas:** `reparto_lotes` (método, autor, quién abrió, equipo, capacidad) y
`reparto_asignaciones` (lote, lead, vendedor, ronda, puesto, score, fecha). Existen por dos
razones: de ahí sale el cursor de rotación, y la etiqueta de responsable se sobrescribe —sin
historial no se puede evaluar después si el reparto funcionó, ni medir desde cuándo lo tiene
alguien, que es la base de un futuro SLA de primer contacto.

**Pantalla «Reparto»:** tarjeta por vendedor (se pulsa para dejar a alguien fuera del lote de
hoy, p. ej. vacaciones), aviso con quién abre y la brecha resultante, tabla del lote con
puesto/lead/probabilidad/ronda/responsable, y la lista de los que se quedan esperando.
Aplicar pide confirmación en dos pasos.

**Pendiente, y es lo que más pesa:** el SLA de reasignación — si el responsable no toca el
lead en X horas (escalonado por score), vuelve al pozo. Ahí es donde el ranking se convierte
en dinero: el factor que más mueve la conversión es el tiempo hasta el primer contacto, no
quién atiende. Requiere `primer_contacto_at`, que todavía no se registra.

**Método 2 — afinidad vendedor–lead (planificado, no implementado):** revisión de literatura
y diseño en [`docs/reparto-metodo-2-afinidad.md`](docs/reparto-metodo-2-afinidad.md). Resumen: el
conocimiento del cliente y del producto es el predictor número uno (Verbeke 2011, β=.28) y es lo
único que se puede *emparejar*; similitud demográfica, personalidad y orientación al cliente no
sirven como clave. Tres dimensiones con datos ya extraídos (`segmento`, `modulos_interes`, tamaño
por `num_rucs`), dos por extraer (estilo de comunicación, objeción de precio). Debe correr lead
por lead al llegar, no por lotes (HBR 2011: una hora de retraso cuesta 7× la calificación), y se
diseña como **experimento aleatorizado contra el método 1**, estratificado por score, porque con
41 cerrados y **cero ventas atribuidas a un vendedor** no hay forma de estimar afinidades con
datos: arrancan como criterio experto.

**Perfil de vendedor (hecho, 10/09/2026) — la mitad del vendedor del método 2.** Pantalla
«Vendedores»: seis preguntas por vendedor (segmento, módulo, tamaño de cuenta, estilo de
conversación, objeción de precio, migración desde competidor), cada respuesta de 0 a 10 por
clave (0 = le cuesta, 5 = neutro, 10 = su fuerte), más un **tope de leads abiertos por persona**
que el reparto en serpiente ya respeta (vacío = el global `REPARTO_CAPACIDAD`, 0 = sin tope). Las
dimensiones, sus preguntas y la validación viven en `app/afinidad.py` (`python -m app.afinidad`
imprime el cuestionario); el backend las manda y el formulario solo las pinta. **Quien está en el
reparto no edita perfiles** —ni el suyo—: editan el administrador, el token de API y quien no entra
en la cola (jhon). Un perfil sin rellenar es neutro en todo: el método 2 se comportaría como un
reparto parejo, no sesgado. Endpoints `GET /api/vendedores` y `PUT /api/vendedores/{v}/perfil`.
**Método 2 implementado (10/09/2026):** `afinidad(lead, vendedor)` = media ponderada por pesos de
lo que el perfil dice sobre las claves del lead (neutro donde falta dato); el reparto hereda los
cupos de la serpiente y un húngaro decide quién va con quién (con perfiles neutros = serpiente
exacta; holgura de una casilla cuando *n* no es múltiplo de *k*). Conmutador **Serpiente |
Afinidad** en Reparto, columna «Afinidad» con el porqué, `reparto_asignaciones.afinidad`/`brazo`.
Ensayo con 212 candidatos reales y perfiles hipotéticos: 90–96 % de los leads con segmento van a
quien mejor lo trabaja (60–64 % por azar), brecha 0,08 frente a 0,01. Pendiente: brazo aleatorio
por lead; `agentes_humanos` en el transcript (dice `AGENTE:` sin nombre). **Estilo del lead (10/09/2026):** de tres atributos leídos de su redacción, entran `estilo_consulta` (directo · explorador, 77 % clasificable) y `dominio_tecnico` solo en su positivo `alto` (13 %); **`registro` se descartó** —18 cercanos contra 1 formal, por WhatsApp casi todos tutean—. Las reglas del extractor son operativas («formuló una pregunta concreta»), no descriptivas, porque si no clasificaba a quien solo respondía al bot. Extracción en `app/backfill.py` (`ESTILO_PROPS`) y relleno hacia atrás con `app/estilo_leads.py`.

**CAVEAT heredado del score:** `conversion_prob` sigue sin validar contra outcomes reales
(modelo entrenado en el proxy en inglés, ver pendiente #4). El reparto usa el ranking para
decidir el **orden** y el equilibrio de las carteras, que es un uso de bajo riesgo, y el
historial que genera es justamente el dato que después valida el modelo.

### Hallazgo crítico: sesgo de censura por atención humana (resuelto)
- El flujo n8n muere en `Agent Assigned?` (output[0] vacío) cuando un humano toma la conversación (~20% de los casos). En ese estado **no corre el Upsert ni el Postgres Chat Memory** → lo que el lead dice durante atención humana **no se guarda en `leads_dataset` ni en `n8n_chat_histories`**. Solo vive en Chatwoot.
- Sesgo serio: las conversaciones escaladas a humano suelen ser las más valiosas (las que convierten) → el dataset quedaba truncado justo en la clase positiva.
- **Fix aplicado:** `backfill.py` ahora lee los transcripts **completos desde la API de Chatwoot** (`--source chatwoot`, default; lead+bot+agente), no de la memoria del bot. Guarda el transcript en la nueva columna `leads_dataset.transcript`, de la que la validación (notebook §7.1) toma el `full_text` → features y embeddings salen de la misma fuente completa.
- Requiere: `ALTER TABLE leads_dataset ADD COLUMN transcript TEXT;` y `CHATWOOT_API_TOKEN` en el `.env`.
- Consistencia con el proxy: el proxy embeddea la conversación completa (incluye turnos del vendedor), así que validar sobre el transcript completo es lo correcto. Puntuar solo la fase-bot (deployment real) queda como refinamiento/trabajo futuro.
- Pendiente complementario (no urgente): captura incondicional en n8n (nodo antes de `Agent Assigned?`) para no perder mensajes hacia adelante.
- Hallazgos del proxy: `outcome` (0/1) es el target de conversión; `customer_engagement`/`sales_effectiveness` confirmados como leakage (excluidos); `probability_trajectory` por turno disponible → base para interpretabilidad (pendiente #7).
- Backfill ejecutado: 53 leads entrenables de 97 (44 basura con <2 turnos sustantivos). Cobertura: segmento 94%, dolor 83%, num_rucs 57%. Balance qualified ~2:1.
- Pendiente para cerrar #4: etiquetar `outcome` real en el dashboard y correr la sección 7 del notebook.

---

## 7. Referencias

- **Dataset proxy:** `DeepMostInnovations/saas-sales-conversations` (HF, 100k sintéticas, Apache-2.0).
- **Citas académicas:** UCI Bank Marketing (Moro et al. 2014); COLING 2025 (arXiv:2412.19490); investigación de predictores de IBM Watson.
- **Stack ML:** Python, XGBoost, SHAP, PCA, HuggingFace `datasets`, Google Colab (`Leads_Tesis.ipynb`).
- **Stack app:** FastAPI + Vue 3 (dashboard); Postgres (compartido), n8n, Chatwoot, WhatsApp, Anthropic SDK (extracción).

# Instancia de Crece Group

El dashboard de Crece es el mismo código que el de MAU, levantado otra vez con `PERFIL=crece`, en una base aparte y con la cuenta de Crece en Chatwoot. Corre en procesa-005, al lado del de MAU, sin compartir datos con él.

Lo propio de cada negocio vive en su perfil:

- MAU: `app/perfiles/mau.py`.
- Crece: `app/perfiles/crece.py`.

El perfil define la marca, las etapas, los servicios, lo que se extrae de la conversación y los avisos urgentes. El perfil de Crece apaga el score de conversión, el cruce con las cuentas de MAU, el reparto por afinidad y la feria PBF.

## Qué está provisional

El perfil de Crece usa ejemplos (marcados `EJEMPLO`) donde falta la información de Crece. Cuando Crece la entregue, se reemplazan en `app/perfiles/crece.py`.

| Pieza | Hoy | Falta de Crece |
|---|---|---|
| Etapas (`ETIQUETAS`, grupo `estado`) | contactado, no responde, reunión agendada, reunión realizada, propuesta, cliente, perdido | Sus etapas y motivos de pérdida. `cliente` y `perdido` son obligatorias. |
| Vendedores | Variable `RESPONSABLES` | Nombres y correos |
| Servicios (`MODULOS`) | contabilidad, planilla, constitución, regularización, declaración anual | Los servicios de la campaña |
| Calificación (`EXTRACT_TOOL`) | RUC, régimen, facturación, trabajadores, comprobantes, quién lleva la contabilidad, atraso, ciudad | Sus preguntas. Cada pregunta nueva va en `EXTRACT_TOOL`, `FEATURE_COLS`, `UPSERT_SQL`, `upsert_args` y, si es una columna nueva, en `COLUMNAS_PROPIAS` |
| Motivos urgentes (`MOTIVOS_URGENTES`) | pide_persona, pide_reunion, lead_prioritario | Qué hace urgente a un lead. Los escribe el flujo n8n en `prioridad_motivo`. |
| Agenda | `CRECE_AGENDA_URL` | El enlace |

Las pruebas `tests/test_perfil_crece.py` comprueban el perfil y tienen que seguir pasando después de cada cambio:

```
python -m pytest tests
```

## Despliegue

Los pasos 1 a 4 se hacen una sola vez.

### 1. La base

Se corre en el Postgres del stack contatech-aegis, como su usuario dueño:

```sql
CREATE ROLE crece LOGIN PASSWORD '<clave>';
CREATE DATABASE crece OWNER crece;
```

El usuario `crece` puede conectarse a la base `n8n`, porque Postgres da CONNECT a todos por defecto. Pero no puede leer sus tablas, porque son del usuario de n8n. La tabla `leads_dataset` de Crece la crea el dashboard al arrancar.

### 2. Chatwoot

En el super admin de Chatwoot:

1. Crear la cuenta de Crece. La cuenta 1 es la de MAU.
2. Crear un usuario administrador en esa cuenta, y en ella su bandeja de WhatsApp.

Sus números van en `.env.crece`:

- `CHATWOOT_ACCOUNT_ID`: el id de la cuenta.
- `CHATWOOT_INBOX_ID`: el id de la bandeja, que sale de su URL
  (`…/accounts/<cuenta>/settings/inboxes/<id>`). No es la 1 aunque sea la primera bandeja de
  la cuenta: los ids de bandeja son de toda la instalación, y la 1 es la de MAU. Si falta, el
  dashboard arranca igual y lo avisa en el log (`[chatwoot] sin leer conversaciones: falta …`).
- `CHATWOOT_API_TOKEN`: el Access Token del administrador.

### 3. Variables

En el checkout de la VM:

1. Copiar `.env.crece.example` a `.env.crece`.
2. Completar los valores. `.env.crece` está en `.gitignore`.

La clave de Anthropic tiene que ser la de Crece, o una cuenta aparte con tope de gasto. Nunca la de MAU, que alimenta el OCR de producción.

### 4. Levantar

Desde el checkout de la VM (`/home/contatech-aegis/Mau-dashboard`):

```
docker compose -p crece-dashboard -f docker-compose.crece.yml up -d --build
docker logs crece-dashboard --tail 20
```

El arranque tiene que decir `perfil crece` y nombrar a los vendedores. El contenedor queda en `127.0.0.1:8001`. Para cambiar el puerto, exportar `CRECE_PUERTO` antes del comando. Se publica con el mismo proxy que el de MAU, en el subdominio que se acuerde con Crece.

El proyecto se llama `crece-dashboard` a propósito. Con el mismo proyecto que el de MAU (`mau-dashboard`), compose tomaría al otro contenedor por huérfano.

### Actualizar

Las dos instancias salen del mismo checkout. Después de un `git pull` se reconstruyen las dos:

- MAU: con su comando de siempre.
- Crece: con el del paso 4.

Una instancia que no se reconstruye sigue con el código viejo.

## El flujo n8n de Crece

Es un flujo aparte del «AI Sales Agent V4» de MAU, sin HubSpot, Telegram ni el router PBF.

Para no pisar a MAU, el flujo de Crece usa sus propias claves:

| Pieza | MAU | Crece |
|---|---|---|
| Memoria del agente | `sales-bot-<tel>` en la base `n8n` | `crece-bot-<tel>`, en la base `crece` |
| Buffer en Redis | `buffer:<tel>`, `last_ts:<tel>` | Con prefijo `crece:` |
| Base de conocimiento en Qdrant | `knowledge_base` | Colección propia. El inyector de MAU vacía `knowledge_base` entera. |
| Chatwoot | `accounts/1` | La cuenta de Crece |
| Leads | `leads_dataset` de la base `n8n` | `leads_dataset` de la base `crece`, con una credencial de Postgres propia |

Publicar un flujo nuevo pide reiniciar n8n (`docker restart n8n`). Eso corta el bot de MAU mientras n8n vuelve a levantar, así que se hace en una hora de poco tráfico.

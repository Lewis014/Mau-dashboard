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
| Alertas del equipo | 2 horas para «sin atender», de 8:00 a 20:00 de lunes a sábado | Su plazo de atención, su horario y quién reparte (recibe los leads sin responsable) |
| Agenda | `CRECE_AGENDA_URL` | El enlace |
| Prompt y base de conocimiento del agente | `n8n/crece/system-prompt.md` y `n8n/crece/kb/` | Cómo se presenta, sus servicios, requisitos y preguntas frecuentes |

Las pruebas `tests/test_perfil_crece.py` comprueban el perfil, y `tests/test_flujo_crece.py` el flujo n8n. Tienen que seguir pasando después de cada cambio:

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

## Alertas del equipo

Además de los urgentes y del aviso técnico, Crece tiene dos alertas por correo que MAU no usa. Las enciende `app/perfiles/crece.py` (`ALERTA_SEGUIMIENTO_VENCIDO` y `ALERTA_SIN_ATENDER_HORAS`), y salen en la campanita del dashboard junto con su regla.

| Alerta | Cuándo salta | Cuándo se manda | A quién |
|---|---|---|---|
| Seguimiento vencido | La fecha del siguiente paso de un lead abierto ya pasó | En la pasada diaria (`SYNC_PLANES_HORA`), una vez por fecha | Al responsable del lead |
| Lead sin atender | El lead lleva `ALERTAS_SIN_ATENDER_HORAS` sin una etapa, una nota ni un siguiente paso del equipo, contadas desde que llegó o desde que se asignó | Cada 5 minutos dentro de `ALERTAS_HORARIO` y `ALERTAS_DIAS`. Lo que vence fuera de horario sale al abrir el siguiente | Al responsable; si no tiene, a `ALERTAS_DUENO_DEFECTO` |

Cómo se comportan:

- **Rastro del equipo.** Cuenta una etapa, una nota o un siguiente paso escrito por una persona. No cuenta el siguiente paso del agente ni tener responsable. Lo que el vendedor conteste directo en Chatwoot no se ve desde el dashboard: para que no salte, el lead necesita al menos su etapa.
- **Un aviso por hecho.** «Sin atender» avisa una vez por lead y por persona: una al dueño por defecto mientras no tiene responsable, y otra a quien lo reciba si tampoco lo atiende. «Seguimiento vencido» avisa una vez por fecha: si el vendedor la mueve y se le vuelve a pasar, avisa otra vez.
- **Sin repetir el mismo lead.** El agente anota «Confirmar la reunión» con la fecha del día en que manda la agenda. Si nadie tocó el lead, eso ya es «sin atender» y no se avisa además como vencido. La excepción es el lead que llegó o se asignó hace más de 7 días y vuelve a escribir: «sin atender» ya no lo mira, así que sale como vencido.
- **Cualquier lead cuenta.** «Sin atender» mira todos los leads que no son de prueba, calificados o no, igual que el reparto.
- **Solo los últimos 7 días.** Encender las alertas en una base con historia no manda todo lo atrasado de golpe.
- **Leads sin responsable.** Sin `ALERTAS_DUENO_DEFECTO` no le llegan a nadie, y es el caso típico del lead sin atender. El dashboard dice cuántos quedan así, y el log de arranque (`[alertas] …`) dice a quién le falta correo.

## El flujo n8n de Crece

Es un flujo aparte del «AI Sales Agent V4» de MAU, sin HubSpot, Telegram, el router PBF ni la búsqueda de soporte de la plataforma. No se edita a mano en n8n: lo arma `n8n/crece/build_flujo.py` a partir del V4 ya construido (`contatech-aegis/AI Sales Agent V4.json`), que lee sin modificarlo. Lo propio de Crece sale de `app/perfiles/crece.py`: el prefijo de la memoria, los motivos urgentes, los servicios, la marca y la agenda.

El script se detiene si el V4 cambió (un nodo nuevo o uno que ya no está) y revisa el resultado antes de escribirlo: que no quede nada de MAU, que todas las conexiones y referencias entre nodos existan y que todo nodo se alcance desde un disparador.

Para no pisar a MAU, el flujo de Crece usa lo suyo:

| Pieza | MAU | Crece |
|---|---|---|
| Flujo en n8n | `AI Sales Agent V4`, id `5F4fSXsXg9mCTH55` | `AI Sales Agent — Crece Group`, otro id; se importa apagado |
| Webhook de Chatwoot | `/webhook/chatwoot-aisales-events_v3` | `/webhook/crece-chatwoot-events` |
| Cuenta y bandeja de Chatwoot | Cuenta 1, bandeja 1 | Las de Crece. El flujo descarta cualquier otra |
| Memoria del agente | `sales-bot-<tel>` en la base `n8n` | `crece-bot-<tel>` en la base `crece` |
| Buffer en Redis | `ws:buffer:<tel>`, `wb:last_ts:<tel>` | Las mismas, con el prefijo `crece:` |
| Base de conocimiento | Colección `knowledge_base`, carpeta `commercial/` de MinIO | Colección `crece_knowledge_base`, carpeta `crece/` del mismo bucket |
| Cargar la base de conocimiento | `/webhook/minio-doc-injector-v2` | `/webhook/crece-minio-doc-injector` |
| Leads | `leads_dataset` de la base `n8n` | `leads_dataset` de la base `crece` |
| Credenciales de Postgres, Chatwoot, Anthropic y OpenAI | Las de MAU | Propias. El script rechaza las de MAU |
| Redis, Qdrant y MinIO | | Compartidas: mismo servidor, otras claves |

El agente usa el mismo modelo que el de MAU (Claude Haiku 4.5). Guarda en `leads_dataset` solo lo que sabe en el turno: contacto, tipo de cliente (en `segmento`, con los mismos valores que el extractor del dashboard), si quedó calificado, el anuncio de origen (UTM), el siguiente paso cuando manda la agenda y el motivo urgente (`prioridad_motivo`). La calificación fina la llena el dashboard al leer la conversación. El aviso urgente sale una vez por motivo: repetirlo en otro turno no manda otro correo.

### Armar e importar

1. **Credenciales en n8n.** Crear cuatro credenciales y anotar sus ids, que salen en la URL de cada una:
   - `Postgres Crece`: host `postgres`, base `crece`, usuario `crece`.
   - `Chatwoot Crece`: Header Auth, con nombre `api_access_token` y como valor el Access Token del administrador de la cuenta de Crece.
   - `Anthropic Crece`: la clave de Crece, o una cuenta aparte con tope de gasto. Nunca la de MAU.
   - `OpenAI Crece`: para los embeddings de la base de conocimiento. El dashboard no la usa, pero el agente sí.
2. **Armar el flujo**, desde la raíz del repo, con `contatech-aegis` al lado:

   ```
   python n8n/crece/build_flujo.py --bandeja <id> --cred-postgres <id> --cred-chatwoot <id> \
       --cred-anthropic <id> --cred-openai <id> [--cuenta 2] [--agenda <enlace>]
   ```

   Escribe `n8n/crece/salida/AI Sales Agent Crece.json` y la base de conocimiento en `n8n/crece/salida/kb/`. La carpeta `salida/` no se versiona. Sin argumentos arma un borrador marcado `(BORRADOR)`: sirve para revisarlo, pero sin la bandeja el flujo corta cada mensaje con un error.
3. **Base de conocimiento.** Subir los archivos de `salida/kb/` a MinIO, bucket `knowledge-base`, carpeta `crece/`.
4. **Importar.** En n8n, crear un flujo nuevo e importar el JSON con «Import from File». Nunca importarlo sobre el V4. El flujo entra apagado y con el nombre `AI Sales Agent — Crece Group`.
5. **Webhook de Chatwoot.** En la cuenta de Crece, en Settings → Integrations → Webhooks, agregar la URL de n8n con la ruta `/webhook/crece-chatwoot-events` y el evento «Message created». El webhook de MAU queda en la cuenta 1, como está.
6. **Encender y cargar la base de conocimiento.** El dashboard de Crece tiene que haber arrancado al menos una vez antes: es el que crea la tabla `leads_dataset` en la base `crece`. Sin ella, el guardado del lead falla y la ejecución queda en error, aunque el cliente igual recibe la respuesta. Encender el flujo y llamar una vez a `/webhook/crece-minio-doc-injector` (GET). La primera carga crea la colección. Después se recarga sola cada medianoche.
7. **Probar** con un número de prueba (`TEST_LEADS` en `.env.crece`) antes de prender los anuncios.

Publicar o encender un flujo en esta instalación pide reiniciar n8n (`docker restart n8n`). Eso corta el bot de MAU mientras n8n vuelve a levantar, así que se hace en una hora de poco tráfico.

### Cuando cambia el V4

El flujo de Crece hereda los arreglos del V4 al volver a armarlo. Si el script se detiene porque el V4 tiene un nodo nuevo, hay que decidir si va a Crece (`SE_QUEDAN`) o no (`SE_VAN`) en `n8n/crece/build_flujo.py`, volver a armar y volver a importar.

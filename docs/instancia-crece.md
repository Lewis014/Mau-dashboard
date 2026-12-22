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
| Seguimiento automático (`SEGUIMIENTO_*`) | 2 textos de ejemplo, tras 3 horas sin respuesta, de 8:00 a 21:00 todos los días | Sus textos, cuánto esperar y en qué horario |
| Prompt y base de conocimiento del agente | `n8n/crece/system-prompt.md` y `n8n/crece/kb/` | Cómo se presenta, sus servicios, requisitos y preguntas frecuentes |

Las pruebas `tests/test_perfil_crece.py` comprueban el perfil, y `tests/test_flujo_crece.py` y `tests/test_seguimiento_crece.py` los flujos n8n. Tienen que seguir pasando después de cada cambio:

```
python -m pytest tests
```

## Despliegue

Los pasos 0 a 4 se hacen una sola vez.

### 0. El código

Crece sale de su propio checkout en la VM, `/home/contatech-aegis/Mau-dashboard-crece`: un `git worktree` del mismo repositorio, en la rama `feat/perfil-crece` mientras no esté en main. Así el checkout de MAU (`/home/contatech-aegis/Mau-dashboard`) no cambia, y cada instancia se actualiza por su lado.

```
sudo -u contatech-aegis git -C /home/contatech-aegis/Mau-dashboard fetch origin
sudo -u contatech-aegis git -C /home/contatech-aegis/Mau-dashboard worktree add /home/contatech-aegis/Mau-dashboard-crece feat/perfil-crece
```

### 1. La base

Como `contatech-aegis`, que está en el grupo `docker` y no necesita `sudo`, desde el checkout de Crece. Crea el rol y la base en el Postgres del stack, con una clave al azar que va directo a `DB_PASSWORD` de `.env.crece`, sin mostrarse ni quedar en el historial:

```
cd /home/contatech-aegis/Mau-dashboard-crece
cp -n .env.crece.example .env.crece && chmod 600 .env.crece
PW=$(openssl rand -hex 24)
docker exec -i postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1' <<SQL
CREATE ROLE crece LOGIN PASSWORD '$PW';
CREATE DATABASE crece OWNER crece;
SQL
sed -i "s/^DB_PASSWORD=.*/DB_PASSWORD=$PW/" .env.crece
unset PW
```

No escribirlo a mano dentro de `psql` con `\password`: si se pegan varias líneas juntas, `\password` se queda con la siguiente como argumentos y la base no se crea. La misma clave va después en la credencial `Postgres Crece` de n8n (`grep ^DB_PASSWORD .env.crece`).

El usuario `crece` puede conectarse a la base `n8n`, porque Postgres da CONNECT a todos por defecto. Pero no puede leer sus tablas, porque son del usuario de n8n. La tabla `leads_dataset` de Crece la crea el dashboard al arrancar.

### 2. Chatwoot

En el super admin de Chatwoot:

1. Crear la cuenta de Crece. Su id lo pone Chatwoot y no hay que suponerlo: la instalación ya tiene otras cuentas que no son de Crece, y la 1 es la de MAU. Sale en la URL de la cuenta (`…/app/accounts/<id>/…`).
2. Crear un usuario administrador solo de esa cuenta, y en ella su bandeja de WhatsApp. Que sea un usuario propio y no el de MAU: su Access Token es el que usan el dashboard y el flujo, y con el usuario de MAU ese token también abriría la cuenta 1.

Sus números van en `.env.crece`:

- `CHATWOOT_ACCOUNT_ID`: el id de la cuenta.
- `CHATWOOT_INBOX_ID`: el id de la bandeja, que sale de su URL
  (`…/accounts/<cuenta>/settings/inboxes/<id>`). No es la 1 aunque sea la primera bandeja de
  la cuenta: los ids de bandeja son de toda la instalación, y la 1 es la de MAU. Si falta, el
  dashboard arranca igual y lo avisa en el log (`[chatwoot] sin leer conversaciones: falta …`).
- `CHATWOOT_API_TOKEN`: el Access Token del administrador.

### 3. Variables

En el checkout de Crece en la VM (`/home/contatech-aegis/Mau-dashboard-crece`):

1. El paso 1 ya creó `.env.crece` (solo para su dueño, con `DB_PASSWORD`). `SECRET_KEY` sale de `openssl rand -hex 32`:
   `sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(openssl rand -hex 32)/" .env.crece`.
2. Completar los demás valores. `.env.crece` está en `.gitignore`.

La clave de Anthropic tiene que ser la de Crece, o una cuenta aparte con tope de gasto. Nunca la de MAU, que alimenta el OCR de producción.

### 4. Levantar

Como `contatech-aegis`, desde el checkout de Crece:

```
docker compose -p crece-dashboard -f docker-compose.crece.yml up -d --build
docker logs crece-dashboard --tail 20
```

Como `soporte01`, con `sudo` y `--project-directory`, porque no puede entrar a la carpeta de contatech-aegis:

```
D=/home/contatech-aegis/Mau-dashboard-crece
sudo docker compose -p crece-dashboard --project-directory $D -f $D/docker-compose.crece.yml up -d --build
```

El arranque tiene que decir `perfil crece` y nombrar a los vendedores. El contenedor queda en `127.0.0.1:8001`, con un tope de 384 MB (`mem_limit`): la VM anda justa de memoria, y así un problema del de Crece no se lleva al bot de MAU. Para cambiar el puerto, exportar `CRECE_PUERTO` antes del comando. Se publica con el mismo proxy que el de MAU, en el subdominio que se acuerde con Crece.

El proyecto se llama `crece-dashboard` a propósito. Con el mismo proyecto que el de MAU (`mau-dashboard`), compose tomaría al otro contenedor por huérfano.

### Respaldo

El contenedor `db_backup` respalda las bases `n8n` y `chatwoot` (sus variables `DB01_*` y `DB02_*`), no la de Crece. Antes de salir en vivo se le agrega `crece` como `DB03_*` en el compose de contatech-aegis.

### Actualizar

Cada instancia sale de su checkout y se actualiza por su lado:

- MAU: `git pull` en `/home/contatech-aegis/Mau-dashboard` y su comando de siempre.
- Crece: `sudo -u contatech-aegis git -C /home/contatech-aegis/Mau-dashboard-crece pull` y el comando del paso 4.

Una instancia que no se reconstruye sigue con el código viejo.

Cuando la rama pase a main, el checkout de Crece no puede tomar la rama main, porque ya la tiene el de MAU. Se deja en `origin/main` sin rama (`git -C … fetch` y `git -C … checkout --detach origin/main`, también para actualizar), o se borra con `git worktree remove` y Crece pasa al checkout de MAU, llevando su `.env.crece`.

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
| Seguimiento automático | `Re-engagement Follow-up`, id `Uzco0C1N0v44mctx` | `Seguimiento por WhatsApp — Crece Group`, otro id; se importa apagado |
| Webhook de Chatwoot | `/webhook/chatwoot-aisales-events_v3` | `/webhook/crece-chatwoot-events` |
| Cuenta y bandeja de Chatwoot | Cuenta 1, bandeja 1 | Las de Crece. El flujo descarta cualquier otra |
| Memoria del agente | `sales-bot-<tel>` en la base `n8n` | `crece-bot-<tel>` en la base `crece` |
| Buffer en Redis | `ws:buffer:<tel>`, `wb:last_ts:<tel>` | Las mismas, con el prefijo `crece:` |
| Base de conocimiento | Búsqueda en Qdrant (colección `knowledge_base`, cargada desde MinIO con embeddings de OpenAI) | Dentro del prompt del agente, desde `n8n/crece/kb/`. Sin Qdrant, MinIO ni OpenAI |
| Leads | `leads_dataset` de la base `n8n` | `leads_dataset` de la base `crece` |
| Credenciales de Postgres, Chatwoot y Anthropic | Las de MAU | Propias. El script rechaza las de MAU |
| Redis | | Compartido: mismo servidor, otras claves |

La base de conocimiento de Crece es corta, así que va entera en el prompt, en la sección «INFORMACIÓN DE Crece Group», en vez de buscarse en Qdrant como la de MAU. Así el agente no necesita herramientas ni una clave de OpenAI, y no hace una segunda llamada al modelo para buscar. A cambio, el prompt se manda en cada turno: el script corta si `n8n/crece/kb/` pasa de 30.000 caracteres (`TOPE_KB`, unos 8.000 tokens). Cambiar la base es como cambiar el prompt: volver a armar e importar el flujo.

El agente usa Claude Haiku 5.5 (`MODELO_AGENTE` en el script; el de MAU sigue en Haiku 4.5), sin temperatura ni thinking en sus opciones: ese modelo las rechaza, y el script lo revisa. El extractor del dashboard usa el mismo modelo, con `EXTRACT_MODEL` en `.env.crece`; sin esa línea usa Sonnet 4.6. Guarda en `leads_dataset` solo lo que sabe en el turno: contacto, tipo de cliente (en `segmento`, con los mismos valores que el extractor del dashboard), si quedó calificado, de dónde llegó (`fuente_anuncio`), el siguiente paso cuando manda la agenda, el motivo urgente (`prioridad_motivo`), la hora del mensaje (`ultimo_mensaje_lead_at`) y si el cliente pidió que no le escriban (`opt_out`). La calificación fina la llena el dashboard al leer la conversación. El aviso urgente sale una vez por motivo: repetirlo en otro turno no manda otro correo.

### El origen del lead

El flujo anota de dónde llegó el lead en `fuente_anuncio`: Anuncio, Web, Facebook o Instagram (`ORIGENES` en `app/perfiles/crece.py`). El dashboard lo cuenta en el resumen y lo muestra en la ficha, en el filtro «Origen» y en el Excel.

- **Anuncio.** Se reconoce por los datos que Meta manda con el primer mensaje y que Chatwoot 4.18 guarda en el mensaje (`content_attributes.referral`), aunque el cliente cambie el texto. El título y el id del anuncio van en `utm_campaign`. Una publicación sin pauta con botón de WhatsApp cuenta como Facebook o Instagram.
- **Web, Facebook e Instagram.** Se reconocen por el texto precargado de su enlace, que es distinto en cada sitio. No importan las tildes, las mayúsculas ni los signos, y el cliente puede agregar algo antes o después. Si lo borra, el lead queda «Sin identificar».
- **El primero manda.** Si el lead vuelve a entrar por otro lado, conserva el origen con que se le reconoció.
- **Solo lo anota el agente.** Si una persona ya tiene asignada la conversación, o si el agente falla en ese turno, el origen de ese mensaje no se guarda.

Los enlaces para publicar salen del mismo script: `python n8n/crece/build_flujo.py --numero 51XXXXXXXXX`. Si se cambia un texto, hay que volver a armar e importar el flujo y cambiar también el enlace publicado.

### El seguimiento automático

Un segundo flujo, `Seguimiento por WhatsApp — Crece Group`, le escribe al lead que dejó de responder mientras la ventana de 24 horas de WhatsApp sigue abierta. Lo arma el mismo script, a partir del «Re-engagement Follow-up» de MAU (`contatech-aegis/Re-engagement Follow-up.json`), que también lee sin modificar. Los textos, la espera y el horario están en `app/perfiles/crece.py` (`SEGUIMIENTO_MENSAJES`, `SEGUIMIENTO_ESPERA_HORAS` y `SEGUIMIENTO_HORARIO`).

Corre cada 20 minutos dentro del horario:

- **A quién.** A los leads que llevan `SEGUIMIENTO_ESPERA_HORAS` sin escribir, contadas desde su último mensaje o desde el seguimiento anterior, y cuyo último mensaje tiene menos de 22 horas. Esa hora la anota el agente en cada turno.
- **Qué.** El siguiente texto de la lista, uno por vez. Un lead recibe como mucho los textos de la lista, aunque responda y se vuelva a enfriar.
- **A quién no.** Al lead calificado o de prueba, al que pidió una persona o una reunión o es prioritario (`prioridad_motivo`), y al que pidió que no le escriban o dijo que no le interesa. El agente marca esto último con `no_contactar`, y el dashboard lo muestra como «No escribir». Tampoco al lead que ya tiene rastro del equipo (la misma regla de «Lead sin atender»), ni al que tiene una persona asignada en Chatwoot.
- **Sin interrumpir.** Si alguien escribió en la conversación en las últimas `SEGUIMIENTO_ESPERA_HORAS`, por ejemplo un vendedor desde Chatwoot sin asignársela, espera.
- **Una sola vez.** Marca el paso antes de mandar el mensaje: si dos corridas se cruzan o Chatwoot falla, el cliente no recibe el mismo texto dos veces. A cambio, un envío que falla no se reintenta.
- **Fuera de la cola.** El lead que no se puede seguir sale de la cola hasta que vuelva a escribir: sin conversación abierta, con una persona asignada en Chatwoot, fuera de ventana según Chatwoot, o porque Meta rechazó un envío con la ventana ya cerrada (error 131047). Si se quedara, ocuparía uno de los 25 lugares de cada corrida durante horas. Lo único que se vuelve a mirar en la corrida siguiente es que alguien haya escrito hace poco.

Los textos no llevan el enlace de la agenda: si el cliente dice que sí, el agente se lo manda, y así queda el siguiente paso «Confirmar la reunión». El seguimiento no queda en la memoria del agente, así que el agente lo recibe en el contexto del lead cuando el cliente responde.

### Armar e importar

1. **Credenciales en n8n.** Crear tres credenciales y anotar sus ids, que salen en la URL de cada una:
   - `Postgres Crece`: host `postgres`, base `crece`, usuario `crece`.
   - `Chatwoot Crece`: Header Auth, con nombre `api_access_token` y como valor el Access Token del administrador de la cuenta de Crece.
   - `Anthropic Crece`: la clave de Crece, o una cuenta aparte con tope de gasto. Nunca la de MAU.
2. **Armar el flujo**, desde la raíz del repo, con `contatech-aegis` al lado:

   ```
   python n8n/crece/build_flujo.py --cuenta <id> --bandeja <id> --cred-postgres <id> \
       --cred-chatwoot <id> --cred-anthropic <id> [--agenda <enlace>] [--numero <número>]
   ```

   Escribe los dos flujos, `n8n/crece/salida/AI Sales Agent Crece.json` y `n8n/crece/salida/Seguimiento Crece.json`, con la base de conocimiento de `n8n/crece/kb/` dentro del prompt del agente. La carpeta `salida/` no se versiona. Sin argumentos arma borradores marcados `(BORRADOR)`: sirven para revisarlos, pero sin la cuenta o la bandeja los dos flujos cortan con un error. La cuenta no tiene valor por defecto.
3. **Importar.** En n8n, crear un flujo nuevo por cada JSON e importarlo con «Import from File». Nunca importarlos sobre los de MAU. Entran apagados, con los nombres `AI Sales Agent — Crece Group` y `Seguimiento por WhatsApp — Crece Group`.
4. **Webhook de Chatwoot.** En la cuenta de Crece, en Settings → Integrations → Webhooks, agregar la URL de n8n con la ruta `/webhook/crece-chatwoot-events` y el evento «Message created». El webhook de MAU queda en la cuenta 1, como está.
5. **Encender.** El dashboard de Crece, en esta versión, tiene que haber arrancado al menos una vez antes: es el que crea la tabla `leads_dataset` en la base `crece` y sus columnas, también las del seguimiento. Sin ellas, el guardado del lead falla y la ejecución queda en error, aunque el cliente igual recibe la respuesta. Encender el flujo del agente.
6. **Probar** con un número de prueba (`TEST_LEADS` en `.env.crece`) antes de prender los anuncios.
7. **Encender el seguimiento** después de probar el agente. A los números de `TEST_LEADS` no les escribe: para probarlo hace falta un número del equipo que no esté en esa lista.

Publicar o encender un flujo en esta instalación pide reiniciar n8n (`docker restart n8n`). Eso corta el bot de MAU mientras n8n vuelve a levantar, así que se hace en una hora de poco tráfico, con los dos flujos de Crece en el mismo reinicio.

### Cuando cambia el V4

El flujo de Crece hereda los arreglos del V4 al volver a armarlo. Si el script se detiene porque el V4 tiene un nodo nuevo, hay que decidir si va a Crece (`SE_QUEDAN`) o no (`SE_VAN`) en `n8n/crece/build_flujo.py`, volver a armar y volver a importar.

Con el seguimiento pasa lo mismo: si el «Re-engagement Follow-up» de MAU cambia de nodos o de conexiones, el script se detiene y hay que revisar `construir_seguimiento` en el mismo archivo.

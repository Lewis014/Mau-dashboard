// 'Build Follow-up' del seguimiento de Crece (n8n/crece/build_flujo.py). Decide si a este lead se
// le manda el siguiente mensaje y por cual conversacion.
//
// MODO: Run Once for Each Item. `$json` es la respuesta de 'Chatwoot — Get Conversations' para un
// lead y `$('Find Cold Leads').item` es ese mismo lead: n8n sigue el par de cada item. Por eso
// entre 'Find Cold Leads' y este nodo no puede ir nada que junte o reordene items.

// Los textos, uno por paso (SEGUIMIENTO_MENSAJES de app/perfiles/crece.py). La consulta de
// 'Find Cold Leads' corta en esta misma cantidad: los dos salen de la misma lista.
const MENSAJES = [];
// La bandeja de WhatsApp de Crece en Chatwoot (--bandeja). Chatwoot numera las bandejas en toda
// la instalacion, asi que la 1 no es la de Crece.
const BANDEJA = null;
// Horas sin que nadie escriba en la conversacion (SEGUIMIENTO_ESPERA_HORAS).
const ESPERA_HORAS = 3;
if (!BANDEJA) throw new Error('Falta la bandeja de Crece: armar el flujo con build_flujo.py --bandeja');

const lead = $('Find Cold Leads').item.json;
const conversaciones = Array.isArray(($json || {}).payload) ? $json.payload : [];
const paso = Number(lead.followup_step) || 0;
const content = MENSAJES[paso] || '';

// El error que Meta devuelve por el webhook de estado y que Chatwoot guarda en
// content_attributes.external_error del ultimo mensaje. Llega como objeto o como texto JSON.
function errorExterno(msg) {
  if (!msg) return '';
  let attrs = msg.content_attributes;
  if (typeof attrs === 'string') {
    try { attrs = JSON.parse(attrs); } catch (e) { return ''; }
  }
  return String((attrs || {}).external_error || '');
}

// 131047: Meta rechazo el ultimo envio porque pasaron mas de 24 h desde el ultimo mensaje real del
// cliente. El rechazo llega despues (Meta acepta la llamada y avisa por webhook), asi que solo se
// ve en el intento siguiente. can_reply no lo cubre: Chatwoot lo calcula con la hora en que recibio
// el mensaje, no con la de Meta. /contacts/:id/conversations trae en `messages` solo el ultimo.
function ventanaCerradaEnMeta(conv) {
  return errorExterno((conv.messages || [])[0]).includes('131047');
}

// Lo ultimo que se escribio en la conversacion: el cliente, el agente o un vendedor que le contesta
// desde Chatwoot sin asignarsela. Chatwoot da segundos; si no viene, no frena el envio.
function ultimaActividad(conv) {
  const ultimo = (conv.messages || [])[0] || {};
  return Math.max(Number(conv.last_activity_at) || 0, Number(ultimo.created_at) || 0) * 1000;
}

// Por etapas, para poder decir por que se descarta. `can_reply !== false` y no `=== true`: el
// endpoint no siempre trae el campo, y con `=== true` se descartarian todos en silencio.
const abiertas     = conversaciones.filter(c => c.status === 'open' && Number(c.inbox_id) === BANDEJA);
const respondibles = abiertas.filter(c => c.can_reply !== false);
// Con una persona asignada en Chatwoot la conversacion es del equipo: el bot no se mete.
const sinAgente    = respondibles.filter(c => !(c.meta && c.meta.assignee && c.meta.assignee.id));
const enVentana    = sinAgente.filter(c => !ventanaCerradaEnMeta(c));
const quietas      = enVentana.filter(c => Date.now() - ultimaActividad(c) >= ESPERA_HORAS * 3600e3);

const conv = quietas[0] || null;
const conversationId = conv ? conv.id : null;
const send = !!conversationId && paso < MENSAJES.length;

// Habia una conversacion apta y solo la descarto el 131047. Con la ventana cerrada solo se le puede
// escribir con plantilla.
const windowClosed = sinAgente.length > 0 && enVentana.length === 0;
// Lo que no se arregla solo en la proxima corrida saca al lead de la cola hasta que vuelva a escribir
// ('Mark Window Closed'): sin conversacion abierta, fuera de ventana, con una persona asignada o con
// el 131047. Si se quedara, ocuparia uno de los 25 lugares de 'Find Cold Leads' hasta por 22 h, y
// con 25 asi no le llegaria nada a nadie. Lo unico pasajero es que alguien haya escrito hace poco.
const sacarDeLaCola = enVentana.length === 0;

let reason = 'ok';
if (conversaciones.length === 0)      reason = 'el contacto no tiene conversaciones';
else if (abiertas.length === 0)       reason = 'ninguna conversacion abierta en la bandeja ' + BANDEJA;
else if (respondibles.length === 0)   reason = 'fuera de la ventana de 24 h (can_reply=false)';
else if (sinAgente.length === 0)      reason = 'tiene una persona asignada en Chatwoot';
else if (windowClosed)                reason = 'ventana cerrada en Meta (131047 en el ultimo envio)';
else if (quietas.length === 0)        reason = `alguien escribio hace menos de ${ESPERA_HORAS} h`;
else if (paso >= MENSAJES.length)     reason = 'ya se mandaron todos los mensajes';

return { json: {
  leadId: lead.lead_id,
  conversationId,
  content,
  step: paso,
  nextStep: paso + 1,
  send,
  windowClosed,
  sacarDeLaCola,
  reason,
  convCount: conversaciones.length
} };

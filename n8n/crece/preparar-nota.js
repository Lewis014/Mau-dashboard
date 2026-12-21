// 'Chatwoot — Preparar Nota' del flujo de Crece (n8n/crece/build_flujo.py). Arma la nota privada
// que deja en la conversacion de Chatwoot el lead que queda calificado; la manda el nodo
// siguiente con la credencial de Chatwoot de Crece.
//
// El lead se lee de 'Parse Agent Output' por nombre: la entrada de este nodo es la salida de los
// nodos de Redis, no el lead.

const TITULO = '';
const SERVICIOS = {};
const MOTIVOS = {};

const lead = $('Parse Agent Output').first().json;
const conversationId = $('Chatwoot — Process Contact').first().json.conversationId;
if (lead.qualified !== true || !conversationId) return [];

// Una sola nota por conversacion: despues de mandarla, 'Chatwoot — Marcar Nota' guarda
// nota_lead_calificado en sus atributos, y 'Chatwoot — Get Conversations' los trae en cada turno.
let conv = null;
try {
  const convs = $('Chatwoot — Get Conversations').first().json.payload || [];
  conv = convs.find(c => String(c.id) === String(conversationId)) || null;
} catch (e) {}
// Sin la conversacion no se sabe si ya tiene nota: mejor ninguna que una en cada turno.
if (!conv || (conv.custom_attributes || {}).nota_lead_calificado) return [];

const lleno = v => v !== undefined && v !== null && String(v).trim() !== '';
const servicios = String(lead.interest || '').split(',').map(s => s.trim()).filter(Boolean)
  .map(s => SERVICIOS[s] || s).join(', ');
const filas = [
  ['👤 Contacto', lead.contact_name || lead.wa_display_name],
  ['📱 WhatsApp', /^\d+$/.test(String(lead.phone || '')) ? `+${lead.phone}` : ''],
  ['📧 Correo', lead.email],
  ['🏢 Empresa', lead.company_name],
  ['🆔 RUC', lead.tax_id],
  ['🏭 Rubro', lead.industry],
  ['👥 Tipo de cliente', lead.tipo_lead],
  ['💡 Servicios', servicios],
  ['➡️ Siguiente acción', lead.siguiente_accion],
  ['🚨 Aviso', MOTIVOS[lead.urgente] || ''],
].filter(([, v]) => lleno(v)).map(([k, v]) => `${k}: ${String(v).trim()}`);

// Hora de Lima (UTC-5, sin horario de verano) para la marca.
const marca = new Date(Date.now() - 5 * 3600e3).toISOString().slice(0, 16).replace('T', ' ');
return [{ json: { conversationId, marca, content: [TITULO, '', ...filas].join('\n') } }];

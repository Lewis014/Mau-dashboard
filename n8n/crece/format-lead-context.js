// 'Format Lead Context' del flujo de Crece (n8n/crece/build_flujo.py). Antepone al mensaje del
// cliente lo que ya se sabe de el, para que el agente no vuelva a preguntarlo. La fila es la de
// 'Leads Dataset — Read Current' (base crece): los datos de calificacion los llena el dashboard
// al leer la conversacion; los de contacto, el propio agente en turnos anteriores.

// Nombres de los servicios y de los avisos (app/perfiles/crece.py).
const SERVICIOS = {};
const MOTIVOS = {};
// Los textos del seguimiento automatico (SEGUIMIENTO_MENSAJES), en el orden en que se mandan.
const SEGUIMIENTO = [];

const lead = $('Leads Dataset — Read Current').first().json || {};
const messageText = $('Debounce Message').first().json.messageText;

const val = (v) => (v !== undefined && v !== null && String(v).trim()) ? String(v).trim() : null;
const servicios = Array.isArray(lead.modulos_interes) && lead.modulos_interes.length
  ? lead.modulos_interes.map(s => SERVICIOS[s] || s).join(', ')
  : null;
// Un aviso al equipo de los ultimos 2 dias: el agente no lo repite ni lo vuelve a prometer.
const avisoReciente = lead.prioridad === 'urgente' && lead.prioridad_at
  && (Date.now() - new Date(lead.prioridad_at).getTime()) < 2 * 24 * 3600e3;
// Lo ultimo que le llego antes de este mensaje fue un seguimiento automatico (flujo «Seguimiento»).
// Ese mensaje sale por Chatwoot y no queda en la memoria del agente: sin esto, el «sí» del cliente
// se leeria como respuesta a la ultima pregunta del agente. La fila es la de antes de este turno,
// asi que ultimo_mensaje_lead_at es el mensaje anterior del cliente.
const pasoSeguimiento = Number(lead.followup_step) || 0;
const seguimientoUltimo = pasoSeguimiento > 0 && lead.followup_sent_at
  && (!lead.ultimo_mensaje_lead_at || new Date(lead.followup_sent_at) > new Date(lead.ultimo_mensaje_lead_at))
  ? (SEGUIMIENTO[pasoSeguimiento - 1] || null) : null;

const fields = [
  ['Nombre',                     val(lead.contact_name)],
  ['Empresa',                    val(lead.company_name)],
  ['RUC',                        val(lead.tax_id)],
  ['Correo',                     val(lead.email)],
  ['Rubro',                      val(lead.industry)],
  ['Tipo de cliente',            val(lead.segmento)],
  ['Régimen',                    val(lead.regimen)],
  ['Trabajadores',               val(lead.trabajadores)],
  ['Comprobantes al mes',        val(lead.comprobantes_mes)],
  ['Ciudad',                     val(lead.ciudad)],
  ['Quién lleva su contabilidad', val(lead.quien_lleva)],
  ['Atraso',                     val(lead.meses_atrasado)],
  ['Servicios de interés',       servicios],
  ['Ya se avisó al equipo',      avisoReciente ? (MOTIVOS[lead.prioridad_motivo] || val(lead.prioridad_motivo)) : null],
  ['Último mensaje que le enviamos (seguimiento automático)', seguimientoUltimo ? `«${seguimientoUltimo}»` : null],
].filter(([, v]) => v !== null);

let context = '';
if (fields.length) {
  const lines = fields.map(([k, v]) => `${k}: ${v}`).join('\n');
  context = '[MEMORIA DEL CLIENTE — USO INTERNO, NO MENCIONAR]\n' + lines + '\n[FIN MEMORIA]\n\n';
}

return [{ json: { text: context + messageText } }];

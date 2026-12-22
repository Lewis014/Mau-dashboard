// 'Parse Agent Output' del flujo de Crece (n8n/crece/build_flujo.py). Separa la respuesta para el
// cliente del JSON de seguimiento que el agente pone al final, y arma lo que guardan
// 'Leads Dataset — Upsert' y la nota de Chatwoot. Lo de arriba (limpiarParaWhatsapp) viene de
// n8n/crece/limpiar-whatsapp.js.

// Los motivos que el dashboard reconoce (MOTIVOS_URGENTES de app/perfiles/crece.py). Cualquier otro
// valor se descarta: un motivo que el dashboard no conoce mandaria un correo sin explicacion.
const MOTIVOS_URGENTES = [];
// Los tipos de cliente que guarda el dashboard en segmento (enum de EXTRACT_TOOL en
// app/perfiles/crece.py): el extractor del dashboard escribe la misma columna con los mismos valores.
const TIPOS_CLIENTE = [];
// Enlace de la agenda de Crece. Vacio = no hay agenda y el siguiente paso no se marca solo.
const AGENDA_URL = '';

const texto = (v) => (v === undefined || v === null) ? '' : String(v).trim();
const outputItems = [];

for (const item of $input.all()) {
  const agentResponse = String(item.json.output ?? '');
  const identity = $('Debounce Message').first().json;

  let leadData       = null;
  let handOffMessage = agentResponse;

  // El JSON va SIEMPRE al final del mensaje (ver el prompt). Anclado al final y sin llaves
  // anidadas: un regex goloso tomaria desde la primera "{" y borraria texto de la conversacion.
  const jsonMatch = agentResponse.match(/(\{[^{}]*\})\s*`{0,3}\s*$/);
  if (jsonMatch) {
    const withoutJson = agentResponse.slice(0, jsonMatch.index).replace(/```json|```/gi, '').trim();
    try {
      leadData = JSON.parse(jsonMatch[1]);
    } catch (e) {
      // JSON malformado: igual se recorta para no mandarselo al cliente por WhatsApp.
      console.error('JSON del agente mal formado:', e.message);
    }
    handOffMessage = withoutJson;
  }

  handOffMessage = limpiarParaWhatsapp(handOffMessage).trim();

  // Si el modelo respondio solo con el JSON no queda nada que enviar: Chatwoot crearia un
  // mensaje vacio que WhatsApp rechaza. 'Has Reply?' corta ese envio.
  const hasReply = handOffMessage.length > 0;
  if (!hasReply) console.warn('El agente devolvio solo el JSON, sin texto para el cliente.');

  const d = leadData || {};
  const urgente = MOTIVOS_URGENTES.includes(texto(d.urgente)) ? texto(d.urgente) : '';
  if (texto(d.urgente) && !urgente) console.warn('Motivo urgente desconocido, se descarta:', texto(d.urgente));
  const segmento = TIPOS_CLIENTE.includes(texto(d.tipo_cliente)) ? texto(d.tipo_cliente) : '';

  outputItems.push({
    json: {
      qualified:        d.qualified === true || d.qualified === 'true',
      contact_name:     texto(d.contact_name),
      email:            texto(d.email),
      company_name:     texto(d.company_name),
      tax_id:           texto(d.tax_id),
      industry:         texto(d.industry),
      segmento,
      interest:         texto(d.interest),
      siguiente_accion: texto(d.siguiente_accion),
      urgente,
      // Pidio que no le escriban o dijo que no le interesa: el seguimiento automatico no le escribe
      // mas (opt_out; el upsert nunca lo vuelve a false).
      noContactar:      d.no_contactar === true || d.no_contactar === 'true',
      phone:            identity.phoneNumber,
      wa_display_name:  identity.waDisplayName,
      // De donde llego (n8n/crece/origen.js). Vacio = no se reconocio.
      fuente:           identity.fuente || '',
      anuncio:          identity.anuncio || '',
      handOffText:      handOffMessage,
      hasReply,
      // Se mando el enlace de la agenda: el upsert deja el siguiente paso para el equipo.
      siguientePaso:    AGENDA_URL && hasReply && handOffMessage.includes(AGENDA_URL) ? 'Confirmar la reunión (se le envió la agenda)' : ''
    }
  });
}

return outputItems;

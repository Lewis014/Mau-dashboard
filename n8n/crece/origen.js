// Origen del lead (n8n/crece/build_flujo.py lo pone al principio de 'Message Extractor'). Se mira
// mensaje por mensaje; 'Debounce Message' se queda con el primero que lo trae.

// Los de app/perfiles/crece.py (ORIGENES): [{nombre, texto}], con el texto ya normalizado.
const ORIGENES = [];
const ORIGEN_ANUNCIO = '';

// Sin tildes, mayusculas ni signos: el cliente a veces agrega o borra una coma. build_flujo.py
// (normalizar) hace lo mismo con los textos de los enlaces.
const normalizar = (t) => String(t || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '')
  .toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

// {fuente, anuncio}. Vacios si no se reconoce: el dashboard lo cuenta como «Sin identificar».
function origenDelMensaje(body) {
  // Lo que Meta manda en el primer mensaje de un anuncio (Chatwoot 4.18: content_attributes).
  const ref = (body.content_attributes || {}).referral;
  if (ref && (ref.source_id || ref.source_url || ref.ctwa_clid)) {
    if (ref.source_type === 'post') {
      // Una publicacion sin pauta con boton de WhatsApp: es la red, no un anuncio.
      const red = /instagram/i.test(ref.source_url || '') ? 'Instagram' : 'Facebook';
      if (ORIGENES.some(o => o.nombre === red)) return { fuente: red, anuncio: '' };
    }
    const titulo = String(ref.headline || '').trim().slice(0, 120);
    const id = ref.source_id ? String(ref.source_id) : '';
    return { fuente: ORIGEN_ANUNCIO, anuncio: titulo && id ? `${titulo} (${id})` : (titulo || id) };
  }
  const texto = ` ${normalizar(body.content)} `;
  const enlace = ORIGENES.find(o => o.texto && texto.includes(` ${o.texto} `));
  return { fuente: enlace ? enlace.nombre : '', anuncio: '' };
}


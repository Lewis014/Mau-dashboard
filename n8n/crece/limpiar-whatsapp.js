// Se antepone al codigo de 'Parse Agent Output' (n8n/crece/build_flujo.py), justo antes de mandar
// el texto a Chatwoot.
//
// El prompt prohibe el markdown y el voseo, pero el modelo se escapa igual. Corregirlo aqui es
// determinista y no depende de que el modelo obedezca. Es la parte de formato del limpiador del
// V4, sin su lista de palabras prohibidas: esa reescribe SUNAFIL y «conciliacion», que un estudio
// contable si dice.
function limpiarParaWhatsapp(texto) {
  let s = String(texto || '');
  // WhatsApp marca la negrita con UN asterisco: "**x**" se ve con asteriscos de sobra.
  s = s.replace(/\*\*([^*\n]+?)\*\*/g, '*$1*');
  // Titulos de markdown ("## Precios"): en WhatsApp salen con los numerales.
  s = s.replace(/^#{1,6}\s+/gm, '');
  // Separadores ("---", "***", "═══") y tablas de markdown: en WhatsApp salen tal cual.
  s = s.replace(/^[ \t]*([-*_═=][ \t]*){3,}$/gm, '');
  s = s.replace(/^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)+\|?[ \t]*(\n|$)/gm, '');
  s = s.replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, (m, celdas) => celdas.split('|').map(c => c.trim()).filter(Boolean).join(' · '));
  s = s.replace(/\n{3,}/g, '\n\n').trim();
  // Una negrita como maximo: la primera se queda, las demas van sin asteriscos.
  let negritas = 0;
  s = s.replace(/(^|[^\p{L}\p{N}*])\*([^*\n]+?)\*(?![\p{L}\p{N}*])/gu, (m, antes, adentro) => (++negritas === 1 ? m : antes + adentro));
  // Voseo -> tuteo. Solo formas que en español peruano no existen, para no tocar nada correcto.
  const VOSEO = [
    ['salís', 'sales'], ['tenés', 'tienes'], ['podés', 'puedes'], ['querés', 'quieres'],
    ['sabés', 'sabes'], ['necesitás', 'necesitas'], ['pensás', 'piensas'], ['decidís', 'decides'],
    ['recibís', 'recibes'], ['contás', 'cuentas'], ['escribís', 'escribes'], ['venís', 'vienes'],
    ['hacés', 'haces'], ['manejás', 'manejas'], ['llevás', 'llevas'], ['usás', 'usas'],
    ['preferís', 'prefieres'], ['elegís', 'eliges'], ['tenés que', 'tienes que'],
    ['contame', 'cuéntame'], ['decime', 'dime'], ['fijate', 'fíjate'], ['avisame', 'avísame'],
    ['escribime', 'escríbeme'], ['mirá', 'mira'], ['probá', 'prueba'], ['agendá', 'agenda'],
  ];
  for (const [vos, tu] of VOSEO) {
    s = s.replace(new RegExp(`(^|[^\\p{L}])(${vos})(?![\\p{L}])`, 'giu'), (m, antes, palabra) =>
      antes + (palabra[0] === palabra[0].toUpperCase() ? tu[0].toUpperCase() + tu.slice(1) : tu));
  }
  return s;
}

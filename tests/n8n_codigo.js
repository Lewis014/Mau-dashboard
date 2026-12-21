// Corre el codigo de un nodo Code de un flujo n8n fuera de n8n, con entradas de prueba.
//
//   node tests/n8n_codigo.js <flujo.json> <nodo> <datos.json>
//
// datos.json: {"input": [json, ...], "nodos": {"Nombre del nodo": [json, ...]}}. Imprime lo que
// devuelve el nodo; si lanza un error, lo imprime en stderr y sale con 1. Solo cubre lo que usan
// los nodos del flujo de Crece: $input.all/first y $('Nodo').first/all.
const fs = require('fs');

const [, , rutaFlujo, nombre, rutaDatos] = process.argv;
const flujo = JSON.parse(fs.readFileSync(rutaFlujo, 'utf8'));
const nodo = flujo.nodes.find(n => n.name === nombre);
if (!nodo) { console.error(`No existe el nodo ${nombre}`); process.exit(2); }
const datos = JSON.parse(fs.readFileSync(rutaDatos, 'utf8'));

const items = (lista) => (lista || []).map(json => ({ json }));
const entrada = items(datos.input);
const $input = { all: () => entrada, first: () => entrada[0] };
const $ = (otro) => {
  if (!(otro in (datos.nodos || {}))) throw new Error(`El nodo lee ${otro} y la prueba no lo trae`);
  const salida = items(datos.nodos[otro]);
  return { first: () => salida[0], all: () => salida, item: salida[0] };
};
const avisos = [];
const consola = { log: () => {}, warn: (...a) => avisos.push(a.join(' ')), error: (...a) => avisos.push(a.join(' ')) };

const correr = new Function('$input', '$', 'console', `return (async () => {\n${nodo.parameters.jsCode}\n})();`);
correr($input, $, consola)
  .then(r => process.stdout.write(JSON.stringify({ salida: r, avisos })))
  .catch(e => { process.stderr.write(String(e && e.message || e)); process.exit(1); });

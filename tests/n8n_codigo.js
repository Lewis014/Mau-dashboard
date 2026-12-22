// Corre el codigo de un nodo Code de un flujo n8n fuera de n8n, con entradas de prueba.
//
//   node tests/n8n_codigo.js <flujo.json> <nodo> <datos.json>
//
// datos.json: {"input": [json, ...], "nodos": {"Nombre del nodo": [json, ...]}, "ahora": ISO}.
// Imprime lo que devuelve el nodo; si lanza un error, lo imprime en stderr y sale con 1. Solo cubre
// lo que usan los nodos de los flujos de Crece: $input.all/first y $('Nodo').first/all/item.
// «ahora» (opcional) fija la hora que ve el nodo (new Date() y Date.now()).
// Un nodo en modo «Run Once for Each Item» corre una vez por item del input, con $json de ese item
// y $('Nodo').item del mismo indice: n8n sigue el par de cada item, aqui el par es por posicion.
const fs = require('fs');

const [, , rutaFlujo, nombre, rutaDatos] = process.argv;
const flujo = JSON.parse(fs.readFileSync(rutaFlujo, 'utf8'));
const nodo = flujo.nodes.find(n => n.name === nombre);
if (!nodo) { console.error(`No existe el nodo ${nombre}`); process.exit(2); }
const datos = JSON.parse(fs.readFileSync(rutaDatos, 'utf8'));

if (datos.ahora) {
  const fijo = new Date(datos.ahora).getTime();
  const Real = Date;
  globalThis.Date = class extends Real {
    constructor(...a) { super(...(a.length ? a : [fijo])); }
    static now() { return fijo; }
  };
}

const items = (lista) => (lista || []).map(json => ({ json }));
const entrada = items(datos.input);
const $input = { all: () => entrada, first: () => entrada[0], item: entrada[0] };
const $ = (otro, i = 0) => {
  if (!(otro in (datos.nodos || {}))) throw new Error(`El nodo lee ${otro} y la prueba no lo trae`);
  const salida = items(datos.nodos[otro]);
  return { first: () => salida[0], all: () => salida, item: salida[i] };
};
const avisos = [];
const consola = { log: () => {}, warn: (...a) => avisos.push(a.join(' ')), error: (...a) => avisos.push(a.join(' ')) };

const codigo = `return (async () => {\n${nodo.parameters.jsCode}\n})();`;
let corrida;
if (nodo.parameters.mode === 'runOnceForEachItem') {
  const correr = new Function('$input', '$', '$json', 'console', codigo);
  corrida = (async () => {
    const salida = [];
    for (let i = 0; i < entrada.length; i++) {
      const r = await correr({ ...$input, item: entrada[i] }, (otro) => $(otro, i), entrada[i].json, consola);
      if (r) salida.push(r);
    }
    return salida;
  })();
} else {
  corrida = new Function('$input', '$', 'console', codigo)($input, $, consola);
}
corrida
  .then(r => process.stdout.write(JSON.stringify({ salida: r, avisos })))
  .catch(e => { process.stderr.write(String(e && e.message || e)); process.exit(1); });

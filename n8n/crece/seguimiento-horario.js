// 'Quiet Hours Guard' del seguimiento de Crece (n8n/crece/build_flujo.py). Fuera del horario no se
// manda nada; el lead que quede pendiente sale en la primera corrida dentro del horario, si su
// ventana de WhatsApp sigue abierta.

// SEGUIMIENTO_HORARIO de app/perfiles/crece.py: desde DESDE hasta antes de HASTA, hora de Lima.
const DESDE = 8;
const HASTA = 21;

// Lima es UTC-5 todo el año: no tiene horario de verano.
const horaLima = (((new Date().getUTCHours() - 5) % 24) + 24) % 24;

if (horaLima < DESDE || horaLima >= HASTA) {
  console.log(`Fuera de horario (Lima ${horaLima} h): no se mandan seguimientos`);
  return [];
}

return [{ json: { horaLima } }];

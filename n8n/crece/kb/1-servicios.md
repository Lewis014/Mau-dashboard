<!--
Base de conocimiento del agente de Crece: cómo trabaja y el detalle de cada servicio.
n8n/crece/build_flujo.py la pone entera en el prompt del agente, en la sección «INFORMACIÓN DE
Crece Group», después de la lista de servicios de app/perfiles/crece.py (que no se repite aquí).
Los comentarios como este no llegan al modelo. Va en cada turno: mejor corto (tope en TOPE_KB).

EJEMPLO: borrador hasta que Crece entregue el detalle de sus servicios (requisitos, plazos, cómo
trabaja). Cada servicio va con su propio título «## <nombre>». No usar llaves dobles. Los
archivos van al prompt en el orden de su nombre (1-, 2-...).
-->
## Precios

El precio depende de cada caso: del tipo de cliente, del volumen de comprobantes, de los trabajadores y de si hay meses atrasados. Lo da un asesor de {{MARCA}} en la reunión. El asistente no da montos, rangos ni descuentos.

## Siguiente paso

Una reunión con un asesor de {{MARCA}}, que revisa el caso y sale con una propuesta.

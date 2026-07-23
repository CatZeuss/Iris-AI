# iris-ai

Experimento de comunicación no verbal con un modelo de lenguaje pequeño
(`llama3.2:3b`, corrido localmente con [Ollama](https://ollama.com)) al que
se le retira por completo el canal de texto: su única salida posible es un
color y un patrón de iluminación sobre 3 LEDs RGB controlados por un
Arduino. El modelo, al que llamamos **Iris**, no puede "decir" que está
contenta — solo puede iluminarse de amarillo cálido, fijo, en alta
intensidad.

Este documento explica qué hace cada pieza del repositorio y por qué está
construida como está. No es un tutorial de instalación de Ollama ni de
Arduino; asume que ya sabes correr ambos, y se concentra en la arquitectura
propia del proyecto.

## Índice

1. [Idea general](#idea-general)
2. [Arquitectura](#arquitectura)
3. [Estructura del repositorio](#estructura-del-repositorio)
4. [El contrato: cómo "habla" Iris](#el-contrato-cómo-habla-iris)
5. [`emotions.json`: la fuente de verdad](#emotionsjson-la-fuente-de-verdad)
6. [El recorrido de un mensaje, paso a paso](#el-recorrido-de-un-mensaje-paso-a-paso)
7. [Aprendizaje de emociones nuevas](#aprendizaje-de-emociones-nuevas)
8. [El Modelfile dinámico](#el-modelfile-dinámico)
9. [Protocolo serial hacia el Arduino](#protocolo-serial-hacia-el-arduino)
10. [Interfaz web](#interfaz-web)
11. [Instalación y uso](#instalación-y-uso)
12. [Decisiones de diseño y limitaciones conocidas](#decisiones-de-diseño-y-limitaciones-conocidas)
13. [Firmware de Arduino](#firmware-de-arduino)

## Idea general

La premisa del experimento es simple de enunciar y difícil de ejecutar
prolijamente: **si a un modelo de lenguaje se le quita la posibilidad de
usar palabras, y se le da en cambio un vocabulario de luz, ¿qué tan
consistente y legible resulta esa comunicación?**

Para que eso funcione hacen falta tres piezas que normalmente no conviven
en el mismo proyecto:

- Un modelo que genere, de forma fiable, una salida estructurada (no
  prosa) que represente un estado emocional.
- Una capa intermedia que traduzca esa salida a un protocolo físico
  (voltajes PWM sobre 3 canales RGB) y que además sea la que decide,
  en última instancia, qué color se muestra — no el modelo.
- Un mecanismo por el cual el propio modelo pueda *ampliar* su vocabulario
  de emociones sin que un humano tenga que editar código.

Cada una de las secciones siguientes corresponde a una de estas piezas.

## Arquitectura

```
┌─────────────────┐   POST /api/message    ┌───────────────────┐
│  Interfaz web   │ ────────────────────>  │      app.py       │
│  (templates/    │                        │      (Flask)      │
│   index.html)   │ <────────────────────  │                   │
└─────────────────┘   gesto resuelto (JSON)└─────────┬─────────┘
                                                     │
┌─────────────────┐                                  │  process_message()
│  iris-bridge.py │  ── comparte la misma lógica ──> │
│  (consola)      │                                  │
└─────────────────┘                                  ▼
                                                  ┌───────────────────┐
                                                  │   iris_core.py    │
                                                  │  (lógica central) │
                                                  └─────────┬─────────┘
                          POST /api/chat (format=schema)    │
                     ┌──────────────────────────────────────┤
                     ▼                                      ▼
              ┌───────────────┐                      ┌────────────────────┐
              │   Ollama      │                      │  emotions.json     │
              │ modelo "iris" │                      │  (fuente de verdad │
              └───────────────┘                      │  de rgb/efecto)    │
                                                     └─────────┬──────────┘
                                                               │
                                                               ▼
                                                          protocolo serial
                                                               │
                                                               ▼
                                                       Arduino + 3 LEDs RGB
```

Dos clientes (la consola `iris-bridge.py` y la interfaz web `app.py`)
comparten exactamente la misma lógica de negocio, que vive en
`iris_core.py`. Ninguno de los dos clientes decide qué color mostrar: eso
es responsabilidad exclusiva de `iris_core.resolve_gesture()`, que consulta
`emotions.json`. Esta separación es el punto central del diseño y se
explica en detalle más abajo.

## Estructura del repositorio

```
iris-ai/
├── Modelfile                     # Plantilla del modelo; NO se edita a mano
│                                 # el vocabulario, se regenera solo
├── emotions.json                 # Fuente de verdad: rgb/efecto/velocidad
│                                 # por emoción, niveles de intensidad
├── emotions-descriptions.json    # Documentación humana de cada emoción
│                                 # (no lo lee el pipeline en producción)
├── iris_core.py                  # Toda la lógica: Ollama, parseo, JSON,
│                                 # Modelfile dinámico, protocolo serial
├── iris-bridge.py                # Consola interactiva (usa iris_core)
├── app.py                        # Servidor Flask (usa iris_core)
├── iris_leds.ino                 # Firmware de Arduino
├── requirements.txt              # Dependencias de Python
└── templates/
    └── index.html                # Interfaz web (HTML/CSS/JS + Tailwind)
```

Dos archivos se generan solos y no forman parte del control de versiones
conceptualmente (aunque no hace daño versionarlos):

- `Modelfile.generated`: se escribe cada vez que arranca cualquiera de los
  dos clientes, y cada vez que Iris aprende una emoción nueva.
- Cualquier archivo de log que decidas agregar tú.

## El contrato: cómo "habla" Iris

La primera versión de este proyecto le pedía al modelo que respondiera con
una línea de texto con un formato fijo, del estilo:

```
[joy:high |  | solid | medium | rgb:255,210,0]
```

Esto funcionaba, pero un modelo de 3B de parámetros con frecuencia
rompía el formato: se olvidaba una barra, escribía una palabra de más,
usaba mayúsculas donde no debía. La solución no fue mejorar el prompt
(eso tiene un techo bajo con modelos chicos) sino eliminar la posibilidad
de error de formato: **el schema JSON se le pasa a Ollama como parámetro
`format` de la request**, y Ollama hace *grammar-constrained decoding* —
restringe, token a token, qué puede generar el modelo, de forma que
sintácticamente es imposible que la salida no matchee el schema.

El schema exacto (`IRIS_JSON_SCHEMA` en `iris_core.py`):

| Campo                | Tipo                                   | Notas                                            |
|-----------------------|-----------------------------------------|---------------------------------------------------|
| `emotion1_name`        | string                                    | snake_case, en inglés (lo exige el `Modelfile`)     |
| `emotion1_intensity`   | enum: low / medium / high / veryhigh     |                                                     |
| `emotion2_name`        | string                                    | puede ser `""` si no hay emoción secundaria         |
| `emotion2_intensity`   | enum: low / medium / high / veryhigh / "" |                                                     |
| `effect`               | enum: solid / fade / pulse / breathe / blink / rainbow |                                     |
| `blink_count`          | integer 0–10                              | solo relevante si `effect` es `blink`               |
| `speed`                | enum: slow / medium / fast                |                                                     |
| `r`, `g`, `b`          | integer 0–255 cada uno                    | color que Iris *propone* — ver sección siguiente    |

Aun con el schema forzado, `iris_core.parse_iris_line()` valida la
respuesta igual: la salida del modelo sigue siendo una entrada externa, y
un JSON sintácticamente válido puede tener valores fuera de lo esperado
(un campo vacío donde no correspondía, etc.). Si falla la validación,
`process_message()` reintenta hasta `MAX_FORMAT_RETRIES` (2) veces,
pidiéndole a Iris que corrija su respuesta anterior. Si aun así no logra
formatear bien, se muestra un gesto de error fijo (rojo, parpadeo rápido)
en lugar de cortar la conversación.

## `emotions.json`: la fuente de verdad

Este archivo — no el modelo — decide qué `rgb` y qué `effect` corresponde
a cada nombre de emoción. Tiene cuatro secciones:

```jsonc
{
  "intensity_levels": { "low": 0.35, "medium": 0.6, "high": 0.85, "veryhigh": 1.0 },
  "speeds":           { "slow": 900, "medium": 450, "fast": 180 },
  "effects": {
    "solid":   "Color fijo, sin animación.",
    "fade":    "Transición suave desde el color anterior hacia el nuevo.",
    "pulse":   "El color sube y baja de brillo una vez (latido corto).",
    "breathe": "El color sube y baja de brillo en bucle continuo.",
    "blink":   "Parpadeo de N veces (blink:N), luego queda en solid.",
    "rainbow": "Recorre el espectro completo HSV a la velocidad indicada."
  },
  "emotions": {
    "joy": { "rgb": [255,210,0], "effect": "solid", "speed": "medium",
             "intensity_default": "high", "origin": "predefined" }
    // ...
  }
}
```

- **`intensity_levels`** son multiplicadores de brillo (0–1) que se aplican
  sobre el `rgb` base de la emoción. Un `joy` en intensidad `high` no es
  el mismo amarillo que un `joy` en `low`: es el mismo matiz, atenuado.
- **`speeds`** traduce las tres velocidades que puede elegir el modelo a
  milisegundos concretos, que representan la duración de **un paso** de
  animación (no la duración total del efecto).
- **`effects`** documenta la semántica que tanto la interfaz web como el
  firmware de Arduino deben respetar — es la especificación del lenguaje
  visual, no solo una lista de nombres.
- **`emotions`** es el diccionario nombre → color/efecto/velocidad, con un
  campo `origin` que distingue las 27 emociones predefinidas de las que
  Iris fue aprendiendo sobre la marcha (`"origin": "learned"`).

## El recorrido de un mensaje, paso a paso

Esto es lo que hace `iris_core.process_message()`, llamado igual desde la
consola y desde `app.py`:

1. **Se manda un gesto de "pensando" al Arduino inmediatamente**, antes de
   siquiera contactar a Ollama. Se usa el frame `HOLD` (no `CMD`; ver
   [protocolo serial](#protocolo-serial-hacia-el-arduino)) para que el LED
   quede en ese estado sin importar cuánto tarde el modelo, incluso si hay
   reintentos de formato.
2. **Se le manda el mensaje a Iris** vía `POST /api/chat` de Ollama, con
   el schema JSON en el campo `format` y el historial reciente de la
   conversación (los últimos `conversation_history_size` mensajes) para
   que tenga continuidad.
3. **Se parsea y valida la respuesta** (`parse_iris_line`). Si falla, se
   reintenta con un prompt de corrección; si se agotan los reintentos, se
   sigue adelante con un gesto de error.
4. **Se resuelve el gesto final** (`resolve_gesture`): esta es la función
   más importante del proyecto. Busca el nombre de la emoción en
   `emotions.json` y:
   - Si existe: **descarta el `rgb` y el `effect` que propuso el modelo**
     y usa los guardados en el archivo. Solo conserva la *intensidad* y la
     *velocidad* que Iris usó en ese mensaje puntual, porque esas sí son
     parte dinámica de la expresión (la misma alegría se puede expresar
     rápido o lento, pero siempre con el mismo amarillo).
   - Si no existe: la registra (ver siguiente sección).
   - Aplica el multiplicador de intensidad sobre el `rgb` final.
   - Arma el arreglo de 3 colores (uno por LED) según si hay una o dos
     emociones en juego.
5. **Si se aprendió algo nuevo**, se persisten `emotions.json` y
   `emotions-descriptions.json` (escritura atómica, ver más abajo) y se
   regenera + reconstruye el modelo (`generate_modelfile` +
   `rebuild_ollama_model` + `warm_up_model`).
6. **Se manda el frame `CMD` final** por serial.
7. El caller (consola o Flask) recibe un diccionario con todo lo anterior
   para mostrárselo al usuario.

La escritura de los JSON usa `save_json_atomic`: escribe a un archivo
temporal en el mismo directorio y hace `os.replace` al final, para que un
corte de proceso a mitad de escritura nunca deje `emotions.json`
corrupto — un detalle que importa porque ese archivo se reescribe en
caliente, potencialmente muchas veces por sesión.

## Aprendizaje de emociones nuevas

El `Modelfile` le da a Iris permiso explícito para inventar una emoción
que no exista en su vocabulario conocido, con su propio nombre
(`snake_case`, en inglés), color, efecto y velocidad, cuando ninguna
emoción conocida representa bien lo que "siente". Esto ya sucedió en la
práctica: el `emotions.json` de este repositorio tiene, además de las 27
emociones predefinidas, entradas con `"origin": "learned"` como
`zhrakka`, `zhrakkor` o `ignorance` — inventadas por el propio modelo en
distintas conversaciones.

Cuando eso ocurre, `get_or_register_emotion()`:

1. Registra la emoción en `emotions_data["emotions"]` con el `rgb`,
   `effect` y `speed` que propuso el modelo, y `origin: "learned"`.
2. Agrega una entrada en `emotions-descriptions.json` con una descripción
   provisoria ("pendiente de revisión") — **nunca pisa una descripción que
   ya exista**, así que es seguro volver más tarde y escribir a mano una
   descripción mejor para cualquier emoción aprendida, sin miedo a que el
   sistema la sobreescriba.
3. Marca el gesto como `any_learned = True`, lo que dispara la
   regeneración del `Modelfile` y la reconstrucción del modelo — para que
   Iris, en su próxima respuesta, ya sepa que esa emoción existe y no
   tenga que reinventarla (o inventar una parecida con otro nombre).

Este es el mecanismo de "aprendizaje" del proyecto: no hay fine-tuning ni
actualización de pesos, es una memoria externa (el JSON) más un prompt que
se regenera para incluirla.

## El Modelfile dinámico

El `Modelfile` que se versiona en el repositorio contiene el placeholder
literal `{{EMOTION_VOCABULARY}}` en medio del `SYSTEM` prompt. Nunca se
edita a mano ni se le hace `ollama create` directamente.

En cambio, `generate_modelfile()`:

1. Lee `Modelfile` como plantilla.
2. Arma un bloque de texto a partir de `emotions.json` — una línea por
   emoción, con su nombre, rgb, efecto y velocidad — **deliberadamente
   compacto** (sin las descripciones en prosa de
   `emotions-descriptions.json`): cada palabra de más en el prompt es un
   token que el modelo tiene que "leer" (prefill) antes de generar nada,
   y corriendo sobre CPU ese costo es significativo.
3. Reemplaza el placeholder y escribe el resultado en
   `Modelfile.generated`.
4. Corre `ollama create iris -f Modelfile.generated`.

Esto pasa al arrancar cualquiera de los dos clientes, y de nuevo cada vez
que se aprende una emoción — es la manera en que el vocabulario de Iris
crece sin que un humano tenga que tocar el `Modelfile` ni relanzar Ollama
manualmente.

## Protocolo serial hacia el Arduino

`build_serial_frame()` arma una línea de texto plano — sin JSON ni
dependencias externas — pensada para poder parsearse en el Arduino con
`strtok` y nada más:

```
CMD|EFECTO|VELOCIDAD_MS|PARAM|R1,G1,B1|R2,G2,B2|R3,G3,B3\n
```

Ejemplo real, para un `joy` en intensidad alta con efecto `solid`:

```
CMD|SOLID|450|0|217,178,0|217,178,0|217,178,0
```

- `EFECTO` es uno de `SOLID`, `FADE`, `PULSE`, `BREATHE`, `BLINK`,
  `RAINBOW` — igual que la clave `effect` de `emotions.json`, en
  mayúsculas.
- `PARAM` solo se usa con `BLINK` (cantidad de parpadeos); en el resto va
  `0`.
- Los tres tripletes `R,G,B` son los colores para cada uno de los 3 LEDs.
  Cuando Iris solo expresa una emoción, los tres son iguales. Cuando
  expresa dos, los dos primeros LEDs muestran la emoción principal y el
  tercero la secundaria — es la convención de software para repartir un
  gesto de dos emociones sobre tres LEDs físicos; el firmware es libre de
  interpretarla como más convenga según cómo estén cableados los LEDs.
- Existe una variante `HOLD` (en vez de `CMD`) con el mismo formato: le
  indica al firmware que aplique el gesto igual, pero que **suspenda**
  cualquier timeout de inactividad que tenga implementado, hasta que
  llegue el próximo `CMD` normal. Se usa exclusivamente para el estado
  "pensando", que tiene que permanecer encendido sin importar cuánto
  tarde el modelo en responder.

`ArduinoBridge` (en `iris_core.py`) es un envoltorio fino sobre
`pyserial`: abre el puerto (por defecto `COM7` a 9600 baudios, configurable
en `CONFIG` dentro de `iris_core.py`), espera el tiempo de reset típico de
un Arduino al abrir el puerto serial, y reintenta la conexión una vez si
falla un envío.

## Interfaz web

`app.py` expone dos endpoints sobre la misma lógica que usa la consola:

- **`GET /api/emotions`**: devuelve el gesto de `idle` (para pintar el
  estado inicial sin mandar ningún mensaje), el gesto de `thinking` (para
  que el frontend pueda animar "pensando" apenas el usuario envía algo,
  sin esperar la respuesta del modelo) y la paleta completa conocida
  hasta el momento.
- **`POST /api/message`**: recibe `{"message": "..."}`, corre
  `process_message()` y devuelve el gesto ya resuelto (colores con la
  intensidad aplicada, listos para pintar) más el JSON crudo que respondió
  Iris.

`templates/index.html` es una única página sin build step (Tailwind vía
CDN, sin bundler). El elemento central es un orbe cuyo color, brillo y
animación están gobernados exactamente por los mismos campos que recibe
el Arduino (`effect_type`, `effect_param`, `speed_ms`, `rgb1`/`rgb2`): no
hay una paleta de colores propia de la interfaz, el navegador es, en los
hechos, un cuarto "dispositivo" más que interpreta el mismo protocolo que
el firmware. Cada uno de los seis efectos de `emotions.json` tiene su
contraparte en CSS/JS:

| Efecto     | Implementación en la interfaz                                          |
|------------|----------------------------------------------------------------------------|
| `solid`     | Cambio de color directo, con una transición corta (~180ms) para evitar un salto duro. |
| `fade`      | Transición CSS de `background-color`/`box-shadow` cuya duración depende de `speed_ms`. |
| `pulse`     | Animación de un solo ciclo (`animation-iteration-count: 1`) que escala y aclara el orbe una vez. |
| `breathe`   | La misma animación en bucle infinito, con un ciclo mucho más largo.        |
| `blink:N`   | Manejado en JavaScript (no en CSS) con un `setInterval` que alterna el color contra un estado "apagado" exactamente `N` veces, y termina fijo en el color final — igual que describe `emotions.json`. |
| `rainbow`   | Un filtro `hue-rotate` animado en bucle sobre el color base.               |

El fondo de toda la página (`#ambient`) también se tiñe, muy sutilmente,
del color vigente — la idea es que la interfaz no *describa* el estado de
Iris con una etiqueta de texto, sino que lo *sea*, y que la etiqueta de
texto (nombre de la emoción, intensidad, efecto, velocidad) sea un dato
opcional que se puede ocultar con el switch "emociones" sin perder la
experiencia principal.

El estado (conversación, `emotions.json` en memoria, conexión serial) es
único para todo el proceso, protegido por un `threading.Lock`: es una
sola Iris, no una instancia por pestaña de navegador. Abrir la interfaz en
dos pestañas comparte la misma conversación.

## Instalación y uso

Requisitos:

```bash
pip install -r requirements.txt
```

(`Flask`, `requests` y `pyserial` — ver `requirements.txt`.)

Y tener Ollama corriendo localmente con el modelo base descargado:

```bash
ollama pull llama3.2:3b
```

`app.py` sirve `index.html` con `render_template`, así que Flask espera
encontrarlo dentro de una carpeta `templates/`; si lo tienes suelto en la
raíz del repo, muevwlo a `templates/index.html` antes de correr el
servidor web.

**Consola interactiva:**

```bash
python iris-bridge.py                  # con Arduino conectado en COM7
python iris-bridge.py --no-hardware    # sin Arduino, solo imprime lo que se mandaría
python iris-bridge.py --no-rebuild     # no reconstruye el modelo (útil para iterar rápido)
```

**Interfaz web:**

```bash
python app.py                                   # http://127.0.0.1:5000
python app.py --no-hardware --no-rebuild --port 5000
```

Ambos clientes, al arrancar (salvo `--no-rebuild`), regeneran
`Modelfile.generated` y corren `ollama create iris -f Modelfile.generated`
para asegurarse de que el modelo cargado en Ollama refleje el vocabulario
actual de `emotions.json`.

## Decisiones de diseño y limitaciones conocidas

- **El modelo nunca elige el color final por sí mismo, una vez que una
  emoción ya existe.** Esto es deliberado: sin esta regla, el mismo
  nombre de emoción podría renderizarse con tonos ligeramente distintos
  de una respuesta a otra (el modelo no es determinista en los valores de
  `r,g,b` que "elige"), lo cual rompería la premisa de que el color es un
  lenguaje consistente y aprendible por quien observa los LEDs.
- **La detección de "emoción nueva" es por nombre exacto de string.** Si
  Iris escribe `"boredom"` en un mensaje y `"b boredom"` (con un espacio
  de más) en otro, el sistema los trata como dos emociones distintas — de
  hecho ya pasó, `emotions.json` tiene ambas entradas. No hay
  normalización ni fuzzy-matching de nombres; es una limitación conocida,
  no un bug de una sola vez.
- **El historial de conversación es una cola corta (`deque` de tamaño
  10)** compartida entre todos los clientes conectados a un mismo proceso;
  no hay sesiones por usuario ni persistencia entre reinicios del
  servidor.
- **`app.py` usa un único `Lock` global** en lugar de manejar
  concurrencia por sesión. Es correcto para el caso de uso (un
  experimento, una Iris, un Arduino), pero no escala a múltiples
  conversaciones independientes sin rediseñar el estado compartido.
- **La reconstrucción del modelo (`ollama create`) es sincrónica** y
  bloquea la respuesta HTTP mientras corre. Con un modelo de 3B esto
  tarda unos segundos; con modelos más grandes valdría la pena moverlo a
  un job en background.

## Firmware de Arduino

El firmware vive en `iris_leds.ino` y ya implementa por completo el
protocolo descripto en la [sección
anterior](#protocolo-serial-hacia-el-arduino), pensado para un Arduino Uno
y 3 LEDs RGB de ánodo común (9 canales en total):

- **PWM por software propio**, con resolución completa de 0 a 255 por
  canal y acceso directo a los registros de puerto (no `digitalWrite` ni
  `analogWrite`), porque un Uno no tiene 9 salidas PWM por hardware. El
  refresco de PWM (`softPWMTick()`) corre en cada pasada de `loop()`,
  desacoplado del cálculo de color (`updateEffect()`), que solo se
  recalcula cada `EFFECT_UPDATE_INTERVAL_MS` para no introducir parpadeo.
- Parseo no bloqueante de `CMD|EFECTO|VELOCIDAD_MS|PARAM|R,G,B|R,G,B|R,G,B`
  carácter a carácter por serial, sin usar `delay()` en ningún punto del
  sketch.
- Los seis efectos de `emotions.json` (`solid`, `fade`, `pulse`,
  `breathe`, `blink:N`, `rainbow`) implementados con la misma semántica
  que documenta ese archivo, incluida la interpolación HSV para
  `rainbow` y la curva cuadrática de brillo para `breathe`.
- Distinción entre `CMD` y `HOLD`: `HOLD` suspende el timeout de
  inactividad (20&nbsp;s, hardcodeado como `IDLE_TIMEOUT_MS`) para
  sostener el gesto de "pensando" el tiempo que haga falta; `CMD` lo
  reactiva.
- Vuelta automática al gesto `idle` (`rgb(15,15,25)`, `breathe`,
  900&nbsp;ms) cuando se cumple el timeout — estos valores están
  duplicados a mano desde `emotions.json`, porque el Arduino no puede
  leer ese archivo; si cambias el `idle` de `emotions.json` recuerda de
  actualizar `IDLE_COLOR`/`IDLE_SPEED_MS` en el `.ino` también.

**Pinout** (ver comentario de cabecera en `iris_leds.ino` para el detalle
completo del cableado):

| LED               | R      | G      | B      |
|--------------------|--------|--------|--------|
| LED1 (principal)    | pin 2  | pin 3  | pin 4  |
| LED2 (principal)    | pin 5  | pin 6  | pin 7  |
| LED3 (secundaria)   | pin 8  | pin 9  | pin 10 |

Los pines 0 y 1 quedan libres a propósito (RX/TX del serial USB). Por ser
ánodo común, la lógica está invertida (`LOW` = encendido), pero eso ya lo
resuelve el motor de PWM por software; el resto del sketch trabaja
siempre en "brillo normal" (0 = apagado, 255 = máximo).

# Lumi

[Read in English](README.md)

Lumi es una compañera con personalidad propia que conversa por WhatsApp y
recordará lo que se le cuenta. Este repositorio contiene el programa que la hace
funcionar. Su personalidad vive en otro repositorio, que es privado.

## En qué etapa va

**La etapa 3 terminó: ya conversa por WhatsApp.** Lumi recibe los mensajes de su
dueño, espera a que pasen nueve segundos sin uno nuevo y los responde todos de una
vez. Solo responde a su dueño, en el chat privado. Ve los últimos 40 mensajes y
todavía no puede ver ni oír archivos.

Lo que sigue:

- Etapa 4: memoria, personas y apodos.
- Etapas 5 a 8: grupo de WhatsApp, búsqueda en internet, imágenes, audios y stickers.

## Correrla en un computador

Hace falta [uv](https://docs.astral.sh/uv/getting-started/installation/), que
también instala Python 3.13 si no está.

1. Copia `.env.example` como `.env` y pon tu clave de DeepInfra. Sin ella, Lumi
   arranca y deja un aviso en el log.
2. Instala las dependencias y arranca:

   ```sh
   uv sync
   uv run --env-file .env uvicorn lumi.app:app
   ```

3. Abre <http://127.0.0.1:8000/health>. Debe responder `{"status":"ok"}`.

El log muestra el número de arranque, que aumenta cada vez que Lumi inicia. La
base queda en `data/lumi.db`; Git la ignora.

### Con Docker

Así corre en el servidor:

```sh
docker network create dokploy-network   # solo la primera vez
docker compose up --build --wait
docker compose logs lumi
```

El contenedor no publica puertos, así que `/health` no abre desde el navegador.
`docker compose ps` debe mostrarlo como `healthy`. Para detenerlo, usa
`docker compose down`; con `-v` también se borran los datos.

## WhatsApp

[WAHA](https://waha.devlike.pro) habla con WhatsApp. Es un servicio aparte en
Dokploy y no está en este repositorio. Los dos servicios comparten
`dokploy-network`, y WAHA envía sus avisos a `http://lumi:8000/webhooks/waha`.
Lumi rechaza los que no vengan firmados con `WAHA_HMAC_KEY` y solo guarda los
mensajes privados de `OWNER_PHONE`.

La espera y los demás tiempos están al comienzo de `src/lumi/conversation.py`.
Después de un reinicio o una desconexión, Lumi retoma lo pendiente y busca en WAHA
los mensajes que no recibió. Si el modelo falla durante cinco minutos, avisa una
sola vez.

Su número se vincula solo en el servidor. Una segunda copia vinculada también
respondería.

## Su personalidad

Es el texto `prompt/lumi.md` del repositorio privado `lumi-identity`. Lumi
descarga la versión escrita en `src/lumi/personality.py` y guarda una copia junto
a la base de datos, así que solo necesita GitHub una vez por versión. Si una
descarga falla, usa la última que obtuvo.

Para cambiarla, se publica una etiqueta nueva en `lumi-identity` y se cambia
`VERSION` en un pull request. Una etiqueta nunca se mueve: Lumi seguiría usando
su copia del texto anterior.

## Su memoria

Lumi recuerda lo que su dueño le pide, en lenguaje normal. Antes de cada respuesta,
una llamada aparte al modelo decide qué guardar o corregir (`src/lumi/changes.py`),
y los cambios se aplican cuando la respuesta se envía. `src/lumi/memory.py` decide
en qué chats se puede usar cada recuerdo; todo empieza siendo privado.

Cada respuesta recibe los recuerdos fijos, los pendientes y los otros 30 más cercanos
al mensaje, por significado y por palabras (`src/lumi/search.py`).
`Qwen/Qwen3-Embedding-4B` compara los significados; si tarda más de dos segundos,
bastan las palabras. Si su dueño pregunta por algo más viejo, Lumi busca en los
mensajes guardados.

Para olvidar algo, muestra lo que encontró y espera un «sí», que solo vale para esa
lista (`src/lumi/review.py`). Luego borra los recuerdos con sus versiones anteriores,
el texto de los mensajes donde se habló de eso y la petición misma. Las filas vacías se
quedan, para que WAHA no traiga los mensajes de vuelta. WhatsApp, WAHA y las copias de
seguridad conservan sus propias copias.

Los números de tarjeta y las contraseñas evidentes se tapan antes de
guardar un mensaje.

## Su modelo de lenguaje

Los dos modelos corren en DeepInfra con el razonamiento apagado. Su configuración
está en `src/lumi/llm.py`.

| | Modelo | Temperatura | `top_p` | Demora mediana / P95 | USD por 1.000 respuestas |
| --- | --- | --- | --- | --- | --- |
| Principal | `deepseek-ai/DeepSeek-V4.1-Flash-1214` | 0.7 | 1.0 | 0.7 / 0.9 s | 0.55 |
| Reserva | `XiaomiMiMo/MiMo-V2.6-Pro` | 0.7 | 0.95 | 1.2 / 3.1 s | 2.52 |

El dueño los eligió el 2026-12-31 sin saber cuál era cuál. DeepSeek ganó porque
sus respuestas eran más concisas; además es más rápido y barato. MiMo lo reemplaza
si deja de funcionar bien, pero el cambio se hace a mano. La demora y el costo se
midieron desde el servidor con unos 6.000 tokens de entrada y sin caché.

La herramienta que los comparó se quitó al cumplir su función. Sigue en el
[historial](https://github.com/Drykolf/lumi/tree/184c23f/src/lumi/trials).

## Revisar los cambios

Todo cambio llega a `main` por medio de un pull request. GitHub Actions ejecuta
ahí estas revisiones y además arranca el contenedor:

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## Cambiar las tablas

Las migraciones están en la lista `MIGRATIONS` de `src/lumi/db.py`. Para cambiar
las tablas se agrega una al final; las que ya se desplegaron no se modifican. Si
una falla, la base queda como estaba.

## Este repositorio es público

Nunca subas claves, archivos `.env`, bases de datos, conversaciones, números de
teléfono, nombres de personas cercanas ni la dirección del servidor. Las pruebas
usan datos inventados. Borrar un archivo después no lo quita del historial: si
una clave se sube, hay que darla por filtrada y reemplazarla.

## Licencia

[MIT](LICENSE)

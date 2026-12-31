# Lumi

[Read in English](README.md)

Lumi es una compañera con personalidad propia que conversará por WhatsApp y
recordará lo que se le cuenta. Este repositorio contiene el programa que la hace
funcionar. Su personalidad vive en otro repositorio, que es privado.

## En qué etapa va

**Etapa 2: elegir la voz.** El programa arranca, guarda sus datos en SQLite y
responde si está sano. Todavía no conversa. Una herramienta aparte, que se
ejecuta a mano, compara modelos de lenguaje para que el dueño elija uno sin saber
cuál es cuál.

Lo que sigue:

- Etapa 3: conectar WhatsApp.
- Etapa 4: memoria, personas y apodos.
- Etapas 5 a 8: grupo de WhatsApp, búsqueda en internet, imágenes, audios y stickers.

## Correrla en un computador

Hace falta [uv](https://docs.astral.sh/uv/getting-started/installation/), que
también instala Python 3.13 si no está.

1. Copia `.env.example` como `.env`. La clave de DeepInfra solo la usan
   las pruebas de modelos; sin ella, Lumi arranca y deja un aviso en el log.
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
docker compose up --build --wait
docker compose logs lumi
```

El contenedor no publica puertos, así que `/health` no abre desde el navegador.
`docker compose ps` debe mostrarlo como `healthy`. Para detenerlo, usa
`docker compose down`; con `-v` también se borran los datos.

## Comparar modelos

Las pruebas llaman a DeepInfra, así que necesitan la clave y cuestan dinero. La
herramienta se detiene antes de pasarse del límite. El prompt, los guiones y las
preguntas son privados: guárdalos fuera de este repositorio e indica su ruta.

```sh
uv run --env-file .env python -m lumi.trials check
uv run --env-file .env python -m lumi.trials talk GUION.toml --prompt PROMPT.md
uv run --env-file .env python -m lumi.trials --help
```

Un guion tiene un `title`, un `ballot` opcional con preguntas para quien lee, y
`turns`. Cada turno es un mensaje, o una lista de mensajes enviados seguidos:

```toml
title = "Un día normal"
turns = ["buenos días", ["ya desayuné", "un tinto"]]
```

Todo queda en `data/trials/`. Las conversaciones llevan letras por nombre, y
`sealed.json` dice qué modelo está detrás de cada una: no lo abras, ni tampoco
`calls.jsonl`, hasta que termine la final. `report` muestra los modelos cuando
están todos los votos.

Para otra ronda con modelos distintos, elige quién participa antes de generar
nada. Los finalistas de una ronda anterior pueden entrar sin que se nombren:

```sh
uv run python -m lumi.trials --round 2 lineup --finalists-of 1 --add MODELO
```

Para medir la demora desde el servidor, ejecuta esto dentro del contenedor. Envía
una conversación inventada, nunca el prompt privado, y tarda unas 4 horas. Si se
interrumpe, el mismo comando completa lo que falta.

```sh
nohup python -m lumi.trials latency > /data/latency.log 2>&1 &
python -m lumi.trials latency-report
```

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

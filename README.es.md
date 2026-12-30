# Lumi

[Read in English](README.md)

Lumi es una compañera con personalidad propia que conversará por WhatsApp y
recordará lo que se le cuenta. Este repositorio contiene el programa que la hace
funcionar. Su personalidad vive en otro repositorio, que es privado.

## En qué etapa va

**Etapa 1: la base.** El programa arranca, guarda sus datos en SQLite y responde
si está sano. Todavía no conversa ni llama a ningún modelo de lenguaje.

Lo que sigue:

- Etapa 2: comparar modelos de lenguaje y elegir la voz.
- Etapa 3: conectar WhatsApp.
- Etapa 4: memoria, personas y apodos.
- Etapas 5 a 8: grupo de WhatsApp, búsqueda en internet, imágenes, audios y stickers.

## Correrla en un computador

Hace falta [uv](https://docs.astral.sh/uv/getting-started/installation/), que
también instala Python 3.13 si no está.

1. Copia `.env.example` como `.env`. La clave de DeepInfra puede quedar vacía:
   en esta etapa Lumi solo revisa si está configurada.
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

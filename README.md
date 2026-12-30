# Lumi

[Leer en español](README.es.md)

Lumi is a companion with her own personality who will chat over WhatsApp and
remember what people tell her. This repository holds the program that runs her.
Her personality lives in a separate, private repository.

## Current stage

**Stage 1: the foundation.** The program starts, stores its data in SQLite and
reports whether it is healthy. It does not chat or call any language model yet.

What comes next:

- Stage 2: compare language models and choose her voice.
- Stage 3: connect WhatsApp.
- Stage 4: memory, people and nicknames.
- Stages 5 to 8: WhatsApp group, web search, images, voice notes and stickers.

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which
also installs Python 3.13 if you don't have it.

1. Copy `.env.example` to `.env`. You can leave the DeepInfra key empty: at this
   stage Lumi only checks whether it is configured.
2. Install the dependencies and start the program:

   ```sh
   uv sync
   uv run --env-file .env uvicorn lumi.app:app
   ```

3. Open <http://127.0.0.1:8000/health>. It should answer `{"status":"ok"}`.

The log shows the boot number, which goes up every time Lumi starts. The
database is stored in `data/lumi.db`, which Git ignores.

### With Docker

This is how it runs on the server:

```sh
docker compose up --build --wait
docker compose logs lumi
```

The container publishes no ports, so you can't open `/health` in the browser.
`docker compose ps` should show it as `healthy`. To stop it, use
`docker compose down`; adding `-v` also deletes the data.

## Check your changes

Every change reaches `main` through a pull request. GitHub Actions runs these
checks on it and also starts the container:

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## Change the tables

Migrations live in the `MIGRATIONS` list in `src/lumi/db.py`. To change the
tables, add one at the end; never edit one that has already been deployed. If a
migration fails, the database stays as it was.

## This repository is public

Never commit keys, `.env` files, databases, conversations, phone numbers, names
of people you know or the server address. Tests use made-up data. Deleting a
file later does not remove it from the history: if a key is committed, treat it
as leaked and replace it.

## License

[MIT](LICENSE)

# Lumi

[Leer en español](README.es.md)

Lumi is a companion with her own personality who will chat over WhatsApp and
remember what people tell her. This repository holds the program that runs her.
Her personality lives in a separate, private repository.

## Current stage

**Stage 2: choosing her voice.** The program starts, stores its data in SQLite
and reports whether it is healthy. It does not chat yet. A separate tool, run by
hand, compares language models so the owner can choose one without knowing which
is which.

What comes next:

- Stage 3: connect WhatsApp.
- Stage 4: memory, people and nicknames.
- Stages 5 to 8: WhatsApp group, web search, images, voice notes and stickers.

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which
also installs Python 3.13 if you don't have it.

1. Copy `.env.example` to `.env`. Only the model trials use the
   DeepInfra key; without it, Lumi starts and logs a warning.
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

## Compare models

The trials call DeepInfra, so they need the key and cost money. The tool stops
before going over its limit. The prompt, the scripts and the questions are
private: keep them outside this repository and pass their paths.

```sh
uv run --env-file .env python -m lumi.trials check
uv run --env-file .env python -m lumi.trials talk SCRIPT.toml --prompt PROMPT.md
uv run --env-file .env python -m lumi.trials --help
```

A script has a `title`, an optional `ballot` with questions for the reader, and
`turns`. Each turn is a message, or a list of messages sent in a row:

```toml
title = "An ordinary day"
turns = ["good morning", ["I had breakfast", "just coffee"]]
```

Everything is saved in `data/trials/`. Conversations are named after letters, and
`sealed.json` says which model is behind each one: don't open it, or
`calls.jsonl`, until the final is over. `report` shows the models once every vote
is in.

For another round with different models, choose who takes part before generating
anything. The finalists of a previous round can join without being named:

```sh
uv run python -m lumi.trials --round 2 lineup --finalists-of 1 --add MODEL
```

To measure delay from the server, run this inside the container. It sends a
made-up conversation, never the private prompt, and takes about 4 hours. If it
is interrupted, the same command finishes what is missing.

```sh
nohup python -m lumi.trials latency > /data/latency.log 2>&1 &
python -m lumi.trials latency-report
```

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

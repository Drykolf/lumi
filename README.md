# Lumi

[Leer en español](README.es.md)

Lumi is a companion with her own personality who chats over WhatsApp and
will remember what people tell her. This repository holds the program that runs her.
Her personality lives in a separate, private repository.

## Current stage

**Stage 3 is finished: she chats over WhatsApp.** Lumi receives her owner's
messages, waits until nine seconds pass without a new one and replies to all of
them at once. She only answers her owner, in the private chat. She sees the last
40 messages and can't see or hear attachments yet.

What comes next:

- Stage 4: memory, people and nicknames.
- Stages 5 to 8: WhatsApp group, web search, images, voice notes and stickers.

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which
also installs Python 3.13 if you don't have it.

1. Copy `.env.example` to `.env` and add your DeepInfra key. Without it, Lumi
   starts and logs a warning.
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
docker network create dokploy-network   # only the first time
docker compose up --build --wait
docker compose logs lumi
```

The container publishes no ports, so you can't open `/health` in the browser.
`docker compose ps` should show it as `healthy`. To stop it, use
`docker compose down`; adding `-v` also deletes the data.

## WhatsApp

[WAHA](https://waha.devlike.pro) talks to WhatsApp. It is a separate service in
Dokploy, not part of this repository. Both services share `dokploy-network`, and
WAHA sends its notices to `http://lumi:8000/webhooks/waha`. Lumi rejects the ones
that are not signed with `WAHA_HMAC_KEY`, and only stores private messages from
`OWNER_PHONE`.

The wait and the other times are at the top of `src/lumi/conversation.py`. After a
restart or a disconnection, Lumi picks up what was pending and looks in WAHA for
messages she missed. If the model fails for five minutes, she says so once.

Link her number only on the server. A second linked copy would reply too.

## Her personality

It is the text `prompt/lumi.md` in the private repository `lumi-identity`. Lumi
downloads the version written in `src/lumi/personality.py` and keeps a copy next
to the database, so GitHub is needed only once per version. If a download fails,
she uses the last one she got.

To change it, publish a new tag in `lumi-identity` and change `VERSION` in a pull
request. Never move a tag: Lumi would keep using her copy of the old text.

## Her memory

Lumi remembers what her owner asks her to, in plain words. Before each reply, a
separate call to the model decides what to save or correct (`src/lumi/changes.py`),
and the changes are applied when the reply is sent. `src/lumi/memory.py` decides
which chats may use each memory; everything starts out private.

Each reply gets the pinned memories, the pending tasks and the 30 others closest to
the message, by meaning and by words (`src/lumi/search.py`). `Qwen/Qwen3-Embedding-4B`
compares the meanings; if it takes over two seconds, words are enough. If the owner
asks about something older, Lumi searches the stored messages.

To forget something, she shows what she found and waits for a "sí", which is only
valid for that list (`src/lumi/review.py`). Then she erases the memories with their
earlier versions, the text of the messages about it and the request itself. The empty
rows stay, so WAHA can't bring the messages back. WhatsApp, WAHA and the backups keep
their own copies.

Card numbers and obvious passwords are covered before a message is stored.

## Her language model

Both models run on DeepInfra with reasoning turned off. Their settings are in
`src/lumi/llm.py`.

| | Model | Temperature | `top_p` | Median / P95 delay | USD per 1,000 replies |
| --- | --- | --- | --- | --- | --- |
| Main | `deepseek-ai/DeepSeek-V4.1-Flash-1214` | 0.7 | 1.0 | 0.7 / 0.9 s | 0.55 |
| Reserve | `XiaomiMiMo/MiMo-V2.6-Pro` | 0.7 | 0.95 | 1.2 / 3.1 s | 2.52 |

The owner chose them on 2026-12-31 without knowing which was which. DeepSeek won
because its replies were more concise; it was also faster and cheaper. MiMo takes
over if DeepSeek stops working well, but the change is made by hand. Delay and
cost were measured from the server with about 6,000 input tokens and no cache.

The tool that compared them was removed once it had done its job. It is still in
the [history](https://github.com/Drykolf/lumi/tree/184c23f/src/lumi/trials).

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

"""Lumi's web server. It receives WhatsApp messages, replies and reports its health."""

import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from lumi import db, personality
from lumi.config import load_settings
from lumi.conversation import Conversation
from lumi.llm import DeepInfra
from lumi.whatsapp import Waha, is_signed, read_message

# Uvicorn already sends this logger to the container logs.
log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    db.prepare(settings.db_path)
    boots, first_boot = db.record_boot(settings.db_path)
    app.state.settings = settings
    app.state.waha = Waha(settings.waha_url, settings.waha_api_key)

    log.info("Lumi started. Boot number %d; the first one was %s.", boots, first_boot)
    for name, value in {
        "DEEPINFRA_API_KEY": settings.deepinfra_api_key,
        "WAHA_API_KEY": settings.waha_api_key,
        "WAHA_HMAC_KEY": settings.waha_hmac_key,
        "OWNER_PHONE": settings.owner_phone,
        "LUMI_IDENTITY_TOKEN": settings.identity_token,
    }.items():
        if value:
            log.info("%s: configured.", name)
        else:
            log.warning("%s: missing.", name)
    app.state.conversation = Conversation(
        settings.db_path,
        DeepInfra(settings.deepinfra_api_key),
        app.state.waha,
        lambda: personality.load(settings.personality_dir, settings.identity_token),
        settings.owner_phone,
    )
    app.state.conversation.start()
    yield
    app.state.conversation.stop()


app = FastAPI(title="Lumi", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health() -> dict[str, str]:
    try:
        db.check(app.state.settings.db_path)
    except sqlite3.Error as error:
        log.error("The database is not responding: %s", error)
        raise HTTPException(status_code=503, detail="database unavailable") from error
    return {"status": "ok"}


@app.post("/webhooks/waha", status_code=204)
async def receive_notice(request: Request) -> None:
    body = await request.body()
    signature = request.headers.get("X-Webhook-Hmac", "")
    if not is_signed(body, signature, app.state.settings.waha_hmac_key):
        log.warning("Rejected a notice without a valid signature.")
        raise HTTPException(status_code=401, detail="invalid signature")
    await run_in_threadpool(handle_notice, json.loads(body))


def handle_notice(notice: dict[str, Any]) -> None:
    """Handle a notice. Any error makes WAHA deliver it again."""
    payload = notice["payload"]
    if notice["event"] == "session.status":
        log.info("WhatsApp session: %s.", payload["status"])
        if payload["status"] == "WORKING":
            app.state.conversation.connected()
        return
    if notice["event"] != "message":
        return
    settings = app.state.settings
    try:
        message = read_message(payload, settings.owner_phone, app.state.waha)
    except httpx.HTTPError as error:
        # Not the error's text: it includes the address, with the person's LID.
        log.error("WAHA didn't say who sent a message: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="sender unknown") from None
    if message and db.save_message(settings.db_path, message):
        log.info("Saved a message from the owner.")
        app.state.conversation.message_saved()

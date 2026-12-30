"""Lumi's web server. For now it only starts, stores data and reports its health."""

import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from lumi import db
from lumi.config import load_settings

# Uvicorn already sends this logger to the container logs.
log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    db.prepare(settings.db_path)
    boots, first_boot = db.record_boot(settings.db_path)
    app.state.settings = settings

    log.info("Lumi started. Boot number %d; the first one was %s.", boots, first_boot)
    if settings.deepinfra_api_key:
        log.info("DeepInfra key: configured.")
    else:
        log.warning("DeepInfra key: missing. Set DEEPINFRA_API_KEY.")
    yield


app = FastAPI(title="Lumi", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health() -> dict[str, str]:
    try:
        db.check(app.state.settings.db_path)
    except sqlite3.Error as error:
        log.error("The database is not responding: %s", error)
        raise HTTPException(status_code=503, detail="database unavailable") from error
    return {"status": "ok"}

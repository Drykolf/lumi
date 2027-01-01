import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from lumi import db
from lumi.app import app
from lumi.config import load_settings


@pytest.fixture(autouse=True)
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEEPINFRA_API_KEY", "made-up-key")
    # Without the owner's number, Lumi doesn't call WAHA.
    monkeypatch.delenv("OWNER_PHONE", raising=False)
    # Without a token, nothing is downloaded from GitHub.
    monkeypatch.delenv("LUMI_IDENTITY_TOKEN", raising=False)
    return tmp_path


def test_health_is_ok():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_fails_when_the_database_is_broken(environment):
    with TestClient(app) as client:
        with sqlite3.connect(environment / "lumi.db") as connection:
            connection.execute("DROP TABLE boots")
        assert client.get("/health").status_code == 503


def test_data_survives_a_restart(environment):
    with TestClient(app):
        pass
    with TestClient(app):
        pass
    boots, _ = db.record_boot(environment / "lumi.db")
    assert boots == 3


def test_the_key_is_never_shown(caplog):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), TestClient(app):
        pass
    assert "DEEPINFRA_API_KEY: configured" in caplog.text
    assert "made-up-key" not in caplog.text
    assert "made-up-key" not in repr(load_settings())


def test_a_failed_migration_changes_nothing(environment, monkeypatch):
    path = environment / "lumi.db"
    db.prepare(path)
    broken = "CREATE TABLE extra (id INTEGER); INSERT INTO missing VALUES (1);"
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, broken])
    with pytest.raises(sqlite3.Error):
        db.prepare(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) - 1
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    assert "extra" not in tables


def test_refuses_a_database_from_a_newer_version(environment):
    path = environment / "lumi.db"
    db.prepare(path)
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError):
        db.prepare(path)

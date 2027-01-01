import hashlib
import hmac
import json
import logging
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from lumi.app import app
from lumi.config import load_settings
from lumi.whatsapp import Waha, hide_secrets

KEY = "made-up-secret"
OWNER = "573000000001"
STRANGER = "573000000002"
LID = "100000000000001@lid"


@pytest.fixture
def lumi(tmp_path, monkeypatch):
    """Lumi running next to a made-up WAHA that knows who is behind each LID."""
    monkeypatch.setenv("LUMI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAHA_HMAC_KEY", KEY)
    monkeypatch.delenv("LUMI_IDENTITY_TOKEN", raising=False)
    monkeypatch.setenv("WAHA_API_KEY", "made-up-key")
    monkeypatch.setenv("OWNER_PHONE", "+57 300 000 0001")

    def waha(request):
        if request.url.path == "/api/sessions/default":
            return httpx.Response(200, json={"status": "STARTING"})
        if request.url.path == f"/api/default/lids/pn/{OWNER}@c.us":
            return httpx.Response(200, json={"lid": client.known_lid})
        if request.url.path == "/api/contacts/check-exists":
            client.questions.append(request.url.params["phone"])
            return httpx.Response(200, json={"chatId": client.real_lid})
        client.lookups.append(request)
        return client.answer

    monkeypatch.setattr("lumi.app.Waha", lambda url, key: Waha(url, key, httpx.MockTransport(waha)))
    with TestClient(app, raise_server_exceptions=False) as client:
        client.lookups = []
        # The owner's LID, according to WAHA and to WhatsApp.
        client.known_lid = client.real_lid = None
        client.questions = []
        client.answer = httpx.Response(200, json={"lid": LID, "pn": f"{OWNER}@c.us"})
        client.db = tmp_path / "lumi.db"
        yield client


def message(sender=f"{OWNER}@c.us", body="hola", content=None, identifier="AAA1", **extra):
    content = {"conversation": body} if content is None else content
    return {
        "event": "message",
        "session": "default",
        "payload": {
            "id": f"false_{sender}_{identifier}",
            "timestamp": 1798700000,
            "from": sender,
            "fromMe": False,
            "body": body,
            "_data": {"Info": {"SenderAlt": ""}, "Message": content},
            **extra,
        },
    }


def send(lumi, notice, key=KEY):
    body = json.dumps(notice).encode()
    signature = hmac.new(key.encode(), body, hashlib.sha512).hexdigest()
    return lumi.post("/webhooks/waha", content=body, headers={"X-Webhook-Hmac": signature})


def saved(lumi):
    with sqlite3.connect(lumi.db) as connection:
        return connection.execute(
            "SELECT whatsapp_id, chat_id, sent_at, text, attachment FROM messages ORDER BY id"
        ).fetchall()


def test_saves_a_message_from_the_owner(lumi):
    assert send(lumi, message()).status_code == 204
    assert saved(lumi) == [("AAA1", f"{OWNER}@c.us", 1798700000, "hola", None)]


def test_a_repeated_message_is_saved_once(lumi):
    send(lumi, message())
    assert send(lumi, message()).status_code == 204
    # The same message can arrive under the LID instead of the phone.
    assert send(lumi, message(sender=LID)).status_code == 204
    assert len(saved(lumi)) == 1


def test_rejects_notices_without_a_valid_signature(lumi):
    assert send(lumi, message(), key="another-secret").status_code == 401
    assert lumi.post("/webhooks/waha", json=message()).status_code == 401
    odd = {"X-Webhook-Hmac": "ñ".encode("latin-1")}
    assert lumi.post("/webhooks/waha", json=message(), headers=odd).status_code == 401
    assert saved(lumi) == []


def test_rejects_everything_when_the_secret_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("WAHA_HMAC_KEY", raising=False)
    # Without the owner's number, Lumi doesn't call WAHA.
    monkeypatch.delenv("OWNER_PHONE", raising=False)
    monkeypatch.delenv("LUMI_IDENTITY_TOKEN", raising=False)
    with TestClient(app) as client:
        assert send(client, message(), key="").status_code == 401


@pytest.mark.parametrize(
    "notice",
    [
        message(sender=f"{STRANGER}@c.us"),
        message(sender="120363000000000001@g.us", participant=f"{OWNER}@c.us"),
        message(sender="status@broadcast"),
        message(fromMe=True),
        message(body=None, content={"somethingNewMessage": {"secret": 1}}),
        {**message(), "event": "message.reaction"},
    ],
    ids=["stranger", "group", "status", "sent by Lumi", "unknown kind", "reaction"],
)
def test_ignores_everything_else(lumi, notice):
    assert send(lumi, notice).status_code == 204
    assert saved(lumi) == []


def test_recognizes_the_owner_by_lid(lumi):
    send(lumi, message(sender=LID))
    assert len(saved(lumi)) == 1
    (lookup,) = lumi.lookups
    assert lookup.url.path == f"/api/default/lids/{LID}"
    assert lookup.headers["X-Api-Key"] == "made-up-key"


def test_uses_the_phone_that_comes_with_the_lid(lumi):
    def notice(phone, identifier):
        data = {
            "Info": {"SenderAlt": f"{phone}:12@s.whatsapp.net"},
            "Message": {"conversation": "hola"},
        }
        return message(sender=LID, identifier=identifier, _data=data)

    send(lumi, notice(STRANGER, "AAA1"))
    send(lumi, notice(OWNER, "AAA2"))
    assert [row[0] for row in saved(lumi)] == ["AAA2"]
    assert lumi.lookups == []


@pytest.mark.parametrize("known", [True, False])
def test_recognizes_a_lid_that_waha_does_not_know_yet(lumi, known):
    lumi.answer = httpx.Response(200, json={"lid": LID, "pn": None})
    lumi.real_lid = LID
    lumi.known_lid = LID if known else None
    send(lumi, message(sender=LID, identifier="AAA1"))
    send(lumi, message(sender=LID, identifier="AAA2"))
    send(lumi, message(sender="100000000000002@lid", identifier="AAA3"))
    assert [row[0] for row in saved(lumi)] == ["AAA1", "AAA2"]
    # WhatsApp is asked once at most, and only about the owner.
    assert lumi.questions == ([] if known else [OWNER])


@pytest.mark.parametrize("phone", [f"{STRANGER}@c.us", None])
def test_ignores_the_lid_of_someone_else(lumi, phone):
    lumi.answer = httpx.Response(200, json={"lid": LID, "pn": phone})
    assert send(lumi, message(sender=LID)).status_code == 204
    assert saved(lumi) == []


def test_asks_for_another_delivery_when_waha_cannot_identify_the_sender(lumi, caplog):
    lumi.answer = httpx.Response(500)
    assert send(lumi, message(sender=LID)).status_code == 503
    assert LID not in caplog.text


@pytest.mark.parametrize(
    ("content", "body", "attachment"),
    [
        ({"audioMessage": {"seconds": 3}}, None, "audio"),
        ({"stickerMessage": {"height": 1}}, None, "sticker"),
        ({"imageMessage": {"caption": "mira"}}, "mira", "image"),
        ({"ephemeralMessage": {"message": {"videoMessage": {"seconds": 3}}}}, None, "video"),
        # Answering a photo with text is only text.
        (
            {"extendedTextMessage": {"contextInfo": {"quotedMessage": {"imageMessage": {"a": 1}}}}},
            "qué bonita",
            None,
        ),
    ],
)
def test_records_what_was_attached(lumi, content, body, attachment):
    send(lumi, message(body=body, content=content))
    assert saved(lumi)[0][3:] == (body or "", attachment)


def test_logs_show_no_text_numbers_or_keys(lumi, caplog):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        send(lumi, message(body="un secreto"))
        send(lumi, {"event": "session.status", "payload": {"status": "WORKING"}})
    assert "Saved a message" in caplog.text
    assert "WORKING" in caplog.text
    for private in ("un secreto", OWNER, KEY):
        assert private not in caplog.text
        assert private not in repr(load_settings())


def test_looks_for_missed_messages_when_whatsapp_connects(lumi, monkeypatch):
    calls = []
    monkeypatch.setattr(app.state.conversation, "connected", lambda: calls.append("connected"))
    send(lumi, {"event": "session.status", "payload": {"status": "SCAN_QR_CODE"}})
    assert calls == []
    send(lumi, {"event": "session.status", "payload": {"status": "WORKING"}})
    assert calls == ["connected"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A test number that no bank issues.
        ("es la 4111 1111 1111 1111, úsala", "es la [dato tapado], úsala"),
        ("4111111111111111", "[dato tapado]"),
        ("mi clave del wifi es patito123 ok", "mi clave del wifi es [dato tapado] ok"),
        ("Contraseña: abc$9x", "Contraseña: [dato tapado]"),
        ("el pin es 4821", "el pin es [dato tapado]"),
        # These are not secrets.
        ("la clave es dormir bien", "la clave es dormir bien"),
        ("llámame al 573000000001", "llámame al 573000000001"),
        ("la guía es 4111 1111 1111 1112", "la guía es 4111 1111 1111 1112"),
    ],
)
def test_hides_cards_and_obvious_passwords(text, expected):
    assert hide_secrets(text) == expected

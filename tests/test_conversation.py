import itertools
import json
import sqlite3
import time

import httpx
import pytest

from lumi import db
from lumi.conversation import NOTICE, Conversation, build_prompt
from lumi.llm import MAIN, CallFailed, Reply
from lumi.personality import Personality
from lumi.whatsapp import Message, Waha

OWNER = "573000000001"
CHAT = f"{OWNER}@c.us"
# Thursday, December 31, 2026, 21:05 in Bogotá.
START = 1798769100.0


class World:
    """Lumi with a simulated clock, a made-up model and a made-up WhatsApp."""

    def __init__(self, path):
        self.path = path
        self.now = START
        self.ids = itertools.count(1)
        self.prompts = []
        self.sent = []
        # What the owner asks to change in the memory, and how it was asked.
        self.changes = []
        self.decisions = []
        self.schemas = []
        # What the model chooses to forget, and what it was shown.
        self.found = {"recuerdos": [], "apodos": [], "mensajes": []}
        self.forgetting = []
        self.while_thinking = []
        self.model_error = self.waha_error = None
        # What happened in WhatsApp, as (second, action).
        self.events = []
        self.connected = True
        # What WAHA has stored, from both sides.
        self.chat = []
        self.personality = Personality("v1.0.0", "Eres inventada.")
        self.waha = Waha("http://waha:3000", "made-up-key", httpx.MockTransport(self.receive))
        db.prepare(path)
        self.restart()

    def restart(self):
        self.lumi = Conversation(
            self.path, self, self.waha, lambda: self.personality, OWNER, clock=lambda: self.now
        )

    def ask(self, messages):
        self.prompts.append(messages)
        self.now += 1
        if self.while_thinking:
            self.while_thinking.pop(0)()
        if self.model_error:
            raise self.model_error
        return Reply(f"respuesta {len(self.prompts)}", 0.0005)

    def ask_json(self, messages, schema):
        if "cambios" not in schema["properties"]:
            self.forgetting.append(messages)
            return self.found, 0.0
        self.decisions.append(messages)
        self.schemas.append(schema)
        if isinstance(self.changes, Exception):
            raise self.changes
        return {"cambios": self.changes}, 0.0

    def embed(self, texts, *, question):
        raise CallFailed("there are no vectors here")

    def receive(self, request):
        if self.waha_error:
            return httpx.Response(self.waha_error)
        path = request.url.path
        if path == "/api/sessions/default":
            return httpx.Response(200, json={"status": "WORKING" if self.connected else "FAILED"})
        if path == f"/api/default/lids/pn/{CHAT}":
            return httpx.Response(200, json={"lid": self.lid})
        if path == "/api/contacts/check-exists":
            return httpx.Response(200, json={"chatId": CHAT})
        if path == f"/api/default/chats/{self.lid or CHAT}/messages":
            since = int(request.url.params["filter.timestamp.gte"])
            from_lumi = request.url.params["filter.fromMe"] == "true"
            found = [m for m in self.chat if m["fromMe"] == from_lumi and m["timestamp"] >= since]
            return httpx.Response(200, json=found[::-1])
        body = json.loads(request.content)
        self.events.append((self.now - START, path.removeprefix("/api/")))
        if path == "/api/sendSeen":
            self.read = body["messageIds"]
        if path == "/api/sendText":
            self.sent.append(body)
            self.store(body["text"], from_lumi=True)
            if self.crash:
                self.crash = False
                raise httpx.ReadTimeout("too slow")
        return httpx.Response(201, json={})

    crash = False
    lid = None

    def store(self, text, from_lumi=False, at=None):
        """Put a message in WhatsApp without telling Lumi."""
        # Drafts are dated by SQLite, which uses the real clock.
        at = at or (time.time() if from_lumi else self.now)
        self.chat.append(
            {
                "id": f"{str(from_lumi).lower()}_{CHAT}_BBB{next(self.ids)}",
                "timestamp": int(at),
                "from": CHAT,
                "fromMe": from_lumi,
                "body": text,
                "_data": {"Message": {"conversation": text}},
            }
        )

    def write(self, text, attachment=None):
        identifier = f"AAA{next(self.ids)}"
        db.save_message(self.path, Message(identifier, CHAT, int(self.now), text, attachment))
        self.lumi.message_saved()

    def wait(self, seconds):
        """Let time pass, doing each step when it is due."""
        end = self.now + seconds
        while (pause := self.lumi.step()) is not None and self.now + pause <= end:
            self.now += pause
        self.now = max(self.now, end)

    @property
    def texts(self):
        return [message["text"] for message in self.sent]

    def replies(self):
        with sqlite3.connect(self.path) as connection:
            return connection.execute(
                "SELECT model, cost, personality, sent_at, delay_seconds FROM replies"
            ).fetchall()


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "lumi.db")


def test_five_messages_get_one_reply(world):
    for number in range(1, 6):
        world.write(f"parte {number}")
        world.wait(8)
    assert world.sent == []
    world.wait(60)
    assert world.sent == [
        {"session": "default", "chatId": CHAT, "text": "respuesta 1", "linkPreview": False}
    ]
    assert world.prompts[0][1:] == [
        {"role": "user", "content": "parte 1\nparte 2\nparte 3\nparte 4\nparte 5"}
    ]


def test_records_how_each_reply_was_made(world):
    world.write("hola")
    world.wait(30)
    assert world.replies() == [(MAIN.name, 0.0005, "v1.0.0", int(START) + 10, 10.0)]


def test_a_message_while_thinking_discards_the_draft(world):
    world.write("primero")
    world.while_thinking = [lambda: world.write("segundo")]
    world.wait(60)
    assert world.texts == ["respuesta 2"]
    assert world.prompts[1][1:] == [{"role": "user", "content": "primero\nsegundo"}]
    assert len(world.replies()) == 1


def test_a_message_saved_at_the_last_moment_discards_the_draft(world):
    """It is in the database, but the conversation has not been told yet."""
    world.write("primero")
    late = Message("LATE", CHAT, int(START), "segundo", None)
    world.while_thinking = [lambda: db.save_message(world.path, late)]
    world.wait(9)
    assert world.sent == []
    world.lumi.message_saved()
    world.wait(30)
    assert len(world.sent) == 1
    assert "segundo" in world.prompts[-1][-1]["content"]


def test_remembers_both_sides_up_to_forty_messages(world):
    for number in range(25):
        world.write(f"mensaje {number}")
        world.wait(30)
    first, *conversation = world.prompts[-1]
    assert first["role"] == "system"
    assert len(conversation) == 40
    assert conversation[-3:] == [
        {"role": "user", "content": "mensaje 23"},
        {"role": "assistant", "content": "respuesta 24"},
        {"role": "user", "content": "mensaje 24"},
    ]


def test_a_restart_during_the_wait_loses_nothing(world):
    world.write("hola")
    world.wait(5)
    world.restart()
    world.wait(60)
    world.restart()
    world.wait(60)
    assert world.texts == ["respuesta 1"]


@pytest.mark.parametrize("failure", ["model", "waha", "personality"])
def test_tries_again_every_minute(world, failure):
    if failure == "model":
        world.model_error = CallFailed("HTTP 500")
    elif failure == "waha":
        world.waha_error = 500
    else:
        world.personality = None
        world.restart()
    world.write("hola")
    world.wait(150)
    assert world.sent == []
    world.model_error = world.waha_error = None
    world.personality = Personality("v1.0.0", "Eres inventada.")
    world.wait(70)
    assert len(world.sent) == 1


def test_an_empty_reply_is_not_sent(world):
    world.ask = lambda messages: Reply("", 0.0)
    world.write("hola")
    world.wait(30)
    assert world.sent == []
    assert world.replies() == []


def test_the_prompt_has_the_date_and_notes_what_was_attached():
    history = [
        db.Line(False, "", "audio"),
        db.Line(True, "No puedo oírlo.", None),
        db.Line(False, "mira esto", "image"),
    ]
    assert build_prompt("Eres inventada.", history, START) == [
        {
            "role": "system",
            "content": "Eres inventada.\n\nLO QUE RECUERDAS\nTodavía nada.\n\n"
            "FECHA Y HORA EN BOGOTÁ\n"
            "jueves 31 de diciembre de 2026, 21:05",
        },
        {"role": "user", "content": "[Jose envió un audio]"},
        {"role": "assistant", "content": "No puedo oírlo."},
        {"role": "user", "content": "[Jose envió una foto]\nmira esto"},
    ]


def test_the_thread_replies_and_survives_an_unexpected_error(world, monkeypatch, caplog):
    monkeypatch.setattr("lumi.conversation.TYPING", 0.02)
    monkeypatch.setattr("lumi.conversation.QUIET", 0.05)
    monkeypatch.setattr("lumi.conversation.RETRY", 0.05)
    world.lumi.clock = time.time
    world.while_thinking = [lambda: {}["un secreto"]]
    world.lumi.start()
    world.write("hola")
    limit = time.time() + 5
    while not world.sent and time.time() < limit:
        time.sleep(0.01)
    world.lumi.stop()
    assert len(world.sent) == 1
    assert "KeyError" in caplog.text
    assert "un secreto" not in caplog.text
    assert not world.lumi.thread.is_alive()


def test_reads_and_types_during_the_last_four_seconds(world):
    world.write("hola")
    world.wait(30)
    assert world.events == [(5, "sendSeen"), (5, "startTyping"), (10, "sendText")]
    assert world.read == [f"false_{CHAT}_AAA1"]


def test_a_new_message_hides_typing_and_starts_over(world):
    world.write("primero")
    world.wait(7)
    world.write("segundo")
    world.wait(30)
    assert world.events == [
        (5, "sendSeen"),
        (5, "startTyping"),
        (7, "stopTyping"),
        (12, "sendSeen"),
        (12, "startTyping"),
        (17, "sendText"),
    ]
    assert world.read == [f"false_{CHAT}_AAA1", f"false_{CHAT}_AAA2"]


@pytest.mark.parametrize("restart", [True, False])
def test_a_reply_that_went_out_is_not_repeated(world, restart):
    """WhatsApp sent it, but Lumi never found out."""
    world.crash = True
    world.write("hola")
    world.wait(12)
    if restart:
        world.restart()
    world.wait(200)
    assert world.texts == ["respuesta 1"]
    assert world.replies()[0][3] is not None
    world.write("sigues ahí?")
    world.wait(30)
    assert world.texts == ["respuesta 1", "respuesta 2"]


def test_an_unsent_reply_goes_out_after_a_restart(world):
    world.write("hola")
    db.save_reply(
        world.path, db.pending(world.path), text="lista", model="m", cost=0.0, personality="v1"
    )
    world.restart()
    world.wait(30)
    assert world.texts == ["lista"]
    assert world.prompts == []


def test_an_unsent_reply_is_rewritten_if_there_are_newer_messages(world):
    world.waha_error = 500
    world.write("primero")
    world.wait(20)
    world.write("segundo")
    world.waha_error = None
    world.wait(60)
    assert world.texts == ["respuesta 2"]
    assert world.prompts[-1][1:] == [{"role": "user", "content": "primero\nsegundo"}]
    assert len(world.replies()) == 1


def test_says_once_that_the_model_is_down(world):
    world.model_error = CallFailed("HTTP 500")
    world.write("hola")
    world.wait(280)
    assert world.texts == []
    world.wait(100)
    assert world.texts == [NOTICE]
    world.restart()
    world.write("qué pasó?")
    world.wait(900)
    assert world.texts == [NOTICE]
    world.model_error = None
    world.wait(70)
    assert world.texts[1:] == [f"respuesta {len(world.prompts)}"]
    # The pending messages go last, so the model answers them and not the notice.
    assert world.prompts[-1][1:] == [
        {"role": "assistant", "content": NOTICE},
        {"role": "user", "content": "hola\nqué pasó?"},
    ]
    # A later outage is announced again.
    world.model_error = CallFailed("HTTP 500")
    world.write("y ahora?")
    world.wait(400)
    assert world.texts[2:] == [NOTICE]


@pytest.mark.parametrize("lid", [None, "100000000000001@lid"])
def test_recovers_the_messages_that_arrived_while_it_was_off(world, lid):
    world.lid = lid
    world.wait(1)
    world.write("hola")
    world.wait(30)
    for number in range(3):
        world.store(f"perdido {number}")
        world.now += 200
    world.restart()
    world.wait(30)
    assert world.texts == ["respuesta 1", "respuesta 2"]
    assert world.prompts[-1][-1]["content"] == "perdido 0\nperdido 1\nperdido 2"
    world.restart()
    world.wait(30)
    assert len(world.sent) == 2


def test_never_answers_what_was_there_before_linking(world):
    world.connected = False
    world.store("de hace un año", at=START - 31_536_000)
    world.restart()
    world.wait(60)
    world.connected = True
    world.lumi.connected()
    world.wait(60)
    assert world.sent == []
    # A reconnection recovers only what came after.
    world.store("nuevo")
    world.lumi.connected()
    world.wait(60)
    assert world.prompts[-1][1:] == [{"role": "user", "content": "nuevo"}]


def test_looks_again_for_missed_messages_if_waha_is_not_ready(world):
    world.wait(1)
    world.store("perdido")
    world.waha_error = 503
    world.restart()
    world.wait(30)
    world.waha_error = None
    world.wait(60)
    assert len(world.sent) == 1

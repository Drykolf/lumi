import itertools
import json
import sqlite3
import time

import httpx
import pytest

from lumi import db
from lumi.conversation import Conversation, build_prompt
from lumi.llm import MAIN, CallFailed, Reply
from lumi.personality import Personality
from lumi.whatsapp import Message, Waha

CHAT = "573000000001@c.us"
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
        self.while_thinking = []
        self.model_error = self.waha_error = None
        self.personality = Personality("v1.0.0", "Eres inventada.")
        self.waha = Waha("http://waha:3000", "made-up-key", httpx.MockTransport(self.receive))
        db.prepare(path)
        self.restart()

    def restart(self):
        self.lumi = Conversation(
            self.path, self, self.waha, lambda: self.personality, clock=lambda: self.now
        )

    def ask(self, messages):
        self.prompts.append(messages)
        self.now += 1
        if self.while_thinking:
            self.while_thinking.pop(0)()
        if self.model_error:
            raise self.model_error
        return Reply(f"respuesta {len(self.prompts)}", 0.0005)

    def receive(self, request):
        if self.waha_error:
            return httpx.Response(self.waha_error)
        self.sent.append(json.loads(request.content))
        return httpx.Response(201, json={})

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
            "content": "Eres inventada.\n\nFECHA Y HORA EN BOGOTÁ\n"
            "jueves 31 de diciembre de 2026, 21:05",
        },
        {"role": "user", "content": "[Jose envió un audio]"},
        {"role": "assistant", "content": "No puedo oírlo."},
        {"role": "user", "content": "[Jose envió una foto]\nmira esto"},
    ]


def test_the_thread_replies_and_survives_an_unexpected_error(world, monkeypatch, caplog):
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

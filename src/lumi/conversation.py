"""The conversation: waits for the owner to finish writing and replies once."""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx

from lumi import db
from lumi.llm import MAIN, CallFailed, DeepInfra
from lumi.personality import Personality
from lumi.whatsapp import Waha

log = logging.getLogger("uvicorn.error")

# Seconds without new messages before replying.
QUIET = 9
# Seconds before trying again when something fails.
RETRY = 60
# How many messages the model sees, counting both sides.
CONTEXT = 40

# Colombia has no daylight saving time.
BOGOTA = timezone(timedelta(hours=-5))
DAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MONTHS = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
).split()
NOTES = {
    "audio": "un audio",
    "image": "una foto",
    "sticker": "un sticker",
    "video": "un video",
    "document": "un documento",
    "location": "una ubicación",
    "contact": "un contacto",
    "poll": "una encuesta",
}


class Conversation:
    """Replies from a single thread, so there is never more than one reply at a time.

    What is pending lives in the database. Memory only holds when to act next.
    """

    def __init__(
        self,
        path: Path,
        model: DeepInfra,
        waha: Waha,
        load_personality: Callable[[], Personality | None],
        clock: Callable[[], float] = time.time,
    ):
        self.path = path
        self.model = model
        self.waha = waha
        self.load_personality = load_personality
        self.clock = clock
        self.personality = load_personality()
        self.wake_up = threading.Event()
        self.stopping = False
        # After a restart, the wait for pending messages starts over.
        self.last_message = clock()
        self.due = self.last_message + QUIET
        self.thread = threading.Thread(target=self.run, name="conversation", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopping = True
        self.wake_up.set()
        self.thread.join(timeout=5)

    def message_saved(self) -> None:
        """Start the wait over. Call it after saving each new message."""
        self.last_message = self.clock()
        self.due = self.last_message + QUIET
        self.wake_up.set()

    def run(self) -> None:
        while not self.stopping:
            self.wake_up.clear()
            try:
                wait = self.step()
            except Exception as error:
                # Only the type: the error's text could include private data.
                log.error("The conversation failed: %s", type(error).__name__)
                wait = self.retry_later()
            self.wake_up.wait(wait)

    def step(self) -> float | None:
        """Do what is due. Return the seconds until the next step, or None if idle."""
        wait = self.due - self.clock()
        if wait > 0:
            return wait
        try:
            draft = db.unsent_reply(self.path) or self.write_reply()
            if draft:
                self.send(draft)
        except (CallFailed, httpx.HTTPError) as error:
            detail = error if isinstance(error, CallFailed) else type(error).__name__
            log.error("Could not reply: %s", detail)
            return self.retry_later()
        wait = self.due - self.clock()
        return wait if wait > 0 else None

    def retry_later(self) -> float:
        self.due = self.clock() + RETRY
        return RETRY

    def write_reply(self) -> db.Draft | None:
        """Ask the model and save its reply. Return None if there is nothing to send."""
        pending = db.pending(self.path)
        if not pending:
            return None
        self.personality = self.personality or self.load_personality()
        if not self.personality:
            raise CallFailed("there is no personality")
        history = db.history(self.path, CONTEXT)
        reply = self.model.ask(build_prompt(self.personality.text, history, self.clock()))
        if self.clock() < self.due:
            log.info("Discarded a draft: a new message arrived.")
            return None
        if not reply.text:
            raise CallFailed("the model answered with an empty text")
        return db.save_reply(
            self.path,
            pending,
            text=reply.text,
            model=MAIN.name,
            cost=reply.cost,
            personality=self.personality.version,
        )

    def send(self, draft: db.Draft) -> None:
        self.waha.send_text(draft.chat_id, draft.text)
        delay = self.clock() - self.last_message
        db.mark_sent(self.path, draft.id, int(self.clock()), delay)
        log.info("Replied %.1f seconds after the last message.", delay)


def build_prompt(personality: str, history: list[db.Line], now: float) -> list[dict[str, str]]:
    # The personality goes first and never changes, so DeepInfra can cache it.
    messages = [
        {"role": "system", "content": f"{personality}\n\nFECHA Y HORA EN BOGOTÁ\n{describe(now)}"}
    ]
    for line in history:
        role = "assistant" if line.from_lumi else "user"
        content = line.text
        if line.attachment:
            content = f"[Jose envió {NOTES[line.attachment]}]\n{content}".strip()
        if messages[-1]["role"] == role:
            messages[-1]["content"] += f"\n{content}"
        else:
            messages.append({"role": role, "content": content})
    return messages


def describe(moment: float) -> str:
    """Write a date the way the personality does: in Spanish."""
    date = datetime.fromtimestamp(moment, UTC).astimezone(BOGOTA)
    month = MONTHS[date.month - 1]
    return f"{DAYS[date.weekday()]} {date.day} de {month} de {date.year}, {date:%H:%M}"

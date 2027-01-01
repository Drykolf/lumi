"""The conversation: waits for the owner to finish writing and replies once."""

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from lumi import changes, db, memory, review, search
from lumi.changes import BOGOTA, OWNER_CHAT
from lumi.llm import MAIN, CallFailed, DeepInfra
from lumi.personality import Personality
from lumi.whatsapp import Waha, read_message

log = logging.getLogger("uvicorn.error")

NEVER = float("inf")

# Seconds without new messages before showing "typing…" and before replying.
TYPING = 5
QUIET = 9
# Seconds before trying again when something fails.
RETRY = 60
# Seconds the model can be failing before Lumi says so.
OUTAGE = 300
NOTICE = "Se me cayó la conexión. Apenas vuelva te respondo."
# How many messages the model sees, counting both sides.
CONTEXT = 40
# How many memories she sees when asked for everything she knows.
EVERYTHING = 300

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


class NoPersonality(Exception):
    """Lumi has never been able to download her personality."""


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
        owner_phone: str,
        clock: Callable[[], float] = time.time,
    ):
        self.path = path
        self.model = model
        self.waha = waha
        self.load_personality = load_personality
        self.owner_phone = owner_phone
        self.clock = clock
        self.personality = load_personality()
        self.wake_up = threading.Event()
        self.stopping = False
        # After a restart, the wait for pending messages starts over.
        self.last_message = self.type_at = self.due = 0.0
        self.start_waiting()
        # Messages may have arrived while Lumi was off.
        self.catch_up_at = clock()
        # The chat where "typing…" is showing.
        self.typing_in: str | None = None
        # Whether erased text may still be in the database files. After a restart,
        # nobody knows, so they are cleaned once.
        self.must_clean = True
        # When the model started failing.
        self.failing_since: float | None = None
        self.thread = threading.Thread(target=self.run, name="conversation", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopping = True
        self.wake_up.set()
        self.thread.join(timeout=5)

    def message_saved(self) -> None:
        """Start the wait over. Call it after saving each new message."""
        self.start_waiting()
        self.wake_up.set()

    def connected(self) -> None:
        """Look for missed messages. Call it when WhatsApp connects."""
        self.catch_up_at = self.clock()
        self.wake_up.set()

    def start_waiting(self) -> None:
        self.last_message = self.clock()
        self.type_at = self.last_message + TYPING
        self.due = self.last_message + QUIET

    def run(self) -> None:
        while not self.stopping:
            self.wake_up.clear()
            try:
                wait = self.step()
            except Exception as error:
                # Only the type: the error's text could include private data.
                log.error("The conversation failed: %s", type(error).__name__)
                self.retry_later()
                wait = RETRY
            self.wake_up.wait(wait)

    def step(self) -> float | None:
        """Do what is due. Return the seconds until the next step, or None if idle."""
        if self.clock() >= self.catch_up_at:
            self.catch_up()
        self.update_typing()
        if self.clock() >= self.due:
            self.reply()
        now = self.clock()
        coming = [at for at in (self.catch_up_at, self.type_at, self.due) if now < at < NEVER]
        return min(coming) - now if coming else None

    def catch_up(self) -> None:
        """Save the messages that WAHA has and Lumi never received."""
        self.catch_up_at = NEVER
        if not self.owner_phone:
            return
        try:
            if not self.waha.is_connected():
                return  # WAHA sends a notice when it connects.
            since = db.linked_at(self.path, int(self.clock()))
            found = 0
            # WAHA joins the messages under the LID with those under the phone.
            chat_id = self.waha.lid_of(self.owner_phone) or f"{self.owner_phone}@c.us"
            for payload in self.waha.messages(chat_id, since, from_lumi=False):
                message = read_message(payload, self.owner_phone, self.waha)
                if message and db.save_message(self.path, message):
                    found += 1
        except httpx.HTTPError as error:
            log.warning("Could not look for missed messages: %s", type(error).__name__)
            self.catch_up_at = self.clock() + RETRY
            return
        if found:
            log.info("Recovered %d missed messages.", found)
            self.start_waiting()

    def update_typing(self) -> None:
        """Show or hide "typing…". A failure here never stops the reply."""
        pending = db.pending(self.path) if self.clock() >= self.type_at else None
        chat_id = pending.chat_id if pending else None
        if chat_id == self.typing_in:
            return
        before, self.typing_in = self.typing_in, chat_id
        try:
            if before:
                self.waha.set_typing(before, False)
            if chat_id:
                self.waha.mark_read(chat_id, db.pending_ids(self.path))
                self.waha.set_typing(chat_id, True)
        except httpx.HTTPError as error:
            log.warning('Could not update "typing…": %s', type(error).__name__)

    def reply(self) -> None:
        try:
            # A reply that is already here failed before, or a restart cut it off.
            draft = self.check_unsent() or self.write_reply()
            if draft:
                self.send(draft)
                self.add_missing_vectors()
                self.clean()
        except (CallFailed, NoPersonality, httpx.HTTPError) as error:
            detail = type(error).__name__ if isinstance(error, httpx.HTTPError) else error
            log.error("Could not reply: %s", detail)
            self.retry_later()

    def retry_later(self) -> None:
        if self.clock() < self.due:
            return  # A new message already started the wait over.
        self.due = self.clock() + RETRY
        # Without "typing…", because nobody knows when the reply will come.
        self.type_at = NEVER
        self.update_typing()

    def check_unsent(self) -> db.Draft | None:
        """Return the reply that still has to be sent, if there is one."""
        draft = db.unsent_reply(self.path)
        if not draft:
            return None
        # WhatsApp's clock can be slightly behind this one.
        sent = self.waha.messages(draft.chat_id, draft.saved_at - 5, from_lumi=True)
        if any((message.get("body") or "").strip() == draft.text for message in sent):
            log.info("The reply had already been sent.")
            self.mark_sent(draft)
            return None
        if db.pending(self.path):
            log.info("Discarded an unsent reply: there are newer messages.")
            db.discard_reply(self.path, draft.id)
            return None
        return draft

    def write_reply(self) -> db.Draft | None:
        """Ask the model and save its reply. Return None if there is nothing to send."""
        pending = db.pending(self.path)
        if not pending:
            return None
        self.personality = self.personality or self.load_personality()
        if not self.personality:
            raise NoPersonality("there is no personality")
        history = db.history(self.path, CONTEXT)
        started = self.clock()
        new = db.new_messages(self.path)
        aliases = memory.aliases(self.path, OWNER_CHAT)
        known = memory.memories(self.path, OWNER_CHAT, started)
        text = "\n".join(message.text for message in new)
        memories = search.choose(self.path, self.model.embed, text, known, aliases)
        shown = review.last_shown(self.path)
        decision = changes.decide(
            self.model.ask_json,
            # The new messages are the last ones of the history.
            before=history[: -len(new)],
            new=new,
            memories=memories,
            aliases=aliases,
            today=describe(started),
            now=started,
            shown=shown is not None,
        )
        outcome = self.review(decision, shown, new)
        notes = decision.notes + outcome.notes
        notes += [self.look_for(text, history) for text in decision.searches]
        if decision.everything:
            memories = known[-EVERYTHING:]
            notes.append(
                f"recuerdas {len(known)} cosas y aquí ves {len(memories)}; resúmelas por temas "
                "y ofrécele seguir con alguno"
            )
        wanted = decision.changes + outcome.changes
        if outcome.text and not notes:
            # Nothing else to say, so the model is not needed.
            cost = decision.cost + outcome.cost
            return self.save_draft(pending, outcome.text, "code", cost, wanted)
        if outcome.text:
            notes.append("lo de borrar o revisar se le dice aparte: no lo menciones")
        try:
            reply = self.model.ask(
                build_prompt(self.personality.text, history, started, memories, aliases, notes)
            )
            if not reply.text:
                raise CallFailed("the model answered with an empty text")
        except CallFailed:
            self.failing_since = self.failing_since or started
            if self.clock() - self.failing_since >= OUTAGE:
                self.send_notice(pending.chat_id)
            raise
        self.failing_since = None
        if self.clock() < self.due:
            log.info("Discarded a draft: a new message arrived.")
            return None
        text = f"{reply.text}\n\n{outcome.text}".strip()
        return self.save_draft(
            pending, text, MAIN.name, decision.cost + outcome.cost + reply.cost, wanted
        )

    def save_draft(
        self, pending: db.Pending, text: str, model: str, cost: float, wanted: list[dict[str, Any]]
    ) -> db.Draft | None:
        return db.save_reply(
            self.path,
            pending,
            text=text,
            model=model,
            cost=cost,
            personality=self.personality.version,
            memory_changes=json.dumps(wanted, ensure_ascii=False) if wanted else None,
        )

    def review(
        self, decision: changes.Decision, shown: review.Shown | None, new: list[db.NewMessage]
    ) -> review.Outcome:
        """Look for what to forget, show what was learned or follow the answer to a list."""
        if decision.answer and shown:
            outcome = review.answer(
                shown, *decision.answer, text="\n".join(message.text for message in new)
            )
            if decision.forget:
                outcome.notes.append("NO se borró lo otro que pidió olvidar: dile que lo repita")
            return outcome
        if decision.forget:
            return review.look_for(
                self.path, self.model.ask_json, self.model.embed, decision.forget, new
            )
        return review.show_proposals(self.path) if decision.learned else review.Outcome()

    def look_for(self, text: str, history: list[db.Line]) -> str:
        # The search doesn't include the notices.
        visible = sum(1 for line in history if line.text != NOTICE)
        found = search.old_messages(self.path, text, visible)
        if not found:
            return f"se buscó «{text}» en los mensajes viejos y NO apareció nada"
        return (
            f"se buscó «{text}» en los mensajes viejos. Esto es lo más parecido y puede no ser "
            f"lo que pregunta; si no lo es, dile que no aparece. {' / '.join(found)}"
        )

    def clean(self) -> None:
        if not self.must_clean:
            return
        try:
            db.clean(self.path)
            self.must_clean = False
        except sqlite3.Error as error:
            log.warning("Could not clean the database, will try again: %s", type(error).__name__)

    def add_missing_vectors(self) -> None:
        try:
            search.add_missing_vectors(self.path, self.model.embed)
        except CallFailed as error:
            # They are found by words until the next attempt.
            log.warning("Could not calculate the vectors: %s", error)

    def send_notice(self, chat_id: str) -> None:
        # Saved first: missing a notice is better than repeating it.
        if db.save_notice(self.path, NOTICE):
            self.waha.send_text(chat_id, NOTICE)
            log.info("Told the owner that the model is down.")

    def send(self, draft: db.Draft) -> None:
        self.waha.send_text(draft.chat_id, draft.text)
        # WhatsApp hides "typing…" by itself when the message arrives.
        self.typing_in = None
        self.mark_sent(draft)

    def mark_sent(self, draft: db.Draft) -> None:
        delay = self.clock() - self.last_message
        db.mark_sent(self.path, draft.id, int(self.clock()), delay, self.apply)
        log.info("Replied %.1f seconds after the last message.", delay)

    def apply(
        self, connection: sqlite3.Connection, pending: str, reply_id: int, now: int
    ) -> str | None:
        """Change the memory as the reply says. Return the list it shows, if any."""
        wanted = json.loads(pending)
        changes.apply(connection, wanted)
        waiting = None
        for change in wanted:
            if change["do"] == "show":
                waiting = json.dumps({"kind": change["kind"], "items": change["items"]})
            elif change["do"] == "review":
                review.apply_review(connection, change)
            elif change["do"] == "forget":
                # The last one, because it also erases this conversation.
                review.forget(connection, change, reply_id, now)
                self.must_clean = True
        return waiting


def build_prompt(
    personality: str,
    history: list[db.Line],
    now: float,
    memories: Sequence[memory.Memory] = (),
    aliases: Sequence[memory.Alias] = (),
    notes: Sequence[str] = (),
) -> list[dict[str, str]]:
    # From what changes least to what changes most, so DeepInfra can cache the start.
    remembered = changes.describe_all([f"- {changes.describe(item)}" for item in memories], aliases)
    messages = [
        {
            "role": "system",
            "content": f"{personality}\n\n{remembered}\n\nFECHA Y HORA EN BOGOTÁ\n{describe(now)}",
        }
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
    if notes:
        # At the end, because in the first message Lumi ignored it and said that
        # something was done when it was not.
        messages[-1]["content"] += (
            f"\n\n[Resultado real de la memoria, no lo escribió Jose: {'; '.join(notes)}]"
        )
    return messages


def describe(moment: float) -> str:
    """Write a date the way the personality does: in Spanish."""
    return f"{changes.describe_day(moment)}, {datetime.fromtimestamp(moment, BOGOTA):%H:%M}"

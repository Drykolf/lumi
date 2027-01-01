"""Lists that Lumi shows and the owner answers: what to forget and what she learned.

The code writes these texts, not the model: when the model wrote them, it said
that something was erased when it was only being asked about. An answer is only
valid for the list in the last reply. The list is kept there with numbers, not
with its texts, so it leaves no copy of what is forgotten.
"""

import json
import logging
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lumi import db, search
from lumi.changes import describe_day, simplify
from lumi.llm import CallFailed

log = logging.getLogger("uvicorn.error")

# Proposals shown at once.
PROPOSALS = 10
# What the model checks to decide what to forget.
MEMORIES = 80
MATCHES = 30
AROUND = 6
# How many of the messages are shown before erasing them, and how much of each.
SAMPLES = 5
EXCERPT = 90

# What a permission to erase can say, besides numbers.
ERASE = re.compile(r"\b(borra|elimina|olvida|quita)")
PERMISSION = set(
    "si sip claro dale hazlo hagale listo ok okay bueno confirmo confirmado seguro adelante de "
    "una por favor porfa porfis gracias todo todos todas eso esos ambos ambas ya menos excepto "
    "salvo solo la las el los lo y no deja dejala primera segunda tercera cuarta quinta ultima "
    "uno dos tres cuatro cinco lumi".split()
)

INSTRUCTIONS = """\
Jose pidió olvidar algo. Eliges qué hay que borrar para que no quede rastro de eso. Respondes \
solo JSON. Primero, en "analisis", dices en una frase qué hay en las listas sobre eso, o que no \
hay nada. Después pones los números de cada lista.

Eliges lo que trata de eso o lo revela, aunque no lo nombre: por ejemplo, la respuesta a una \
pregunta sobre eso. No eliges lo que trata de otra cosa, aunque comparta una palabra, una \
persona o una fecha. Si nada trata de eso, las listas van vacías."""
NUMBERS = {"type": "array", "items": {"type": "integer"}}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["analisis", "recuerdos", "apodos", "mensajes"],
    "properties": {
        "analisis": {"type": "string"},
        "recuerdos": NUMBERS,
        "apodos": NUMBERS,
        "mensajes": NUMBERS,
    },
}


@dataclass(frozen=True)
class Shown:
    """A list in a reply. Each item has the numbers of what it stands for."""

    kind: str
    items: list[dict[str, list[int]]]
    # The reply that has it, once it is sent.
    reply_id: int | None = None


@dataclass(frozen=True)
class Outcome:
    """What to do and say after looking for something or after an answer."""

    text: str = field(default="", repr=False)
    changes: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cost: float = 0.0


def last_shown(path: Path) -> Shown | None:
    """Return the list in the last reply, if it had one."""
    with closing(db.connect(path)) as connection:
        row = connection.execute(
            "SELECT id, memory_changes FROM replies WHERE sent_at IS NOT NULL "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row or not row[1]:
        return None
    shown = json.loads(row[1])
    return Shown(shown["kind"], shown["items"], row[0])


def show(kind: str, items: list[dict[str, list[int]]]) -> dict[str, Any]:
    return {"do": "show", "kind": kind, "items": items}


def show_proposals(path: Path) -> Outcome:
    with closing(db.connect(path)) as connection:
        rows = connection.execute(
            """
            SELECT new.id, new.text, old.text
            FROM memories AS new LEFT JOIN memories AS old ON old.id = new.replaces
            WHERE new.status = 'proposed' ORDER BY new.id
            """
        ).fetchall()
    if not rows:
        return Outcome(notes=["no hay nada aprendido por tu cuenta que esté sin revisar"])
    lines = ["Esto es lo que aprendí:"]
    for number, (_, text, before) in enumerate(rows[:PROPOSALS], 1):
        lines.append(f"{number}. {text}" + (f" (antes: {before})" if before else ""))
    if len(rows) > PROPOSALS:
        lines.append(f"Quedan {len(rows) - PROPOSALS} más para después.")
    lines.append("¿Cuáles dejo? Puedes decirme, por ejemplo, «todas menos la 3».")
    items = [{"memories": [row[0]]} for row in rows[:PROPOSALS]]
    return Outcome("\n".join(lines), [show("proposals", items)])


def is_clear(text: str) -> bool:
    """Tell whether a text can be a permission to erase.

    The model decides what the owner means, but it once took "jaja sí, qué viaje
    tan bueno" as a yes, and erasing can't be undone.
    """
    if "?" in text:
        return False
    plain = simplify(text)
    return bool(ERASE.search(plain)) or all(
        word in PERMISSION or word.isdigit() for word in re.findall(r"\w+", plain)
    )


def answer(shown: Shown, accepted: list[int], refused: list[int], text: str) -> Outcome:
    """Turn the owner's answer into changes. What he doesn't name stays as it is."""
    refused = [n for n in refused if 1 <= n <= len(shown.items)]
    accepted = [n for n in accepted if 1 <= n <= len(shown.items) and n not in refused]
    chosen = [shown.items[n - 1] for n in sorted(set(accepted))]
    if shown.kind == "proposals":
        rejected = [shown.items[n - 1] for n in sorted(set(refused))]
        if not chosen and not rejected:
            return Outcome(notes=["NO se aprobó ni se descartó nada: no quedó claro cuáles"])
        change = {"do": "review", "approved": gather(chosen, "memories")}
        change["rejected"] = gather(rejected, "memories")
        note = f"quedaron {len(chosen)} recuerdos aprobados y {len(rejected)} descartados"
        return Outcome(changes=[change], notes=[note])
    if chosen and not is_clear(text):
        # The list keeps waiting.
        return Outcome(
            changes=[show(shown.kind, shown.items)],
            notes=["todavía NO se borró nada; si de verdad quiere borrarlo, que diga solo «sí»"],
        )
    if not chosen:
        return Outcome(notes=["NO se borró nada, todo sigue guardado"])
    erased = {key: gather(chosen, key) for key in ("memories", "aliases", "messages", "replies")}
    counts = [
        count(len(erased["memories"]), "recuerdo"),
        count(len(erased["aliases"]), "apodo"),
        count(len(erased["messages"]) + len(erased["replies"]), "mensaje"),
    ]
    return Outcome(
        f"Listo, borré {join([text for text in counts if text])}. "
        "En WhatsApp los mensajes siguen ahí; esos los borras tú.",
        [{"do": "forget", "shown_in": shown.reply_id, **erased}],
    )


def gather(items: list[dict[str, list[int]]], key: str) -> list[int]:
    return [number for item in items for number in item.get(key, [])]


def count(number: int, name: str) -> str:
    return f"{number} {name}{'s' if number != 1 else ''}" if number else ""


def join(texts: list[str]) -> str:
    return " y ".join([", ".join(texts[:-1]), texts[-1]] if len(texts) > 1 else texts)


def look_for(
    path: Path,
    ask: Callable[..., tuple[Any, float]],
    embed: search.Embed,
    wanted: str,
    new: list[db.NewMessage],
) -> Outcome:
    """Find what has to be erased to forget something, and ask before doing it."""
    with closing(db.connect(path)) as connection:
        memories = connection.execute("SELECT id, text FROM memories ORDER BY id").fetchall()
        aliases = connection.execute(
            "SELECT aliases.id, alias || ' es ' || name FROM aliases "
            "JOIN people ON people.id = person_id ORDER BY aliases.id"
        ).fetchall()
        sources = connection.execute(
            "SELECT memory_id, message_id, reply_id FROM memory_sources "
            "JOIN messages ON messages.id = message_id WHERE messages.forgotten_at IS NULL"
        ).fetchall()
    pending = {message.id for message in new}
    lines = [
        line for line in db.said(path) if line.text and (line.from_lumi or line.id not in pending)
    ]
    if len(memories) > MEMORIES:
        order = search.rank_texts(path, embed, wanted, memories)[:MEMORIES]
        memories = [memories[n] for n in sorted(order)]
    scores = search.score_words(search.words(wanted), [search.words(line.text) for line in lines])
    best = sorted(scores, key=lambda n: (-scores[n], -n))[:MATCHES]
    near = search.with_neighbors(best, len(lines), AROUND)
    try:
        found, cost = ask(
            [
                {"role": "system", "content": INSTRUCTIONS},
                {
                    "role": "user",
                    "content": f"LO QUE PIDIÓ\n{' '.join(message.text for message in new)}\n"
                    f"Tema: {wanted}\n\nRECUERDOS\n{number_all(memories)}\n\n"
                    f"APODOS\n{number_all(aliases)}\n\nMENSAJES\n"
                    + number_all([(n, f"{who(lines[n])}: {lines[n].text}") for n in near]),
                },
            ],
            SCHEMA,
        )
        memories = [row for row in memories if row[0] in found["recuerdos"]]
        aliases = [row for row in aliases if row[0] in found["apodos"]]
        picked = {(lines[n].from_lumi, lines[n].id) for n in near if n in found["mensajes"]}
    except (CallFailed, KeyError, TypeError) as error:
        log.error("Could not look for what to forget: %s", type(error).__name__)
        return Outcome(notes=["NO se borró nada: falló la búsqueda de lo que hay que olvidar"])
    # Where a memory came from, and what Lumi answered then, say the same thing.
    for memory_id, message_id, reply_id in sources:
        if memory_id in {row[0] for row in memories}:
            picked |= {(False, message_id), (True, reply_id)}
    # Lumi's answer to a message usually repeats what it said.
    answers = db.answers(path)
    picked |= {(True, answers.get(number)) for from_lumi, number in picked if not from_lumi}
    said = [line for line in lines if (line.from_lumi, line.id) in picked]
    if not (memories or aliases or said):
        return Outcome(notes=["NO se borró nada: no hay nada guardado sobre eso"], cost=cost)
    return Outcome(*ask_to_forget(memories, aliases, said), cost=cost)


def ask_to_forget(
    memories: list[tuple[int, str]], aliases: list[tuple[int, str]], said: list[db.Said]
) -> tuple[str, list[dict[str, Any]]]:
    items: list[dict[str, list[int]]] = []
    lines = ["Esto es lo que encontré:"]
    for key, rows in (("memories", memories), ("aliases", aliases)):
        for number, text in rows:
            items.append({key: [number]})
            lines.append(f"{len(items)}. {text}")
    if said:
        items.append(
            {
                "messages": [line.id for line in said if not line.from_lumi],
                "replies": [line.id for line in said if line.from_lumi],
            }
        )
        lines.append(f"{len(items)}. {count(len(said), 'mensaje')} de esta conversación:")
        for line in said[:SAMPLES]:
            short = line.text.replace("\n", " ")
            short = short[:EXCERPT] + ("…" if len(short) > EXCERPT else "")
            lines.append(f"   {describe_day(line.sent_at)}, {who(line)}: «{short}»")
        if len(said) > SAMPLES:
            lines.append(f"   y {len(said) - SAMPLES} más.")
    lines.append("¿Lo borro? No se puede deshacer. Dime «sí», o cuáles no.")
    return "\n".join(lines), [show("forget", items)]


def who(line: db.Said) -> str:
    return "Lumi" if line.from_lumi else "Jose"


def number_all(rows: list[tuple[int, str]]) -> str:
    return "\n".join(f"[{number}] {text}" for number, text in rows) or "(nada)"


def apply_review(connection: sqlite3.Connection, change: dict[str, Any]) -> None:
    for memory_id in change["approved"]:
        connection.execute(
            "UPDATE memories SET status = 'replaced' WHERE status = 'active' AND id = "
            "(SELECT replaces FROM memories WHERE id = ? AND status = 'proposed')",
            (memory_id,),
        )
    for status, numbers in (("active", change["approved"]), ("rejected", change["rejected"])):
        connection.executemany(
            "UPDATE memories SET status = ? WHERE id = ? AND status = 'proposed'",
            [(status, number) for number in numbers],
        )


def forget(connection: sqlite3.Connection, change: dict[str, Any], reply_id: int, now: int) -> None:
    """Erase what was confirmed, and also the request, the list and the answer."""
    turns = [change["shown_in"], reply_id]
    replies = [*change["replies"], *turns]
    messages = change["messages"] + [
        row[0]
        for turn in turns
        for row in connection.execute("SELECT id FROM messages WHERE reply_id = ?", (turn,))
    ]
    values = {
        "memories": json.dumps(change["memories"]),
        "aliases": json.dumps(change["aliases"]),
        "messages": json.dumps(messages),
        "replies": json.dumps(replies),
        "now": now,
    }
    # With their earlier versions.
    versions = [
        row[0]
        for row in connection.execute(
            """
            WITH RECURSIVE version (id) AS (
                SELECT value FROM json_each(:memories)
                UNION
                SELECT replaces FROM memories JOIN version USING (id) WHERE replaces IS NOT NULL
            )
            SELECT id FROM version
            """,
            values,
        )
    ]
    values["memories"] = json.dumps(versions)
    for statement in (
        "UPDATE memories SET replaces = NULL "
        "WHERE replaces IN (SELECT value FROM json_each(:memories))",
        "DELETE FROM memories WHERE id IN (SELECT value FROM json_each(:memories))",
        "DELETE FROM aliases WHERE id IN (SELECT value FROM json_each(:aliases))",
        "UPDATE memory_sources SET quote = NULL "
        "WHERE message_id IN (SELECT value FROM json_each(:messages))",
        # The rows stay, so WAHA can't bring the messages back.
        "UPDATE messages SET text = '', forgotten_at = :now "
        "WHERE id IN (SELECT value FROM json_each(:messages))",
        "UPDATE replies SET text = '', memory_changes = NULL, forgotten_at = :now "
        "WHERE id IN (SELECT value FROM json_each(:replies))",
        # Nobody needs the name of someone about whom nothing is left.
        "DELETE FROM people WHERE NOT is_owner "
        "AND id NOT IN (SELECT person_id FROM memories WHERE person_id IS NOT NULL) "
        "AND id NOT IN (SELECT person_id FROM aliases) "
        "AND id NOT IN (SELECT person_id FROM chats WHERE person_id IS NOT NULL)",
    ):
        connection.execute(statement, values)

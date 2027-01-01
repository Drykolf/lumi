"""What the owner asks Lumi to remember or correct.

A separate call to the model decides it before Lumi writes her reply. With tools,
she copied her own earlier "anotado" from the conversation and saved nothing.
The changes wait with the reply and are applied when it is sent.
"""

import logging
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from lumi import db
from lumi.llm import CallFailed
from lumi.memory import Alias, Memory
from lumi.whatsapp import HIDDEN

log = logging.getLogger("uvicorn.error")

# Colombia has no daylight saving time.
BOGOTA = timezone(timedelta(hours=-5))
# How many earlier messages help to understand what is being asked.
CONTEXT = 8
OWNER_CHAT = 1
# Characters that the pinned memories can add up to, because they go in every reply.
PROFILE = 4000
DAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MONTHS = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
).split()

INSTRUCTIONS = """\
Decides qué tiene que hacer la memoria de Lumi con los MENSAJES NUEVOS de Jose. Lo anterior es \
solo contexto: ya se atendió. Respondes solo JSON.

Primero, en "analisis", dices en una frase qué pide o pregunta y, si pregunta por algo de su \
vida, si la respuesta exacta está a la vista. Después, en "cambios", pones una acción por cada \
cosa, o la lista vacía si ninguna aplica.

ACCIONES
- guardar: pide expresamente recordar, anotar o tener en cuenta algo, o dice que un recuerdo \
de la lista cambió o está mal. "texto" es el dato completo en tercera persona, entendible sin \
ver la conversación y con fechas exactas en vez de "mañana" o "el jueves". Si corrige un \
recuerdo, "numero" es el de ese recuerdo.
- apodo: explica quién es alguien a quien llama por un apodo. "texto" es el apodo y "persona", \
quién es. "corrige" es true si el apodo estaba asignado a otra persona por error.
- compartir: dice que un recuerdo de la lista se puede usar en el grupo. "numero" es el de ese \
recuerdo.
- olvidar: pide olvidar o borrar algo. "texto" es qué, con los nombres que menciona y sinónimos.
- mostrar: pregunta en general qué sabes o recuerdas de él.
- aprendido: pregunta qué aprendiste, como "qué aprendiste?" o "qué has aprendido de mí?".
- buscar: pregunta por un nombre, un dato o algo que contó, hizo o le pasó antes, como "cómo se \
llamaba", "cuánto era" o "te acuerdas de", y la respuesta exacta no está en LO QUE RECUERDAS ni \
en la conversación. Ante la duda, busca. "texto" son de 3 a 8 palabras sueltas que pudieron \
aparecer en esos mensajes: los nombres que menciona y sinónimos. No busques si pide una \
opinión, un consejo o un dato que no es de su vida.

Contar algo del día, opinar o bromear no es pedir que se recuerde. Nombrar a alguien por un \
apodo que ya está en la lista tampoco.

LOS DEMÁS CAMPOS
- persona: de quién trata, por su nombre, si no es de Jose. Si es de Jose, null.
- tipo: "suceso" si pasó un día concreto, "pendiente" si está por hacer o por pasar una sola \
vez, "dato" para lo demás, incluido lo que se repite.
- fecha: el día del suceso o del pendiente, como 2027-01-31, o null.
- fijo: true solo si dice cómo quiere que Lumi le hable o lo trate siempre.
- para_grupo: true solo si Jose dice que eso lo puede saber cualquiera o usarse en el grupo.
- es_clave: true si es una contraseña, un PIN, un código de acceso o un dato bancario.
- mensajes: los números de los mensajes nuevos donde está lo que pide."""


# Only when the last reply had a list. Otherwise a "sí" could erase something.
ANSWER = """

Lumi ACABA de mostrar una lista numerada y espera respuesta. Hay una acción más:
- responder: acepta o rechaza lo de esa lista. "si" son los números que acepta que se borren o \
se dejen, según lo que preguntó Lumi, y "no", los demás que menciona o descarta. Un «sí» a secas \
acepta todos; un «no» a secas los rechaza todos; «todas menos la 3» acepta las demás y rechaza \
la 3. Si pregunta algo de la lista, duda o habla de otra cosa, no es una respuesta."""


def optional(kind: str) -> dict[str, Any]:
    return {"type": [kind, "null"]}


FIELDS = {
    "accion": {
        "type": "string",
        "enum": ["guardar", "apodo", "compartir", "olvidar", "buscar", "mostrar", "aprendido"],
    },
    "texto": {"type": "string"},
    "numero": optional("integer"),
    "persona": optional("string"),
    "corrige": {"type": "boolean"},
    "tipo": {"type": "string", "enum": ["dato", "suceso", "pendiente"]},
    "fecha": optional("string"),
    "fijo": {"type": "boolean"},
    "para_grupo": {"type": "boolean"},
    "es_clave": {"type": "boolean"},
    "mensajes": {"type": "array", "items": {"type": "integer"}},
}
NUMBERS = {"type": "array", "items": {"type": "integer"}}


def build_schema(with_answer: bool) -> dict[str, Any]:
    fields = dict(FIELDS)
    if with_answer:
        actions = [*FIELDS["accion"]["enum"], "responder"]
        fields |= {"accion": {"type": "string", "enum": actions}, "si": NUMBERS, "no": NUMBERS}
    item = {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["analisis", "cambios"],
        "properties": {"analisis": {"type": "string"}, "cambios": {"type": "array", "items": item}},
    }


KINDS = {"dato": "fact", "suceso": "event", "pendiente": "task"}


@dataclass(frozen=True)
class Decision:
    """The changes to apply when the reply is sent, and what Lumi can say about them."""

    changes: list[dict[str, Any]]
    notes: list[str]
    # Words to look for in the old messages.
    searches: list[str] = field(default_factory=list)
    # What to forget, once the owner confirms it.
    forget: str = ""
    # The numbers accepted and refused from the list in the last reply.
    answer: tuple[list[int], list[int]] | None = None
    # Whether the owner asked for everything she knows, or for what she learned.
    everything: bool = False
    learned: bool = False
    cost: float = 0.0


def decide(
    ask: Callable[..., tuple[Any, float]],
    *,
    before: list[db.Line],
    new: list[db.NewMessage],
    memories: list[Memory],
    aliases: list[Alias],
    today: str,
    now: float,
    shown: bool = False,
) -> Decision:
    """Ask the model what the owner wants to change, and check its answer."""
    if not any(message.text for message in new):
        return Decision([], [])
    earlier = "\n".join(
        f"{'Lumi' if line.from_lumi else 'Jose'}: {line.text or '[un archivo]'}"
        for line in before[-CONTEXT:]
    )
    latest = "\n".join(
        f"[{number}] {message.text or '[un archivo]'}" for number, message in enumerate(new, 1)
    )
    numbered = [f"[{memory.id}] {describe(memory)}" for memory in memories]
    instructions = INSTRUCTIONS + (ANSWER if shown else "")
    messages = [
        {
            "role": "system",
            "content": f"{instructions}\n\n{describe_all(numbered, aliases)}\n\nHOY\n{today}",
        },
        {
            "role": "user",
            "content": f"ANTES\n{earlier or '(nada)'}\n\nMENSAJES NUEVOS DE JOSE\n{latest}",
        },
    ]
    try:
        answer, cost = ask(messages, build_schema(shown))
        return check(answer["cambios"], new, memories, aliases, now, cost)
    except (CallFailed, KeyError, TypeError, ValueError, AttributeError) as error:
        # Lumi can still talk. If the model is down, her reply will fail too.
        log.error("Could not decide the changes to memory: %s", type(error).__name__)
        return Decision([], ["la memoria falló; si Jose pidió guardar o corregir algo, NO se hizo"])


def check(
    wanted: list[dict[str, Any]],
    new: list[db.NewMessage],
    memories: list[Memory],
    aliases: list[Alias],
    now: float,
    cost: float,
) -> Decision:
    """Keep only the changes that can be made, and explain the others."""
    known = {memory.id: memory for memory in memories}
    texts = {simplify(memory.text) for memory in memories}
    changes: list[dict[str, Any]] = []
    notes: list[str] = []
    searches: list[str] = []
    forget: list[str] = []
    answer = None
    profile = sum(len(memory.text) for memory in memories if memory.pinned)
    for item in wanted:
        action, text = item["accion"], item["texto"].strip()
        person = (item["persona"] or "").strip() or None
        if person and simplify(person) == "jose":
            person = None
        target = known.get(item["numero"])
        sources = [new[n - 1].id for n in item["mensajes"] if 1 <= n <= len(new)]
        if action == "buscar":
            if text:
                searches.append(text)
            continue
        if action in ("mostrar", "aprendido"):
            continue
        if action == "responder":
            answer = (item["si"], item["no"])
            continue
        if action == "olvidar":
            forget.append(text)
            continue
        if item["es_clave"] or HIDDEN in text:
            notes.append("NO se guardó una clave o un dato bancario: eso nunca se guarda")
        elif action == "compartir":
            if target:
                changes.append({"do": "share", "memory": target.id})
                notes.append(f"ya se puede usar en el grupo: «{target.text}»")
            else:
                notes.append("NO se compartió nada: no está claro cuál recuerdo es")
        elif not text:
            notes.append("NO se guardó nada: no está claro qué hay que guardar")
        elif action == "apodo":
            if not person:
                notes.append(f"NO se guardó el apodo «{text}»: falta saber de quién es")
                continue
            others = owners(text, aliases) - {simplify(person)}
            changes.append(
                {
                    "do": "alias",
                    "alias": text,
                    "person": person,
                    "corrects": item["corrige"],
                    "shared": item["para_grupo"],
                }
            )
            notes.append(f"guardado: «{text}» es {person}")
            if others and not item["corrige"]:
                notes.append(f"ojo: «{text}» también es el apodo de otra persona")
        elif person and len(owners(person, aliases)) > 1:
            notes.append(f"NO se guardó: «{person}» es el apodo de varias personas, pregunta cuál")
        elif simplify(text) in texts:
            notes.append(f"ya lo recordabas: «{text}»")
        else:
            texts.add(simplify(text))
            kind, happened_on, expires_at = place_in_time(item["tipo"], item["fecha"], now)
            pinned = item["fijo"] and profile + len(text) <= PROFILE
            if pinned:
                profile += len(text)
            changes.append(
                {
                    "do": "save",
                    "text": text,
                    "person": person,
                    "kind": kind,
                    "happened_on": happened_on,
                    "expires_at": expires_at,
                    "pinned": pinned,
                    "shared": item["para_grupo"],
                    "replaces": target.id if target else None,
                    "sources": sources or [message.id for message in new],
                }
            )
            notes.append(
                f"corregido: «{target.text}» pasa a ser «{text}»"
                if target
                else f"guardado: «{text}»"
            )
    actions = {item["accion"] for item in wanted}
    return Decision(
        changes,
        notes,
        searches,
        forget=" ".join(forget).strip(),
        answer=answer,
        everything="mostrar" in actions,
        learned="aprendido" in actions,
        cost=cost,
    )


def place_in_time(kind: str, day: str | None, now: float) -> tuple[str, str | None, int | None]:
    """Return the kind, the day and when it stops being used. Tasks last until their day ends."""
    try:
        when = date.fromisoformat(day or "")
    except ValueError:
        when = None
    if when is None or kind == "dato":
        return KINDS[kind], None, None
    if kind == "pendiente":
        end = datetime.combine(when, time(), BOGOTA) + timedelta(days=1)
        if end.timestamp() > now:
            return "task", when.isoformat(), int(end.timestamp())
    return "event", when.isoformat(), None


def apply(connection: sqlite3.Connection, changes: list[dict[str, Any]]) -> None:
    for change in changes:
        if change["do"] == "save":
            save_memory(connection, change)
        elif change["do"] == "alias":
            save_alias(connection, change)
        elif change["do"] == "share":
            connection.execute(
                "UPDATE memories SET scope = "
                "CASE WHEN person_id IN (SELECT id FROM people WHERE NOT is_owner) "
                "THEN 'person' ELSE 'everyone' END WHERE id = ?",
                (change["memory"],),
            )


def save_memory(connection: sqlite3.Connection, change: dict[str, Any]) -> None:
    person_id = find_or_add_person(connection, change["person"])
    pinned = change["pinned"]
    if change["replaces"]:
        old = connection.execute(
            "SELECT person_id, pinned FROM memories WHERE id = ?", (change["replaces"],)
        ).fetchone()
        if old:
            person_id = person_id if change["person"] else old[0]
            pinned = pinned or old[1]
            connection.execute(
                "UPDATE memories SET status = 'replaced' WHERE id = ?", (change["replaces"],)
            )
    memory_id = connection.execute(
        """
        INSERT INTO memories (text, person_id, chat_id, scope, kind, pinned, status, requested,
            happened_on, expires_at, replaces)
        VALUES (?, ?, ?, ?, ?, ?, 'active', 1, ?, ?, ?)
        """,
        (
            change["text"],
            person_id,
            OWNER_CHAT,
            scope(connection, person_id, change["shared"]),
            change["kind"],
            pinned,
            change["happened_on"],
            change["expires_at"],
            change["replaces"],
        ),
    ).lastrowid
    connection.executemany(
        "INSERT OR IGNORE INTO memory_sources (memory_id, message_id, quote) "
        "SELECT ?, id, text FROM messages WHERE id = ?",
        [(memory_id, message_id) for message_id in change["sources"]],
    )


def save_alias(connection: sqlite3.Connection, change: dict[str, Any]) -> None:
    person_id = find_or_add_person(connection, change["person"])
    shared = scope(connection, person_id, change["shared"])
    for alias_id, alias, owner in connection.execute(
        "SELECT id, alias, person_id FROM aliases"
    ).fetchall():
        if simplify(alias) != simplify(change["alias"]):
            continue
        if owner == person_id:
            if change["shared"]:
                connection.execute("UPDATE aliases SET scope = ? WHERE id = ?", (shared, alias_id))
            return
        if change["corrects"]:
            connection.execute("DELETE FROM aliases WHERE id = ?", (alias_id,))
    connection.execute(
        "INSERT INTO aliases (alias, person_id, chat_id, scope) VALUES (?, ?, ?, ?)",
        (change["alias"], person_id, OWNER_CHAT, shared),
    )


def scope(connection: sqlite3.Connection, person_id: int, shared: bool) -> str:
    """What is said in private stays private unless the owner says otherwise."""
    if not shared:
        return "private"
    is_owner = connection.execute(
        "SELECT is_owner FROM people WHERE id = ?", (person_id,)
    ).fetchone()[0]
    return "everyone" if is_owner else "person"


def find_or_add_person(connection: sqlite3.Connection, name: str | None) -> int:
    """Find a person by name or nickname, or add them. Without a name, it is the owner."""
    if not name:
        return connection.execute("SELECT id FROM people WHERE is_owner").fetchone()[0]
    for query in ("SELECT id, name FROM people", "SELECT person_id, alias FROM aliases"):
        for person_id, known in connection.execute(query):
            if simplify(known) == simplify(name):
                return person_id
    return connection.execute("INSERT INTO people (name) VALUES (?)", (name,)).lastrowid


def owners(name: str, aliases: list[Alias]) -> set[str]:
    """Return who has this nickname."""
    return {simplify(item.name) for item in aliases if simplify(item.alias) == simplify(name)}


def simplify(text: str) -> str:
    """Leave out accents, capitals and the final period, to compare texts."""
    plain = unicodedata.normalize("NFD", text.casefold().strip().rstrip("."))
    return "".join(letter for letter in plain if not unicodedata.combining(letter))


def describe_day(moment: float) -> str:
    """Write a date in Spanish, the way the personality does."""
    day = datetime.fromtimestamp(moment, BOGOTA)
    return f"{DAYS[day.weekday()]} {day.day} de {MONTHS[day.month - 1]} de {day.year}"


def describe(memory: Memory) -> str:
    if memory.kind == "task":
        return f"{memory.text} (pendiente{f', {memory.happened_on}' if memory.happened_on else ''})"
    return f"{memory.text} ({memory.happened_on})" if memory.happened_on else memory.text


def describe_all(memories: list[str], aliases: list[Alias]) -> str:
    """Write the memories and the nicknames the way the prompts show them."""
    text = "LO QUE RECUERDAS\n" + ("\n".join(memories) or "Todavía nada.")
    if aliases:
        text += "\n\nAPODOS\n" + "\n".join(f"{item.alias} es {item.name}" for item in aliases)
    return text

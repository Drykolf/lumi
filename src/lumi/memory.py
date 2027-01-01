"""What Lumi remembers, and where she is allowed to use it."""

import json
from collections.abc import Collection
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from lumi import db

# The owner's private chat sees everything. A group sees only what its scope
# allows. Any other chat, known or not, sees nothing. This is decided here and
# not in the prompt, so the model never receives what it must not tell.
ALLOWED = """
(
    EXISTS (
        SELECT 1 FROM chats JOIN people ON people.id = chats.person_id
        WHERE chats.id = :chat AND chats.kind = 'private' AND people.is_owner
    )
    OR (
        EXISTS (SELECT 1 FROM chats WHERE id = :chat AND kind = 'group')
        AND (
            item.scope = 'everyone'
            OR (item.scope = 'chat' AND item.chat_id = :chat)
            OR (
                item.scope = 'person'
                AND item.person_id IN (SELECT value FROM json_each(:present))
            )
        )
    )
)
"""


@dataclass(frozen=True)
class Memory:
    id: int
    # repr=False keeps what people told Lumi out of the logs.
    text: str = field(repr=False)
    person_id: int | None
    kind: str
    # The day of an event or a task, as 2027-01-31.
    happened_on: str | None
    pinned: bool


@dataclass(frozen=True)
class Alias:
    alias: str = field(repr=False)
    person_id: int
    name: str = field(repr=False)


def memories(path: Path, chat: int, now: float, present: Collection[int] = ()) -> list[Memory]:
    """Return the memories in use that this chat may see, oldest first.

    The chat is its number in our table, not WhatsApp's. In a group, `present`
    has the people who are in it.
    """
    with closing(db.connect(path)) as connection:
        rows = connection.execute(
            f"""
            SELECT id, text, person_id, kind, happened_on, pinned FROM memories AS item
            WHERE status = 'active' AND (expires_at IS NULL OR expires_at > :now) AND {ALLOWED}
            ORDER BY id
            """,
            {"chat": chat, "now": now, "present": json.dumps(list(present))},
        ).fetchall()
    return [Memory(*rest, pinned=bool(pinned)) for *rest, pinned in rows]


def aliases(path: Path, chat: int, present: Collection[int] = ()) -> list[Alias]:
    """Return the nicknames that this chat may see. Two people can share one."""
    with closing(db.connect(path)) as connection:
        rows = connection.execute(
            f"""
            SELECT item.alias, item.person_id, person.name
            FROM aliases AS item JOIN people AS person ON person.id = item.person_id
            WHERE {ALLOWED} ORDER BY item.id
            """,
            {"chat": chat, "present": json.dumps(list(present))},
        ).fetchall()
    return [Alias(*row) for row in rows]

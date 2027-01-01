"""Lumi's SQLite database."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from lumi.whatsapp import Message

# Each item takes the database from one version to the next. To change the
# tables, add one at the end; never edit one that has already been deployed.
MIGRATIONS = [
    """
    CREATE TABLE boots (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    """,
    """
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        whatsapp_id TEXT NOT NULL UNIQUE,
        chat_id TEXT NOT NULL,
        sent_at INTEGER NOT NULL,
        text TEXT NOT NULL,
        attachment TEXT,
        saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    """,
    """
    CREATE TABLE replies (
        id INTEGER PRIMARY KEY,
        chat_id TEXT NOT NULL,
        text TEXT NOT NULL,
        model TEXT NOT NULL,
        cost REAL NOT NULL,
        personality TEXT NOT NULL,
        saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        -- Empty until it is sent.
        sent_at INTEGER,
        delay_seconds REAL
    );
    -- The reply that answers each message. Empty means it is still pending.
    ALTER TABLE messages ADD COLUMN reply_id INTEGER REFERENCES replies (id);
    CREATE INDEX messages_by_reply ON messages (reply_id);
    """,
    """
    -- When Lumi's number was linked. Older messages are never answered.
    CREATE TABLE link (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        linked_at INTEGER NOT NULL
    );
    -- The fixed texts sent when the model is down.
    CREATE TABLE notices (
        id INTEGER PRIMARY KEY,
        text TEXT NOT NULL,
        after_message INTEGER NOT NULL REFERENCES messages (id),
        saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    """,
    """
    CREATE TABLE people (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        is_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_owner IN (0, 1))
    );
    CREATE UNIQUE INDEX only_one_owner ON people (is_owner) WHERE is_owner;
    -- WhatsApp can name the same chat by phone or by LID, so memories point here.
    CREATE TABLE chats (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('private', 'group')),
        name TEXT NOT NULL,
        -- Who is on the other side. Only private chats have one.
        person_id INTEGER REFERENCES people (id),
        CHECK ((kind = 'private') = (person_id IS NOT NULL))
    );
    INSERT INTO people (id, name, is_owner) VALUES (1, 'Jose', 1);
    INSERT INTO chats (id, kind, name, person_id) VALUES (1, 'private', 'Jose', 1);

    -- The scope says where something can be used besides the owner's chat:
    --   private: nowhere else.
    --   chat: in the group where it was said.
    --   person: in the groups where the person it is about is present.
    --   everyone: in any known group.
    CREATE TABLE aliases (
        id INTEGER PRIMARY KEY,
        alias TEXT NOT NULL,
        person_id INTEGER NOT NULL REFERENCES people (id),
        chat_id INTEGER NOT NULL REFERENCES chats (id),
        scope TEXT NOT NULL DEFAULT 'private'
            CHECK (scope IN ('private', 'chat', 'person', 'everyone'))
    );
    CREATE TABLE memories (
        id INTEGER PRIMARY KEY,
        text TEXT NOT NULL,
        -- Who it is about. Empty if it is about nobody in particular.
        person_id INTEGER REFERENCES people (id),
        -- Where it was said.
        chat_id INTEGER NOT NULL REFERENCES chats (id),
        scope TEXT NOT NULL DEFAULT 'private'
            CHECK (scope IN ('private', 'chat', 'person', 'everyone')),
        kind TEXT NOT NULL DEFAULT 'fact' CHECK (kind IN ('fact', 'event', 'task')),
        pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
        -- Only active memories are used.
        status TEXT NOT NULL DEFAULT 'proposed'
            CHECK (status IN ('proposed', 'active', 'rejected', 'replaced')),
        -- 1 if the owner asked to remember it, 0 if Lumi deduced it.
        requested INTEGER NOT NULL CHECK (requested IN (0, 1)),
        -- The day of an event, as 2027-01-31.
        happened_on TEXT,
        -- Seconds since 1970. From then on it is not used.
        expires_at INTEGER,
        replaces INTEGER REFERENCES memories (id),
        embedding BLOB,
        saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    -- The messages each memory came from, with the exact words.
    CREATE TABLE memory_sources (
        memory_id INTEGER NOT NULL REFERENCES memories (id) ON DELETE CASCADE,
        message_id INTEGER NOT NULL REFERENCES messages (id),
        -- Empty if the message was forgotten.
        quote TEXT,
        PRIMARY KEY (memory_id, message_id)
    );
    -- Each run of the nightly process.
    CREATE TABLE nights (
        id INTEGER PRIMARY KEY,
        started_at INTEGER NOT NULL,
        finished_at INTEGER,
        last_message_id INTEGER REFERENCES messages (id),
        cost REAL NOT NULL DEFAULT 0,
        error TEXT
    );
    -- Forgotten rows stay without their text. If they were deleted, WAHA would
    -- deliver the message again and Lumi would answer it twice.
    ALTER TABLE messages ADD COLUMN forgotten_at INTEGER;
    ALTER TABLE replies ADD COLUMN forgotten_at INTEGER;
    -- JSON with the changes to memory that are applied when the reply is sent.
    ALTER TABLE replies ADD COLUMN memory_changes TEXT;
    """,
]


@dataclass(frozen=True)
class Pending:
    """The messages without a reply, up to the last one."""

    last_id: int
    chat_id: str


@dataclass(frozen=True)
class Draft:
    """A reply that has not been sent."""

    id: int
    chat_id: str
    text: str
    # Seconds since 1970.
    saved_at: int


@dataclass(frozen=True)
class Line:
    """One message of the conversation, from either side."""

    from_lumi: bool
    text: str
    attachment: str | None


@dataclass(frozen=True)
class NewMessage:
    """A message without a reply."""

    id: int
    text: str


@dataclass(frozen=True)
class Said:
    """Something that was said, and when. The id is from messages or from replies."""

    id: int
    from_lumi: bool
    text: str
    sent_at: int


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=5)
    connection.execute("PRAGMA foreign_keys = ON")
    # Overwrite what is deleted instead of only marking its space as free.
    connection.execute("PRAGMA secure_delete = ON")
    return connection


def prepare(path: Path) -> None:
    """Create the database if it doesn't exist and apply pending migrations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"The database is at version {version}, but this program only knows up to "
                f"version {len(MIGRATIONS)}. Was an older release deployed?"
            )
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            # All or nothing: if a migration fails, the database stays as it was.
            try:
                connection.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")
            except sqlite3.Error:
                connection.rollback()
                raise


def clean(path: Path) -> None:
    """Remove from the files every copy of what was deleted or changed."""
    with closing(connect(path)) as connection:
        connection.execute("VACUUM")
        busy, *_ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
        raise sqlite3.OperationalError("the database is busy")


def record_boot(path: Path) -> tuple[int, str]:
    """Record this boot. Return the total count and the date of the first one."""
    with closing(connect(path)) as connection, connection:
        connection.execute("INSERT INTO boots DEFAULT VALUES")
        return connection.execute("SELECT count(*), min(started_at) FROM boots").fetchone()


def save_message(path: Path, message: Message) -> bool:
    """Save a message. Return False if it was already there."""
    with closing(connect(path)) as connection, connection:
        cursor = connection.execute(
            """
            INSERT INTO messages (whatsapp_id, chat_id, sent_at, text, attachment)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (whatsapp_id) DO NOTHING
            """,
            (
                message.whatsapp_id,
                message.chat_id,
                message.sent_at,
                message.text,
                message.attachment,
            ),
        )
        return cursor.rowcount == 1


def pending(path: Path) -> Pending | None:
    with closing(connect(path)) as connection:
        row = connection.execute(
            "SELECT id, chat_id FROM messages WHERE reply_id IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return Pending(*row) if row else None


def pending_ids(path: Path) -> list[str]:
    """Return the messages without a reply, named the way WAHA does."""
    with closing(connect(path)) as connection:
        rows = connection.execute(
            "SELECT 'false_' || chat_id || '_' || whatsapp_id FROM messages "
            "WHERE reply_id IS NULL ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def new_messages(path: Path) -> list[NewMessage]:
    with closing(connect(path)) as connection:
        rows = connection.execute(
            "SELECT id, text FROM messages WHERE reply_id IS NULL ORDER BY id"
        ).fetchall()
    return [NewMessage(*row) for row in rows]


def history(path: Path, limit: int) -> list[Line]:
    """Return the last messages of both sides, oldest first."""
    with closing(connect(path)) as connection:
        rows = connection.execute(
            """
            -- After each message go the notice sent then and the reply, in that
            -- order. Pending messages go last, because they are what Lumi answers.
            SELECT from_lumi, text, attachment FROM (
                SELECT 0 AS from_lumi, text, attachment,
                    reply_id IS NULL AS is_pending, id AS place, 0 AS turn
                FROM messages WHERE forgotten_at IS NULL
                UNION ALL
                SELECT 1, text, NULL, 0, after_message, 1 FROM notices
                UNION ALL
                SELECT 1, text, NULL, 0,
                    (SELECT max(id) FROM messages WHERE reply_id = replies.id), 2
                FROM replies WHERE sent_at IS NOT NULL AND forgotten_at IS NULL
            )
            ORDER BY is_pending DESC, place DESC, turn DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [Line(bool(from_lumi), *rest) for from_lumi, *rest in reversed(rows)]


def said(path: Path) -> list[Said]:
    """Return everything both sides said, oldest first."""
    with closing(connect(path)) as connection:
        rows = connection.execute(
            """
            SELECT id, from_lumi, text, sent_at FROM (
                SELECT id, 0 AS from_lumi, text, sent_at, id AS place, 0 AS turn FROM messages
                WHERE forgotten_at IS NULL
                UNION ALL
                SELECT id, 1, text, sent_at,
                    (SELECT max(id) FROM messages WHERE reply_id = replies.id), 1
                FROM replies WHERE sent_at IS NOT NULL AND forgotten_at IS NULL
            )
            ORDER BY place, turn
            """
        ).fetchall()
    return [Said(number, bool(from_lumi), *rest) for number, from_lumi, *rest in rows]


def answers(path: Path) -> dict[int, int]:
    """Return the reply that answered each message."""
    with closing(connect(path)) as connection:
        return dict(
            connection.execute("SELECT id, reply_id FROM messages WHERE reply_id IS NOT NULL")
        )


def save_reply(
    path: Path,
    answered: Pending,
    *,
    text: str,
    model: str,
    cost: float,
    personality: str,
    memory_changes: str | None = None,
) -> Draft | None:
    """Save a reply before sending it. Return None if there are newer messages."""
    with closing(connect(path)) as connection:
        # The first change locks the database, so no message can slip in between.
        reply_id = connection.execute(
            """
            INSERT INTO replies (chat_id, text, model, cost, personality, memory_changes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (answered.chat_id, text, model, cost, personality, memory_changes),
        ).lastrowid
        connection.execute(
            "UPDATE messages SET reply_id = ? WHERE reply_id IS NULL AND id <= ?",
            (reply_id, answered.last_id),
        )
        if connection.execute("SELECT 1 FROM messages WHERE reply_id IS NULL").fetchone():
            connection.rollback()
            return None
        connection.commit()
    return unsent_reply(path)


def unsent_reply(path: Path) -> Draft | None:
    with closing(connect(path)) as connection:
        row = connection.execute(
            """
            SELECT id, chat_id, text, CAST(strftime('%s', saved_at) AS INTEGER)
            FROM replies WHERE sent_at IS NULL ORDER BY id LIMIT 1
            """
        ).fetchone()
    return Draft(*row) if row else None


def discard_reply(path: Path, reply_id: int) -> None:
    """Delete a reply that was never sent. Its messages are pending again."""
    with closing(connect(path)) as connection, connection:
        connection.execute("UPDATE messages SET reply_id = NULL WHERE reply_id = ?", (reply_id,))
        connection.execute("DELETE FROM replies WHERE id = ?", (reply_id,))


def mark_sent(
    path: Path,
    reply_id: int,
    sent_at: int,
    delay: float,
    apply: Callable[[sqlite3.Connection, str, int, int], str | None],
) -> None:
    """Mark a reply as sent and apply the changes to memory it confirms, or neither."""
    with closing(connect(path)) as connection, connection:
        (changes,) = connection.execute(
            "SELECT memory_changes FROM replies WHERE id = ?", (reply_id,)
        ).fetchone()
        # Of the changes, only a list waiting for an answer is kept here.
        connection.execute(
            "UPDATE replies SET sent_at = ?, delay_seconds = ?, memory_changes = NULL WHERE id = ?",
            (sent_at, delay, reply_id),
        )
        if changes:
            waiting = apply(connection, changes, reply_id, sent_at)
            if waiting:
                connection.execute(
                    "UPDATE replies SET memory_changes = ? WHERE id = ?", (waiting, reply_id)
                )


def save_notice(path: Path, text: str) -> bool:
    """Save a notice. Return False if the pending messages already got one."""
    with closing(connect(path)) as connection, connection:
        first, last = connection.execute(
            "SELECT min(id), max(id) FROM messages WHERE reply_id IS NULL"
        ).fetchone()
        if (
            first is None
            or connection.execute(
                "SELECT 1 FROM notices WHERE after_message >= ?", (first,)
            ).fetchone()
        ):
            return False
        connection.execute("INSERT INTO notices (text, after_message) VALUES (?, ?)", (text, last))
        return True


def linked_at(path: Path, now: int) -> int:
    """Return when the number was linked. The first call records it."""
    with closing(connect(path)) as connection, connection:
        connection.execute("INSERT INTO link VALUES (1, ?) ON CONFLICT (id) DO NOTHING", (now,))
        return connection.execute("SELECT linked_at FROM link").fetchone()[0]


def check(path: Path) -> None:
    """Fail if the database can't be read."""
    with closing(connect(path)) as connection:
        connection.execute("SELECT count(*) FROM boots").fetchone()

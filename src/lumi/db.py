"""Lumi's SQLite database."""

import sqlite3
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


@dataclass(frozen=True)
class Line:
    """One message of the conversation, from either side."""

    from_lumi: bool
    text: str
    attachment: str | None


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=5)
    connection.execute("PRAGMA foreign_keys = ON")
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


def history(path: Path, limit: int) -> list[Line]:
    """Return the last messages of both sides, oldest first."""
    with closing(connect(path)) as connection:
        rows = connection.execute(
            """
            -- Each reply goes right after the last message it answers.
            SELECT from_lumi, text, attachment FROM (
                SELECT 0 AS from_lumi, text, attachment, id * 2 AS place FROM messages
                UNION ALL
                SELECT 1, text, NULL,
                    (SELECT max(id) FROM messages WHERE reply_id = replies.id) * 2 + 1
                FROM replies WHERE sent_at IS NOT NULL
            )
            ORDER BY place DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [Line(bool(from_lumi), *rest) for from_lumi, *rest in reversed(rows)]


def save_reply(
    path: Path, answered: Pending, *, text: str, model: str, cost: float, personality: str
) -> Draft | None:
    """Save a reply before sending it. Return None if there are newer messages."""
    with closing(connect(path)) as connection:
        # The first change locks the database, so no message can slip in between.
        reply_id = connection.execute(
            """
            INSERT INTO replies (chat_id, text, model, cost, personality)
            VALUES (?, ?, ?, ?, ?)
            """,
            (answered.chat_id, text, model, cost, personality),
        ).lastrowid
        connection.execute(
            "UPDATE messages SET reply_id = ? WHERE reply_id IS NULL AND id <= ?",
            (reply_id, answered.last_id),
        )
        if connection.execute("SELECT 1 FROM messages WHERE reply_id IS NULL").fetchone():
            connection.rollback()
            return None
        connection.commit()
    return Draft(reply_id, answered.chat_id, text)


def unsent_reply(path: Path) -> Draft | None:
    with closing(connect(path)) as connection:
        row = connection.execute(
            "SELECT id, chat_id, text FROM replies WHERE sent_at IS NULL ORDER BY id LIMIT 1"
        ).fetchone()
    return Draft(*row) if row else None


def mark_sent(path: Path, reply_id: int, sent_at: int, delay: float) -> None:
    with closing(connect(path)) as connection, connection:
        connection.execute(
            "UPDATE replies SET sent_at = ?, delay_seconds = ? WHERE id = ?",
            (sent_at, delay, reply_id),
        )


def check(path: Path) -> None:
    """Fail if the database can't be read."""
    with closing(connect(path)) as connection:
        connection.execute("SELECT count(*) FROM boots").fetchone()

"""Lumi's SQLite database."""

import sqlite3
from contextlib import closing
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
]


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


def check(path: Path) -> None:
    """Fail if the database can't be read."""
    with closing(connect(path)) as connection:
        connection.execute("SELECT count(*) FROM boots").fetchone()

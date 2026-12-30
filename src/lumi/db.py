"""Lumi's SQLite database."""

import sqlite3
from contextlib import closing
from pathlib import Path

# Each item takes the database from one version to the next. To change the
# tables, add one at the end; never edit one that has already been deployed.
MIGRATIONS = [
    """
    CREATE TABLE boots (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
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


def check(path: Path) -> None:
    """Fail if the database can't be read."""
    with closing(connect(path)) as connection:
        connection.execute("SELECT count(*) FROM boots").fetchone()

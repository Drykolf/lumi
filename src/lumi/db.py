"""La base de datos SQLite de Lumi."""

import sqlite3
from contextlib import closing
from pathlib import Path

# Cada elemento lleva la base de una versión a la siguiente. Para cambiar las
# tablas se agrega uno al final; los que ya se desplegaron no se modifican.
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
    """Crea la base si no existe y aplica las migraciones pendientes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"La base está en la versión {version} y este programa solo conoce "
                f"hasta la {len(MIGRATIONS)}. ¿Se desplegó una versión anterior?"
            )
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            # Todo o nada: si una migración falla, la base queda como estaba.
            try:
                connection.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")
            except sqlite3.Error:
                connection.rollback()
                raise


def record_boot(path: Path) -> tuple[int, str]:
    """Anota este arranque. Devuelve cuántos van y la fecha del primero."""
    with closing(connect(path)) as connection, connection:
        connection.execute("INSERT INTO boots DEFAULT VALUES")
        return connection.execute("SELECT count(*), min(started_at) FROM boots").fetchone()


def check(path: Path) -> None:
    """Falla si la base no se puede leer."""
    with closing(connect(path)) as connection:
        connection.execute("SELECT count(*) FROM boots").fetchone()

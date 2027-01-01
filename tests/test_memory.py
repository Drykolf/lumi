import sqlite3

import pytest

from lumi import db, memory

NOW = 1798769100
JOSE, ANA, LUIS = 1, 2, 3
OWNER_CHAT, GROUP, OTHER_GROUP, ANA_CHAT, UNKNOWN = 1, 2, 3, 4, 99


@pytest.fixture
def path(tmp_path):
    """Made-up people and chats, with one memory and one nickname of each scope."""
    path = tmp_path / "lumi.db"
    db.prepare(path)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            INSERT INTO people (id, name) VALUES (2, 'Ana'), (3, 'Luis');
            INSERT INTO chats (id, kind, name, person_id) VALUES
                (2, 'group', 'Grupo inventado', NULL),
                (3, 'group', 'Otro grupo', NULL),
                (4, 'private', 'Ana', 2);
            """
        )
        for name, person, chat, scope in [
            ("private", JOSE, OWNER_CHAT, "private"),
            ("private about Ana", ANA, OWNER_CHAT, "private"),
            ("private from the group", ANA, GROUP, "private"),
            ("only the owner's chat", JOSE, OWNER_CHAT, "chat"),
            ("group", None, GROUP, "chat"),
            ("Ana's card", ANA, OWNER_CHAT, "person"),
            ("nobody's card", None, OWNER_CHAT, "person"),
            ("profile", JOSE, OWNER_CHAT, "everyone"),
        ]:
            connection.execute(
                "INSERT INTO memories (text, person_id, chat_id, scope, status, requested) "
                "VALUES (?, ?, ?, ?, 'active', 1)",
                (name, person, chat, scope),
            )
            connection.execute(
                "INSERT INTO aliases (alias, person_id, chat_id, scope) VALUES (?, ?, ?, ?)",
                (name, person or LUIS, chat, scope),
            )
    return path


def texts(path, chat, present=()):
    return {item.text for item in memory.memories(path, chat, NOW, present)}


def nicknames(path, chat, present=()):
    return {item.alias for item in memory.aliases(path, chat, present)}


def test_the_owner_sees_everything_in_the_private_chat(path):
    assert len(texts(path, OWNER_CHAT)) == 8
    assert len(nicknames(path, OWNER_CHAT)) == 8


@pytest.mark.parametrize("read", [texts, nicknames])
@pytest.mark.parametrize(
    ("chat", "present", "expected"),
    [
        (GROUP, [JOSE], {"group", "profile"}),
        (GROUP, [JOSE, ANA], {"group", "profile", "Ana's card"}),
        (OTHER_GROUP, [JOSE], {"profile"}),
        # A private chat with someone else gets nothing, and neither does a chat
        # that is not in the table, no matter who is there.
        (ANA_CHAT, [JOSE, ANA], set()),
        (UNKNOWN, [JOSE, ANA], set()),
    ],
)
def test_other_chats_see_only_what_they_may(path, read, chat, present, expected):
    assert read(path, chat, present) == expected


def test_only_active_memories_that_have_not_expired_are_used(tmp_path):
    path = tmp_path / "lumi.db"
    db.prepare(path)
    with sqlite3.connect(path) as connection:
        connection.executemany(
            "INSERT INTO memories (text, chat_id, status, expires_at, requested) "
            "VALUES (?, 1, ?, ?, 0)",
            [
                ("active", "active", None),
                ("still pending", "active", NOW + 1),
                ("expired", "active", NOW),
                ("proposed", "proposed", None),
                ("rejected", "rejected", None),
                ("replaced", "replaced", None),
            ],
        )
    assert texts(path, OWNER_CHAT) == {"active", "still pending"}


def test_what_is_saved_without_more_detail_is_a_private_proposal(tmp_path):
    path = tmp_path / "lumi.db"
    db.prepare(path)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO memories (text, chat_id, requested) VALUES ('x', 1, 0)")
        row = connection.execute("SELECT scope, status FROM memories").fetchone()
    assert row == ("private", "proposed")


def test_there_is_only_one_owner(path):
    with sqlite3.connect(path) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO people (name, is_owner) VALUES ('Impostor', 1)")


def test_logs_never_show_the_content(path):
    shown = repr(memory.memories(path, OWNER_CHAT, NOW) + memory.aliases(path, OWNER_CHAT))
    assert "profile" not in shown
    assert "Ana" not in shown


def test_the_migration_keeps_the_conversation(tmp_path, monkeypatch):
    path = tmp_path / "lumi.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:4])
        db.prepare(path)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            INSERT INTO replies (id, chat_id, text, model, cost, personality, sent_at)
            VALUES (1, 'c', 'hola, Jose', 'm', 0, 'v1', 1);
            INSERT INTO messages (whatsapp_id, chat_id, sent_at, text, reply_id)
            VALUES ('A', 'c', 1, 'hola', 1), ('B', 'c', 2, 'sigues ahí?', NULL);
            """
        )
    db.prepare(path)
    assert [line.text for line in db.history(path, 40)] == ["hola", "hola, Jose", "sigues ahí?"]
    assert db.pending(path).last_id == 2

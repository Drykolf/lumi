import sqlite3

import pytest
from test_changes import change, say
from test_conversation import CHAT, START, World

from lumi import db, memory, search
from lumi.llm import CallFailed

# Made-up meanings: each text points in the direction of its topic.
TOPICS = [("cafe", "tomo", "bebe"), ("gata", "mascota"), ("tenis", "raqueta")]


def embed(texts, *, question):
    def vector(text):
        return [float(any(w in search.simplify(text) for w in topic)) for topic in TOPICS]

    return [vector(text) for text in texts]


def no_vectors(texts, *, question):
    raise CallFailed("slow")


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path / "lumi.db")
    world.embed = embed
    return world


def remember(world, *texts, **values):
    columns = {"chat_id": 1, "person_id": 1, "status": "active", "requested": 1} | values
    with sqlite3.connect(world.path) as connection:
        connection.executemany(
            f"INSERT INTO memories (text, {', '.join(columns)}) VALUES (?{', ?' * len(columns)})",
            [(text, *columns.values()) for text in texts],
        )


def choose(world, text, embed=embed):
    found = memory.memories(world.path, 1, world.now)
    aliases = memory.aliases(world.path, 1)
    return [item.text for item in search.choose(world.path, embed, text, found, aliases)]


def fill(world):
    remember(world, *[f"Dato de relleno {number}" for number in range(search.LIMIT)])


def test_with_few_memories_all_go_and_nothing_is_searched(world):
    remember(world, "Jose dejó el café.", "Jose juega tenis.")
    assert len(choose(world, "hola", embed=None)) == 2


def test_finds_by_meaning_what_shares_no_words(world):
    remember(world, "Jose dejó el café.")
    fill(world)
    search.add_missing_vectors(world.path, embed)
    assert "Jose dejó el café." in choose(world, "¿qué me tomo?")
    assert len(choose(world, "¿qué me tomo?")) == search.LIMIT


def test_finds_by_words_if_there_are_no_vectors(world):
    remember(world, "Jose compró una raqueta.", "Jose dejó el café.")
    fill(world)
    chosen = choose(world, "perdí mis RAQUETAS", embed=no_vectors)
    assert "Jose compró una raqueta." in chosen
    assert "Jose dejó el café." not in chosen


def test_a_nickname_finds_what_is_saved_under_the_name(world):
    remember(world, "Andrés vive en Cali.")
    fill(world)
    with sqlite3.connect(world.path) as connection:
        connection.execute("INSERT INTO people (id, name) VALUES (2, 'Andrés')")
        connection.execute(
            "INSERT INTO aliases (alias, person_id, chat_id) VALUES ('Renzir', 2, 1)"
        )
    assert "Andrés vive en Cali." in choose(world, "voy a visitar a renzir", no_vectors)


def test_pinned_memories_and_tasks_always_go(world):
    remember(world, "Háblale directo.", pinned=1)
    remember(world, "Jose debe llamar.", kind="task")
    fill(world)
    fill(world)
    chosen = choose(world, "hola")
    assert {"Háblale directo.", "Jose debe llamar."} <= set(chosen)
    assert len(chosen) == search.LIMIT + 2


def test_vectors_are_calculated_after_replying(world):
    say(world, "x", change("guardar", "Jose dejó el café."))
    assert list(search.load_vectors(world.path)) == [1]


def test_a_failure_with_the_vectors_does_not_stop_the_replies(world):
    world.embed = no_vectors
    say(world, "x", change("guardar", "Jose dejó el café."))
    world.embed = embed
    say(world, "y")
    assert len(world.sent) == 2
    assert list(search.load_vectors(world.path)) == [1]


def talk(world, *pairs, start=1):
    """Save an old conversation: what the owner wrote and what Lumi answered."""
    with sqlite3.connect(world.path) as connection:
        for n, (text, answer) in enumerate(pairs, start):
            connection.execute(
                "INSERT INTO replies (id, chat_id, text, model, cost, personality, sent_at) "
                "VALUES (?, ?, ?, 'm', 0, 'v1', ?)",
                (n, CHAT, answer, START),
            )
            connection.execute(
                "INSERT INTO messages (whatsapp_id, chat_id, sent_at, text, reply_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (f"OLD{n}", CHAT, START, text, n),
            )


def test_searches_the_old_messages_with_what_is_around(world):
    talk(world, ("fuimos a comer pulpo", "¿Dónde?"), ("en La Ría", "Anotado el sitio."))
    talk(world, *[(f"cosa {n}", "ajá") for n in range(25)], start=3)
    note = say(world, "cómo se llamaba?", change("buscar", "restaurante pulpo"))
    assert "jueves 31 de diciembre de 2026, Jose: «fuimos a comer pulpo»" in note
    assert "Lumi: «¿Dónde?»" in note
    assert "Jose: «en La Ría»" in note
    assert "NO apareció nada" in say(world, "y la moto?", change("buscar", "moto"))


def test_the_search_leaves_out_what_is_already_visible_or_forgotten(world):
    talk(world, ("el pulpo de ayer", "Qué rico."))
    assert "NO apareció nada" in say(world, "x", change("buscar", "pulpo"))
    talk(world, *[(f"cosa {n}", "ajá") for n in range(25)], start=10)
    assert "el pulpo de ayer" in say(world, "x", change("buscar", "pulpo"))
    with sqlite3.connect(world.path) as connection:
        connection.execute("UPDATE messages SET forgotten_at = 1 WHERE text LIKE '%pulpo%'")
    assert search.old_messages(world.path, "pulpo", 5) == []


def test_the_profile_has_a_limit(world):
    long = "a" * 3990
    say(world, "x", change("guardar", long, fijo=True))
    say(world, "x", change("guardar", "Háblale directo.", fijo=True))
    found = memory.memories(world.path, 1, world.now)
    assert [item.pinned for item in found] == [True, False]
    assert db.said(world.path)[0].text == "x"

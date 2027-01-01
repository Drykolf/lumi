import sqlite3

import pytest
from test_conversation import START, World

from lumi import memory
from lumi.llm import CallFailed

DAY = 86_400


def change(accion, texto, **more):
    """A change as the model answers it."""
    return {
        "accion": accion,
        "texto": texto,
        "numero": None,
        "persona": None,
        "corrige": False,
        "tipo": "dato",
        "fecha": None,
        "fijo": False,
        "para_grupo": False,
        "es_clave": False,
        "mensajes": [1],
    } | more


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "lumi.db")


def say(world, text, *changes):
    """Write something, let Lumi answer and return the result she was told."""
    world.changes = list(changes)
    asked = len(world.prompts)
    world.write(text)
    world.wait(30)
    if len(world.prompts) == asked:
        return ""  # The code wrote the reply.
    return world.prompts[-1][-1]["content"].partition("[Resultado real")[2]


def remembered(world):
    return [item.text for item in memory.memories(world.path, 1, world.now)]


def rows(world, query):
    with sqlite3.connect(world.path) as connection:
        return connection.execute(query).fetchall()


def test_saves_what_was_asked_and_uses_it_later(world):
    assert "guardado: «Jose es alérgico al maní.»" in say(
        world, "recuerda lo del maní", change("guardar", "Jose es alérgico al maní.")
    )
    assert rows(world, "SELECT status, requested, scope, person_id FROM memories") == [
        ("active", 1, "private", 1)
    ]
    assert rows(world, "SELECT message_id, quote FROM memory_sources") == [
        (1, "recuerda lo del maní")
    ]
    assert rows(world, "SELECT memory_changes FROM replies") == [(None,)]
    assert say(world, "qué como?") == ""
    assert "- Jose es alérgico al maní." in world.prompts[-1][0]["content"]
    assert "[1] Jose es alérgico al maní." in world.decisions[-1][0]["content"]


def test_nothing_is_saved_until_the_reply_is_sent(world):
    world.changes = [change("guardar", "Jose tiene una gata.")]
    world.waha_error = 500
    world.write("recuerda a mi gata")
    world.wait(20)
    assert remembered(world) == []
    world.waha_error = None
    world.restart()
    world.wait(60)
    assert remembered(world) == ["Jose tiene una gata."]


def test_a_message_during_the_confirmation_leaves_one_memory(world):
    world.changes = [change("guardar", "Jose tiene una gata.")]
    world.write("recuerda a mi gata")
    world.while_thinking = [lambda: world.write("se llama Nube")]
    world.wait(60)
    assert len(world.sent) == 1
    assert remembered(world) == ["Jose tiene una gata."]


def test_a_reply_that_went_out_without_lumi_knowing_saves_once(world):
    world.changes = [change("guardar", "Jose tiene una gata.")]
    world.crash = True
    world.write("recuerda a mi gata")
    world.wait(200)
    assert len(world.sent) == 1
    assert remembered(world) == ["Jose tiene una gata."]


def test_a_correction_replaces_the_memory(world):
    say(world, "x", change("guardar", "Ana vive en Cali.", persona="Ana", fijo=True))
    note = say(world, "se mudó", change("guardar", "Ana vive en Pasto.", numero=1))
    assert "corregido: «Ana vive en Cali.» pasa a ser «Ana vive en Pasto.»" in note
    assert remembered(world) == ["Ana vive en Pasto."]
    assert rows(world, "SELECT status, replaces, person_id, pinned FROM memories") == [
        ("replaced", None, 2, 1),
        ("active", 1, 2, 1),
    ]


def test_the_same_memory_is_not_saved_twice(world):
    say(world, "x", change("guardar", "Jose dejó el café."))
    assert "ya lo recordabas" in say(world, "x", change("guardar", "jose dejo el cafe"))
    assert len(remembered(world)) == 1


def test_a_nickname_names_the_same_person_afterwards(world):
    say(world, "x", change("apodo", "Renzir", persona="Andrés"))
    say(world, "x", change("guardar", "Andrés vive en Cali.", persona="renzir"))
    assert rows(world, "SELECT name FROM people") == [("Jose",), ("Andrés",)]
    assert "Renzir es Andrés" in world.prompts[-1][0]["content"]
    say(world, "x", change("apodo", "Renzir", persona="Andres"))
    assert len(memory.aliases(world.path, 1)) == 1


def test_a_shared_nickname_is_asked_about_and_can_be_corrected(world):
    say(world, "x", change("apodo", "Mono", persona="Andrés"))
    note = say(world, "x", change("apodo", "Mono", persona="Luis"))
    assert "también es el apodo de otra persona" in note
    note = say(world, "x", change("guardar", "El Mono toca guitarra.", persona="Mono"))
    assert "NO se guardó" in note
    assert remembered(world) == []
    say(world, "x", change("apodo", "Mono", persona="Luis", corrige=True))
    say(world, "x", change("apodo", "Mono", persona="Pedro", corrige=True))
    assert [item.name for item in memory.aliases(world.path, 1)] == ["Pedro"]


def test_something_private_reaches_the_group_only_when_told(world):
    with sqlite3.connect(world.path) as connection:
        connection.execute("INSERT INTO chats (id, kind, name) VALUES (2, 'group', 'Inventado')")

    def group(present):
        return [item.text for item in memory.memories(world.path, 2, world.now, present)]

    say(world, "x", change("guardar", "Jose cocina."))
    say(world, "x", change("guardar", "Ana pinta.", persona="Ana"))
    say(world, "x", change("guardar", "Jose canta.", para_grupo=True))
    assert group([1, 2]) == ["Jose canta."]
    say(world, "x", change("compartir", "", numero=1), change("compartir", "", numero=2))
    assert group([1]) == ["Jose cocina.", "Jose canta."]
    assert group([1, 2]) == ["Jose cocina.", "Ana pinta.", "Jose canta."]
    # A correction told in private starts out private.
    say(world, "x", change("guardar", "Jose ya no cocina.", numero=1))
    assert group([1]) == ["Jose canta."]


@pytest.mark.parametrize(
    ("asked", "note"),
    [
        (change("guardar", "La clave es patito.", es_clave=True), "NO se guardó una clave"),
        (change("guardar", "La clave es [dato tapado]."), "NO se guardó una clave"),
        (change("olvidar", "lo del viaje"), "NO se borró nada: no hay nada guardado"),
        (change("compartir", "", numero=8), "NO se compartió nada"),
        (change("apodo", "Mono"), "falta saber de quién es"),
        (change("guardar", " "), "NO se guardó nada"),
    ],
)
def test_lumi_is_told_what_was_not_done(world, asked, note):
    assert note in say(world, "x", asked)
    assert remembered(world) == []
    assert memory.aliases(world.path, 1) == []


@pytest.mark.parametrize("answer", [CallFailed("HTTP 400"), ["not a change"], None])
def test_lumi_replies_even_if_the_decision_fails(world, answer, caplog):
    world.changes = answer
    world.write("recuerda un secreto")
    world.wait(30)
    assert len(world.sent) == 1
    assert "NO se hizo" in world.prompts[-1][-1]["content"]
    assert "secreto" not in caplog.text


def test_a_task_is_used_until_its_day_ends_in_bogota(world):
    # It is the night of December 31 in Bogotá.
    say(
        world,
        "x",
        change("guardar", "Jose tiene una cita.", tipo="pendiente", fecha="2027-01-01"),
        change("guardar", "Jose votó.", tipo="pendiente", fecha="2026-12-01"),
        change("guardar", "Jose debe llamar.", tipo="pendiente", fecha="pronto"),
    )
    assert "Jose tiene una cita. (pendiente, 2027-01-01)" in str(
        say(world, "y") or world.prompts[-1][0]["content"]
    )
    world.now = START + DAY + 2.9 * 3600
    assert "Jose tiene una cita." in remembered(world)
    world.now = START + DAY + 3 * 3600
    assert remembered(world) == ["Jose votó.", "Jose debe llamar."]


def test_the_source_is_the_message_that_asked(world):
    world.write("hola")
    say(world, "recuerda esto", change("guardar", "Jose canta.", mensajes=[2, 9]))
    assert rows(world, "SELECT message_id FROM memory_sources") == [(2,)]


def test_attachments_alone_do_not_ask_the_model_twice(world):
    world.write("", "audio")
    world.wait(30)
    assert world.decisions == []
    assert len(world.sent) == 1

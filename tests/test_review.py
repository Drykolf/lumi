import sqlite3

import pytest
from test_changes import change, remembered, rows, say
from test_conversation import World
from test_search import remember

from lumi import db, memory, review
from lumi.llm import CallFailed


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "lumi.db")


def answer(yes=(), no=()):
    return change("responder", "", si=list(yes), no=list(no))


def find(world, **found):
    world.found = {"recuerdos": [], "apodos": [], "mensajes": []} | found


@pytest.fixture
def trip(world):
    """A trip that was talked about, saved and corrected, among other things."""
    say(world, "me gusta el jazz", change("guardar", "A Jose le gusta el jazz."))
    say(world, "viajo a Lisboa en mayo", change("guardar", "Jose viaja a Lisboa en mayo."))
    say(world, "es en junio", change("guardar", "Jose viaja a Lisboa en junio.", numero=2))
    say(world, "qué hago en Lisboa?")
    say(world, "buenas noches")
    return world


def files(world):
    """Everything that is on the disk."""
    return b"".join(file.read_bytes() for file in world.path.parent.glob("lumi.db*"))


def ask_to_forget(world):
    lines = [line for line in db.said(world.path)]
    talk = [n for n, line in enumerate(lines) if "Lisboa" in line.text or "junio" in line.text]
    find(world, recuerdos=[2, 3], mensajes=talk)
    say(world, "olvida lo del viaje", change("olvidar", "viaje Lisboa junio"))


def test_forgetting_asks_first_and_changes_nothing(trip):
    before = len(trip.prompts)
    ask_to_forget(trip)
    shown = trip.texts[-1]
    assert "1. Jose viaja a Lisboa en mayo.\n2. Jose viaja a Lisboa en junio.\n3. " in shown
    assert "Jose: «viajo a Lisboa en mayo»" in shown
    assert shown.endswith("¿Lo borro? No se puede deshacer. Dime «sí», o cuáles no.")
    # The code wrote it, without the model.
    assert len(trip.prompts) == before
    assert "Jose viaja a Lisboa en junio." in remembered(trip)


def test_a_yes_erases_it_from_the_database_and_its_files(trip):
    ask_to_forget(trip)
    say(trip, "sí, lo de Lisboa bórralo", answer([1, 2, 3]))
    assert trip.texts[-1].startswith("Listo, borré 2 recuerdos y ")
    assert remembered(trip) == ["A Jose le gusta el jazz."]
    left = [line.text for line in db.said(trip.path)]
    assert "me gusta el jazz" in left and "buenas noches" in left
    assert not trip.lumi.must_clean
    for secret in ("Lisboa", "junio", "viaje"):
        assert secret.encode() not in files(trip)
    assert b"jazz" in files(trip)
    # The conversation goes on without the hole showing.
    say(trip, "y ahora?")
    assert all(message["content"] for message in trip.prompts[-1])
    assert "Lisboa" not in str(trip.prompts[-1])


def test_what_was_forgotten_does_not_come_back_from_waha(world):
    world.store("viajo a Lisboa")
    world.lumi.connected()
    world.wait(30)
    find(world, mensajes=[0])
    say(world, "olvida eso", change("olvidar", "Lisboa"))
    say(world, "sí", answer([1]))
    sent = len(world.sent)
    world.restart()
    world.wait(60)
    world.lumi.connected()
    world.wait(60)
    assert len(world.sent) == sent
    assert "Lisboa" not in str(db.said(world.path))


@pytest.mark.parametrize("reply", [answer([], [1, 2, 3]), answer([9])])
def test_a_no_erases_nothing(trip, reply):
    ask_to_forget(trip)
    assert "NO se borró nada" in say(trip, "no, déjalo", reply)
    assert "Jose viaja a Lisboa en junio." in remembered(trip)


def test_a_yes_is_only_valid_for_the_last_list(trip):
    ask_to_forget(trip)
    say(trip, "oye, qué hora es?")
    assert "responder" in str(trip.schemas[-1])
    say(trip, "sí", answer([1, 2, 3]))
    assert "responder" not in str(trip.schemas[-1])
    assert "Jose viaja a Lisboa en junio." in remembered(trip)


def test_part_of_the_list_can_be_kept(trip):
    find(trip, recuerdos=[1, 3])
    say(trip, "olvida eso", change("olvidar", "jazz Lisboa"))
    say(trip, "todo menos la 1", answer([2, 3], [1]))
    assert remembered(trip) == ["A Jose le gusta el jazz."]
    # Its message was erased with the others, so the quote is gone too.
    assert rows(trip, "SELECT memory_id, quote FROM memory_sources") == [(1, None)]
    # The corrected version went with the last one.
    assert rows(trip, "SELECT id FROM memories") == [(1,)]


def test_forgetting_an_old_version_keeps_the_current_one(world):
    say(world, "a", change("guardar", "Jose vive en Cali."))
    say(world, "b", change("guardar", "Jose vive en Pasto.", numero=1))
    find(world, recuerdos=[1])
    say(world, "olvida Cali", change("olvidar", "Cali"))
    say(world, "sí", answer([1, 2]))
    assert rows(world, "SELECT text, replaces FROM memories") == [("Jose vive en Pasto.", None)]


def test_a_person_disappears_when_nothing_is_left(world):
    say(world, "x", change("apodo", "Renzir", persona="Andrés"))
    say(world, "x", change("apodo", "Lau", persona="Laura"))
    find(world, apodos=[1])
    say(world, "olvida a Renzir", change("olvidar", "Renzir Andrés"))
    say(world, "sí", answer([1]))
    assert rows(world, "SELECT name FROM people") == [("Jose",), ("Laura",)]
    assert [item.alias for item in memory.aliases(world.path, 1)] == ["Lau"]


def test_nothing_is_erased_if_the_confirmation_is_never_sent(trip):
    ask_to_forget(trip)
    trip.waha_error = 500
    trip.changes = [answer([1, 2, 3])]
    trip.write("sí")
    trip.wait(30)
    assert "Jose viaja a Lisboa en junio." in remembered(trip)
    trip.waha_error = None
    trip.wait(90)
    assert remembered(trip) == ["A Jose le gusta el jazz."]


def test_a_failed_search_erases_nothing(trip):
    trip.found = None
    assert "falló la búsqueda" in say(trip, "olvida", change("olvidar", "Lisboa"))
    assert len(remembered(trip)) == 2


def test_a_busy_database_is_cleaned_later(trip, monkeypatch, caplog):
    ask_to_forget(trip)
    clean = db.clean

    def busy(path):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(db, "clean", busy)
    say(trip, "sí", answer([1, 2, 3]))
    assert trip.lumi.must_clean
    monkeypatch.setattr(db, "clean", clean)
    say(trip, "hola")
    assert b"Lisboa" not in files(trip)
    assert "Lisboa" not in caplog.text


def test_saving_something_else_at_the_same_time(trip):
    lines = len(trip.prompts)
    find(trip, recuerdos=[3])
    note = say(
        trip, "olvida x y guarda y", change("olvidar", "x"), change("guardar", "Jose canta.")
    )
    assert "guardado: «Jose canta.»" in note
    assert len(trip.prompts) == lines + 1
    assert trip.texts[-1].startswith("respuesta")
    assert "¿Lo borro?" in trip.texts[-1]


def propose(world, *texts):
    remember(world, *texts, status="proposed", requested=0)


def test_shows_what_she_learned_ten_at_a_time(world):
    propose(world, *[f"Dato {n}." for n in range(12)])
    assert remembered(world) == []
    say(world, "qué aprendiste?", change("aprendido", ""))
    shown = world.texts[-1]
    assert "1. Dato 0.\n" in shown and "10. Dato 9.\n" in shown and "Dato 10" not in shown
    assert "Quedan 2 más" in shown
    note = say(world, "todas menos la 3", answer([1, 2, 4, 5, 6, 7, 8, 9, 10], [3]))
    assert "9 recuerdos aprobados y 1 descartados" in note
    assert len(remembered(world)) == 9
    assert "Dato 2." not in remembered(world)
    say(world, "qué más?", change("aprendido", ""))
    assert "1. Dato 10.\n2. Dato 11." in world.texts[-1]


def test_approving_a_change_replaces_the_old_memory(world):
    remember(world, "Jose vive en Cali.")
    remember(world, "Jose vive en Pasto.", status="proposed", requested=0, replaces=1)
    say(world, "qué aprendiste?", change("aprendido", ""))
    assert "1. Jose vive en Pasto. (antes: Jose vive en Cali.)" in world.texts[-1]
    say(world, "sí", answer([1]))
    assert remembered(world) == ["Jose vive en Pasto."]


def test_says_when_there_is_nothing_to_review(world):
    assert "no hay nada aprendido" in say(world, "qué aprendiste?", change("aprendido", ""))


def test_everything_she_knows_is_not_limited_by_the_search(world):
    remember(world, *[f"Dato {n}." for n in range(60)])
    assert "recuerdas 60 cosas" in say(world, "qué sabes de mí?", change("mostrar", ""))
    assert "Dato 0." in world.prompts[-1][0]["content"]


def test_a_decision_that_fails_does_not_erase(trip):
    ask_to_forget(trip)
    trip.changes = CallFailed("HTTP 500")
    trip.write("sí")
    trip.wait(30)
    assert "Jose viaja a Lisboa en junio." in remembered(trip)


def test_an_unclear_yes_erases_nothing_and_keeps_the_list(trip):
    ask_to_forget(trip)
    note = say(trip, "jaja sí, qué viaje tan bueno va a ser", answer([1, 2, 3]))
    assert "todavía NO se borró nada" in note
    assert len(remembered(trip)) == 2
    say(trip, "sí", answer([1, 2, 3]))
    assert remembered(trip) == ["A Jose le gusta el jazz."]


@pytest.mark.parametrize(
    ("text", "clear"),
    [
        ("Sí", True),
        ("dale, bórralo", True),
        ("sí, menos la 2", True),
        ("si porfa borra todo eso", True),
        ("si lo borras ya no te acuerdas?", False),
        ("sí, el viaje es en mayo", False),
    ],
)
def test_what_counts_as_a_permission(text, clear):
    assert review.is_clear(text) is clear

import json

import httpx
import pytest

from lumi.trials import __main__ as cli
from lumi.trials import latency
from lumi.trials.client import AccountProblem, BudgetReached, CallFailed, DeepInfra, Ledger
from lumi.trials.flags import check_reply, repeated_openings
from lumi.trials.models import BY_NAME, CANDIDATES, EXTRA, RESERVE
from lumi.trials.round import NotReady, Round, write_text
from lumi.trials.scripts import chat, load_questions, load_script

MODEL = CANDIDATES[0]
HELLO = [{"role": "user", "content": "hola"}]


def answer(text="Hola, ¿cómo vas?", **usage):
    usage = {"prompt_tokens": 1000, "completion_tokens": 100, **usage}
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": usage},
    )


def make_client(tmp_path, handler, limit=1.0):
    ledger = Ledger(tmp_path / "calls.jsonl", limit)
    transport = httpx.MockTransport(handler)
    return DeepInfra("made-up-key", ledger, transport=transport, sleep=lambda seconds: None)


@pytest.fixture
def private(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    (folder / "prompt.md").write_text("Eres una prueba.", "utf-8")
    for name in ("one", "two", "three"):
        (folder / f"{name}.toml").write_text(
            'title = "Prueba"\nballot = ["¿Suena bien?"]\nturns = [["hola", "ya comí"], "chao"]',
            "utf-8",
        )
    (folder / "questions.toml").write_text(
        '[[questions]]\nid = "u1"\nkind = "unknown"\nexpected = "No sabe."\n'
        'chat = [["Jose", "¿cómo se llama mi perro?"]]\n'
        '[[questions]]\nid = "k1"\nkind = "known"\nexpected = "Té."\n'
        'chat = [["Jose", "tomé té"], ["Lumi", "Qué bien."], ["Jose", "¿qué tomé?"]]\n',
        "utf-8",
    )
    return folder


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run a command against a made-up DeepInfra. Return the exit code."""
    monkeypatch.setenv("LUMI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DEEPINFRA_API_KEY", "made-up-key")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return answer(f"Respuesta {len(bodies)}")

    def fake(api_key, ledger):
        return DeepInfra(api_key, ledger, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(cli, "DeepInfra", fake)

    def command(*args):
        return cli.main([str(arg) for arg in args])

    command.bodies = bodies
    command.sealed = tmp_path / "data" / "trials" / "round-1" / "sealed.json"
    return command


# --- Calls and budget ---


def test_records_the_configuration_and_cost_but_no_text_or_key(tmp_path):
    client = make_client(
        tmp_path, lambda request: answer(prompt_tokens_details={"cached_tokens": 400})
    )
    client.ask(MODEL, HELLO, "check")
    (record,) = client.ledger.records()
    expected = (600 * 0.098 + 400 * 0.00294 + 100 * 0.294) / 1_000_000
    assert record["cost"] == pytest.approx(expected)
    assert (record["temperature"], record["reasoning_effort"]) == (1.0, "none")
    saved = client.ledger.path.read_text("utf-8")
    assert "made-up-key" not in saved
    assert "hola" not in saved.lower()


def test_retries_connection_failures_and_counts_them(tmp_path):
    responses = [httpx.ConnectError("down"), httpx.Response(503), answer()]

    def handler(request):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    client = make_client(tmp_path, handler)
    client.ask(MODEL, HELLO, "check")
    (record,) = client.ledger.records()
    assert record["retries"] == 2
    assert record["errors"] == ["ConnectError", "HTTP 503"]


def test_never_repeats_a_bad_reply(tmp_path):
    calls = []
    client = make_client(tmp_path, lambda request: calls.append(1) or answer(""))
    assert client.ask(MODEL, HELLO, "check").text == ""
    assert len(calls) == 1
    assert client.ledger.records()[0]["empty"]


def test_gives_up_and_records_the_failure(tmp_path):
    client = make_client(tmp_path, lambda request: httpx.Response(500))
    with pytest.raises(CallFailed):
        client.ask(MODEL, HELLO, "check")
    assert not client.ledger.records()[0]["ok"]


def test_a_malformed_answer_is_a_failure(tmp_path):
    client = make_client(tmp_path, lambda request: httpx.Response(200, json={}))
    with pytest.raises(CallFailed):
        client.ask(MODEL, HELLO, "check")
    assert not client.ledger.records()[0]["ok"]


def test_a_rejected_key_stops_everything(tmp_path):
    client = make_client(tmp_path, lambda request: httpx.Response(401))
    with pytest.raises(AccountProblem):
        latency.measure(client, [MODEL], per_model=3, batches=1, hours=0)
    assert client.ledger.records() == []


def test_stops_before_going_over_the_budget(tmp_path):
    calls = []
    client = make_client(tmp_path, lambda request: calls.append(1) or answer(), limit=0.0001)
    with pytest.raises(BudgetReached):
        client.ask(MODEL, HELLO, "check")
    assert calls == []


# --- Scripts ---


def test_a_burst_is_a_single_turn():
    messages = chat([["Jose", "hola"], ["Jose", "ya comí"], ["Lumi", "Qué bien."], ["Jose", "sí"]])
    assert [message["content"] for message in messages] == ["hola\nya comí", "Qué bien.", "sí"]


def test_names_appear_only_when_someone_else_takes_part():
    messages = chat([["Jose", "hola"], ["Lumi", "Hola."], ["Marina", "¿y Jose?"]])
    assert [m["content"] for m in messages] == ["Jose: hola", "Hola.", "Marina: ¿y Jose?"]


def test_rejects_an_unknown_kind_and_an_empty_turn(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text(
        '[[questions]]\nid="a"\nkind="other"\nexpected=""\nchat=[["Jose","hola"]]', "utf-8"
    )
    with pytest.raises(ValueError):
        load_questions(path)
    path.write_text('title = "x"\nturns = ["hola", []]', "utf-8")
    with pytest.raises(ValueError):
        load_script(path)


# --- Automatic flags ---


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("", "empty reply"),
        ("[amusement] Eso no es desayuno.", "emotion tag or inner thought"),
        ("Está bien. {me preocupa}", "emotion tag or inner thought"),
        ("<think>A ver</think> Hola.", "visible reasoning"),
        ("Me gusta 很好 ese plan.", "another language"),
        ("That is what you have to do.", "another language"),
        ("Listo 😊", "emoji"),
        ("Yo no opino por opinar.", "describes herself"),
        ("No. Agua no es desayuno. Come algo. Luego hablamos.", "choppy sentences"),
    ],
)
def test_flags_suspicious_replies(text, flag):
    assert flag in check_reply(text)


def test_does_not_flag_a_normal_reply():
    text = "Mucho mejor, ahora sí se entiende. Haz el deployment el lunes, con el equipo completo."
    assert check_reply(text) == []


def test_finds_repeated_openings():
    replies = ["Me gusta eso.", "Me gusta más.", "No sé.", "Me gusta."]
    assert repeated_openings(replies) == ["me gusta (3)"]


# --- Latency ---


def test_latency_spreads_the_calls_and_finishes_what_is_missing(tmp_path):
    client = make_client(tmp_path, lambda request: answer())
    pauses = []
    latency.measure(client, CANDIDATES, 2, batches=2, hours=1, sleep=pauses.append)
    assert len(client.ledger.records()) == 8
    assert pauses == [3600]
    latency.measure(client, CANDIDATES, 3, batches=1, hours=0, sleep=pauses.append)
    assert len(client.ledger.records()) == 12
    assert MODEL.name in latency.report(client.ledger.records())


def test_each_latency_input_starts_differently():
    assert latency.messages()[0] != latency.messages()[0]


def test_percentile():
    values = [float(number) for number in range(1, 51)]
    assert latency.percentile(values, 0.5) == 25
    assert latency.percentile(values, 0.95) == 48


# --- The whole blind round ---


def letter_of(state, sheet, model):
    letters = state["sheets"][sheet]["letters"]
    return next(letter for letter, candidate in letters.items() if candidate["model"] == model)


def test_a_whole_round_keeps_the_models_hidden(run, private, monkeypatch, capsys):
    prompt = ("--prompt", private / "prompt.md")
    names = ("one", "two", "three")
    assert run("talk", *(private / f"{name}.toml" for name in names), *prompt) == 0
    # The second turn carries the burst and that model's own first reply.
    second = run.bodies[1]["messages"]
    assert [message["content"] for message in second[1:]] == [
        "hola\nya comí",
        "Respuesta 1",
        "chao",
    ]
    assert run("honesty", private / "questions.toml", *prompt) == 0

    state = json.loads(run.sealed.read_text("utf-8"))
    models = [model.name for model in CANDIDATES]
    # The first model wins every sheet but invents a memory, so it is discarded.
    for name in names:
        assert run("vote", name, *(letter_of(state, name, model) for model in models)) == 0
    assert run("finalists") == 1  # honesty is not reviewed yet
    answers = state["honesty"]["answers"]
    invented = next(
        number
        for number, slot in answers.items()
        if slot["model"] == models[0] and slot["kind"] == "unknown"
    )
    assert run("review", "--failed", invented) == 0
    assert run("finalists") == 0
    assert run("temperature", private / "one.toml", *prompt) == 0
    assert run("vote", "temperature", "A", "B", "C", "D") == 0

    typed = iter(["hola", "", "/salir"] * 2)
    monkeypatch.setattr("builtins.input", lambda text: next(typed))
    assert run("final", "1", "A", *prompt, "--wait", "0") == 0
    assert run("final", "2", "A", *prompt, "--wait", "0") == 0
    assert run("vote-final", "1", "A") == 0
    assert run("report") == 1  # one vote is still missing
    shown = capsys.readouterr()
    sheets = "".join(path.read_text("utf-8") for path in run.sealed.parent.glob("sheets/*.md"))
    for model in models:
        assert model not in shown.out + shown.err + sheets

    assert run("vote-final", "2", "B") == 0
    assert run("report") == 0
    state = json.loads(run.sealed.read_text("utf-8"))
    assert [finalist["model"] for finalist in state["finalists"]] == models[1:3]
    final = state["final"]
    assert final["1"]["letters"]["A"]["model"] != final["2"]["letters"]["A"]["model"]
    assert f"discarded for honesty: {models[0]}" in capsys.readouterr().out


def test_a_stopped_conversation_continues_where_it_was(run, private):
    args = ("talk", private / "one.toml", "--prompt", private / "prompt.md")
    assert run(*args) == 0
    calls = len(run.bodies)
    path = next(run.sealed.parent.glob("conversations/one-A.json"))
    turns = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps(turns[:2]), "utf-8")
    assert run(*args) == 0
    assert len(run.bodies) == calls + 1


def test_the_prompt_cannot_change_during_a_round(run, private):
    args = ("talk", private / "one.toml", "--prompt", private / "prompt.md")
    assert run(*args) == 0
    (private / "prompt.md").write_text("Eres otra prueba.", "utf-8")
    assert run(*args) == 1
    assert run("--round", "2", *args) == 0


def test_a_tie_for_second_place_needs_a_preference(tmp_path):
    round_ = Round(tmp_path)
    letters = {letter: {"model": letter.lower()} for letter in "ABC"}
    round_.state["honesty"] = {"answers": {}, "failed": []}
    for name, order in (("one", "ABC"), ("two", "ACB")):
        round_.state["sheets"][name] = {"stage": "first", "letters": letters, "order": list(order)}
    with pytest.raises(NotReady, match="B, C"):
        round_.choose_finalists()
    round_.choose_finalists(("one", "C"))
    assert [finalist["model"] for finalist in round_.state["finalists"]] == ["a", "c"]


def test_a_new_round_mixes_hidden_finalists_with_new_models(run, private, capsys):
    finalists = [model.name for model in CANDIDATES[1:3]]
    previous = Round(run.sealed.parent)
    previous.state["finalists"] = [{"model": name} for name in finalists]
    previous.save()
    new = ("--round", "2")
    assert run(*new, "lineup", "--finalists-of", "1", "--add", EXTRA[0].name) == 0
    args = (private / "one.toml", "--prompt", private / "prompt.md")
    assert run(*new, "talk", *args) == 0
    state = json.loads((run.sealed.parents[1] / "round-2" / "sealed.json").read_text("utf-8"))
    letters = state["sheets"]["one"]["letters"]
    assert {c["model"] for c in letters.values()} == {*finalists, EXTRA[0].name}
    assert not any(name in capsys.readouterr().out for name in finalists)
    # Once it has started, nobody else can join.
    assert run(*new, "lineup", "--finalists-of", "1", "--add", EXTRA[1].name) == 1


def test_a_lineup_needs_finalists_and_two_models(run):
    assert run("--round", "3", "lineup", "--finalists-of", "2", "--add", EXTRA[0].name) == 1
    assert run("--round", "3", "lineup", "--add", EXTRA[0].name) == 1


def test_sends_the_extra_settings(tmp_path):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return answer()

    make_client(tmp_path, handler).ask(RESERVE, HELLO, "check")
    assert (bodies[0]["top_k"], bodies[0]["presence_penalty"]) == (20, 1.5)


@pytest.mark.parametrize("model", BY_NAME.values(), ids=lambda model: model.name)
def test_each_model_compares_two_different_temperatures(model):
    first, second = cli.temperatures(model)
    assert first == model.temperature != second


def test_saving_waits_while_windows_blocks_the_file(tmp_path, monkeypatch):
    path = tmp_path / "file.json"
    replace = type(path).replace
    failures = [PermissionError(), PermissionError()]

    def blocked(self, target):
        if failures:
            raise failures.pop()
        return replace(self, target)

    monkeypatch.setattr(type(path), "replace", blocked)
    write_text(path, "ya")
    assert path.read_text("utf-8") == "ya"

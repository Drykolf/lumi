import json

import httpx
import pytest

from lumi.llm import (
    DIMENSIONS,
    MAIN,
    RESERVE,
    RETRIES,
    AccountProblem,
    CallFailed,
    DeepInfra,
    Reply,
)

HELLO = [{"role": "user", "content": "hola"}]


def answer(text="Hola, ¿cómo vas?"):
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": text}}], "usage": {"estimated_cost": 0.0005}},
    )


@pytest.fixture
def deepinfra():
    """A made-up DeepInfra that gives these responses in order."""

    def build(*responses):
        pending = list(responses)

        def handler(request):
            client.requests.append(request)
            response = pending.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        client = DeepInfra("made-up-key", httpx.MockTransport(handler), sleep=lambda seconds: None)
        client.requests = []
        return client

    return build


@pytest.mark.parametrize("model", [MAIN, RESERVE])
def test_sends_the_chosen_configuration(deepinfra, model):
    client = deepinfra(answer())
    assert client.ask(HELLO, model) == Reply("Hola, ¿cómo vas?", 0.0005)
    (request,) = client.requests
    body = json.loads(request.content)
    assert request.headers["Authorization"] == "Bearer made-up-key"
    assert body["messages"] == HELLO
    assert (body["model"], body["temperature"], body["top_p"]) == (
        model.name,
        model.temperature,
        model.top_p,
    )
    assert body["reasoning_effort"] == "none"


def test_retries_temporary_failures(deepinfra):
    client = deepinfra(httpx.ConnectError("down"), httpx.Response(503), answer())
    assert client.ask(HELLO).text == "Hola, ¿cómo vas?"
    assert len(client.requests) == 3


def test_gives_up_after_several_attempts(deepinfra):
    client = deepinfra(*[httpx.Response(500)] * (RETRIES + 1))
    with pytest.raises(CallFailed, match="HTTP 500"):
        client.ask(HELLO)


def test_an_empty_reply_is_not_repeated(deepinfra):
    client = deepinfra(answer(None))
    assert client.ask(HELLO).text == ""


@pytest.mark.parametrize("data", [{}, [], {"choices": []}])
def test_a_malformed_answer_is_a_failure(deepinfra, data):
    client = deepinfra(httpx.Response(200, json=data))
    with pytest.raises(CallFailed, match="malformed"):
        client.ask(HELLO)


@pytest.mark.parametrize(
    ("status", "error"), [(401, AccountProblem), (402, AccountProblem), (400, CallFailed)]
)
def test_does_not_retry_permanent_failures(deepinfra, status, error):
    client = deepinfra(httpx.Response(status))
    with pytest.raises(error):
        client.ask(HELLO)
    assert len(client.requests) == 1


def test_asks_for_an_answer_with_a_fixed_shape(deepinfra):
    client = deepinfra(httpx.Response(503), answer('{"cambios": []}'))
    assert client.ask_json(HELLO, {"type": "object"}) == ({"cambios": []}, 0.0005)
    body = json.loads(client.requests[-1].content)
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert body["temperature"] == 0


def test_a_cut_off_json_is_a_failure(deepinfra):
    client = deepinfra(answer('{"cambios": ['))
    with pytest.raises(CallFailed, match="not JSON"):
        client.ask_json(HELLO, {})


def vectors(*numbers):
    # DeepInfra may not keep the order.
    data = [{"index": n, "embedding": [x] * DIMENSIONS} for n, x in enumerate(numbers)]
    return httpx.Response(200, json={"data": data[::-1]})


def test_asks_for_vectors_in_order(deepinfra):
    client = deepinfra(vectors(0.1, 0.2), vectors(0.3))
    assert [v[0] for v in client.embed(["a", "b"], question=False)] == [0.1, 0.2]
    client.embed(["a"], question=True)
    plain, question = (json.loads(request.content)["input"] for request in client.requests)
    assert plain == ["a", "b"]
    assert question[0].startswith("Instruct:") and question[0].endswith("a")


@pytest.mark.parametrize(
    "response",
    [httpx.ReadTimeout("slow"), httpx.Response(503), httpx.Response(200, json={}), vectors(0.1)],
)
def test_vectors_are_not_retried(deepinfra, response):
    client = deepinfra(response)
    with pytest.raises(CallFailed):
        client.embed(["a", "b"], question=False)
    assert len(client.requests) == 1

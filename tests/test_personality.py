import logging
import os

import httpx
import pytest

from lumi import personality

TOKEN = "made-up-token"
TEXT = "Eres una personalidad inventada. ¿Sí?"


@pytest.fixture
def github():
    """A made-up GitHub that always gives the same answer."""

    def build(answer):
        def handler(request):
            transport.requests.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer

        transport = httpx.MockTransport(handler)
        transport.requests = []
        return transport

    return build


def test_downloads_the_chosen_version(tmp_path, github):
    transport = github(httpx.Response(200, text=TEXT))
    loaded = personality.load(tmp_path / "new", TOKEN, transport)
    assert (loaded.version, loaded.text) == (personality.VERSION, TEXT)
    (request,) = transport.requests
    assert request.url.params["ref"] == f"refs/tags/{personality.VERSION}"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_starts_without_github_after_the_first_download(tmp_path, github):
    personality.load(tmp_path, TOKEN, github(httpx.Response(200, text=TEXT)))
    offline = github(httpx.ConnectError("down"))
    assert personality.load(tmp_path, TOKEN, offline).text == TEXT
    assert offline.requests == []


@pytest.mark.parametrize(
    "answer",
    [httpx.ConnectError("down"), httpx.Response(401), httpx.Response(404), httpx.Response(200)],
    ids=["offline", "expired token", "missing version", "empty file"],
)
def test_falls_back_to_the_last_download(tmp_path, github, monkeypatch, answer):
    # The newest download wins, even if its number is lower.
    for version, age in (("v0.9.0", 100), ("v0.8.0", 50)):
        path = tmp_path / f"{version}.md"
        path.write_text(version, encoding="utf-8")
        os.utime(path, (1_000_000 - age, 1_000_000 - age))
    assert personality.load(tmp_path, TOKEN, github(answer)).version == "v0.8.0"


def test_changing_the_version_downloads_it_and_going_back_does_not(tmp_path, github, monkeypatch):
    first = personality.VERSION
    personality.load(tmp_path, TOKEN, github(httpx.Response(200, text="first")))
    monkeypatch.setattr(personality, "VERSION", "v9.9.9")
    assert personality.load(tmp_path, TOKEN, github(httpx.Response(200, text="second"))).text == (
        "second"
    )
    monkeypatch.setattr(personality, "VERSION", first)
    back = personality.load(tmp_path, TOKEN, github(httpx.ConnectError("down")))
    assert (back.version, back.text) == (first, "first")


def test_without_a_copy_there_is_no_personality(tmp_path, github, caplog):
    assert personality.load(tmp_path, TOKEN, github(httpx.Response(404))) is None
    assert "HTTP 404" in caplog.text
    assert personality.load(tmp_path, "", github(httpx.Response(200, text=TEXT))) is None
    assert "LUMI_IDENTITY_TOKEN is missing" in caplog.text


def test_the_text_and_the_token_are_never_shown(tmp_path, github, caplog):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        loaded = personality.load(tmp_path, TOKEN, github(httpx.Response(200, text=TEXT)))
    for shown in (caplog.text, repr(loaded)):
        assert TEXT not in shown
        assert TOKEN not in shown

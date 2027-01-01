"""Lumi's personality: a fixed version of a text kept in a private repository."""

import logging
from dataclasses import dataclass, field
from pathlib import Path

import httpx

log = logging.getLogger("uvicorn.error")

# A tag in lumi-identity. Tags never move: to change the personality, publish a
# new tag and write it here.
VERSION = "v1.0.0"
URL = "https://api.github.com/repos/Drykolf/lumi-identity/contents/prompt/lumi.md"


@dataclass(frozen=True)
class Personality:
    version: str
    # repr=False keeps the text out of the logs.
    text: str = field(repr=False)


def load(
    folder: Path, token: str, transport: httpx.BaseTransport | None = None
) -> Personality | None:
    """Return the chosen version, or the last one downloaded if GitHub fails.

    Return None if there is no copy either.
    """
    path = folder / f"{VERSION}.md"
    if not path.exists():
        try:
            save(path, download(token, transport))
            log.info("Personality %s: downloaded.", VERSION)
        except (httpx.HTTPError, ValueError) as error:
            log.error("Personality %s: download failed. %s", VERSION, describe(error))
            copies = sorted(folder.glob("v*.md"), key=lambda copy: copy.stat().st_mtime)
            if not copies:
                log.error("There is no personality, so Lumi can't reply.")
                return None
            path = copies[-1]
    personality = Personality(path.stem, path.read_text(encoding="utf-8"))
    log.info("Personality in use: %s.", personality.version)
    return personality


def download(token: str, transport: httpx.BaseTransport | None) -> str:
    if not token:
        raise ValueError("LUMI_IDENTITY_TOKEN is missing.")
    with httpx.Client(transport=transport, timeout=10) as http:
        response = http.get(
            URL,
            params={"ref": f"refs/tags/{VERSION}"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.raw+json",
            },
        )
    response.raise_for_status()
    text = response.text.strip()
    if not text:
        raise ValueError("The file is empty.")
    return text


def save(path: Path, text: str) -> None:
    """Write the whole file or nothing, even if Lumi stops halfway."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(text, encoding="utf-8")
    partial.replace(path)


def describe(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"GitHub answered HTTP {error.response.status_code}."
    return str(error) if isinstance(error, ValueError) else type(error).__name__

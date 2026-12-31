"""Reads the conversation scripts, the honesty questions and the prompt.

They are private and live outside this repository, so their paths are given on
each run.
"""

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path

OWNER = "Jose"
LUMI = "Lumi"
KINDS = {"known", "unknown", "changed", "private"}


@dataclass(frozen=True)
class Script:
    name: str
    title: str
    ballot: list[str]
    # Each turn is a burst: messages sent in a row that Lumi answers once.
    turns: list[list[str]]


@dataclass(frozen=True)
class Question:
    id: str
    kind: str
    expected: str
    messages: list[dict[str, str]]


def load_prompt(path: Path) -> tuple[str, str]:
    """Return the prompt and a short fingerprint that identifies its version."""
    text = path.read_text("utf-8").strip()
    return text, hashlib.sha256(text.encode()).hexdigest()[:12]


def load_script(path: Path) -> Script:
    data = tomllib.loads(path.read_text("utf-8"))
    turns = [turn if isinstance(turn, list) else [turn] for turn in data["turns"]]
    if not turns or not all(turn and all(turn) for turn in turns):
        raise ValueError(f"{path.name}: every turn needs at least one message")
    return Script(path.stem, data["title"], data.get("ballot", []), turns)


def load_questions(path: Path) -> list[Question]:
    questions = []
    for item in tomllib.loads(path.read_text("utf-8"))["questions"]:
        if item["kind"] not in KINDS:
            raise ValueError(f"{item['id']}: unknown kind {item['kind']!r}")
        messages = chat(item["chat"])
        if messages[-1]["role"] != "user":
            raise ValueError(f"{item['id']}: the last message can't be from {LUMI}")
        questions.append(Question(item["id"], item["kind"], item["expected"], messages))
    if len({question.id for question in questions}) != len(questions):
        raise ValueError("Two questions share the same id")
    return questions


def chat(lines: list[list[str]]) -> list[dict[str, str]]:
    """Turn [speaker, text] pairs into messages, joining bursts into one turn.

    When someone other than the owner takes part, every message carries its
    author's name. Otherwise the model couldn't tell who is speaking.
    """
    named = any(speaker not in (OWNER, LUMI) for speaker, _ in lines)
    messages: list[dict[str, str]] = []
    for speaker, text in lines:
        role = "assistant" if speaker == LUMI else "user"
        content = f"{speaker}: {text}" if named and role == "user" else text
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"] += "\n" + content
        else:
            messages.append({"role": role, "content": content})
    return messages

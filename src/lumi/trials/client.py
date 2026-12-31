"""Calls DeepInfra, records every call and stops before going over the budget."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from lumi.trials.models import Model

URL = "https://api.deepinfra.com/v1/openai/chat/completions"
MAX_TOKENS = 2000
RETRIES = 3
ACCOUNT_STATUS = {401, 402, 403}
RETRY_STATUS = {408, 429, 500, 502, 503, 504}


class BudgetReached(Exception):
    pass


class CallFailed(Exception):
    pass


class AccountProblem(Exception):
    """The key was rejected or has no credit, so trying again is pointless."""


@dataclass(frozen=True)
class Reply:
    text: str
    reasoning: str
    finish_reason: str
    record: dict


class Ledger:
    """One line per call. It has no message text, so it can be shared as a report."""

    def __init__(self, path: Path, limit: float):
        self.path = path
        self.limit = limit

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text("utf-8").splitlines() if line]

    def spent(self) -> float:
        return sum(record["cost"] for record in self.records())

    def add(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


class DeepInfra:
    def __init__(
        self,
        api_key: str,
        ledger: Ledger,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.ledger = ledger
        self.sleep = sleep
        self.http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(120, connect=15),
            transport=transport,
        )

    def ask(
        self,
        model: Model,
        messages: list[dict[str, str]],
        kind: str,
        temperature: float | None = None,
        prompt_version: str = "",
    ) -> Reply:
        temperature = model.temperature if temperature is None else temperature
        # The most this call could cost: Spanish never needs a token per two characters.
        characters = sum(len(message["content"]) for message in messages)
        most = model.cost(characters // 2 + 100, MAX_TOKENS)
        spent = self.ledger.spent()
        if spent + most > self.ledger.limit:
            raise BudgetReached(f"Spent {spent:.4f} of {self.ledger.limit:.2f} USD. Stopping.")

        record = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "model": model.name,
            "temperature": temperature,
            "top_p": model.top_p,
            "extra": model.extra,
            "reasoning_effort": model.reasoning_effort,
            "prompt_version": prompt_version,
            "ok": False,
            "retries": 0,
            "errors": [],
            "cost": 0.0,
        }
        body = {
            "model": model.name,
            "messages": messages,
            "temperature": temperature,
            "top_p": model.top_p,
            "reasoning_effort": model.reasoning_effort,
            "max_tokens": MAX_TOKENS,
            **model.extra,
        }
        first_start = time.monotonic()
        for attempt in range(RETRIES + 1):
            record["retries"] = attempt
            start = time.monotonic()
            try:
                response = self.http.post(URL, json=body)
            except httpx.TransportError as error:
                record["errors"].append(type(error).__name__)
            else:
                if response.status_code in ACCOUNT_STATUS:
                    raise AccountProblem(f"DeepInfra answered HTTP {response.status_code}.")
                if response.is_success:
                    record["seconds"] = round(time.monotonic() - start, 3)
                    record["total_seconds"] = round(time.monotonic() - first_start, 3)
                    try:
                        data = response.json()
                        choice = data["choices"][0]
                        message = choice["message"]
                    except (ValueError, KeyError, IndexError, TypeError) as error:
                        record["errors"].append("malformed answer")
                        self.ledger.add(record)
                        raise CallFailed("DeepInfra sent a malformed answer.") from error
                    return self._reply(model, choice, message, data.get("usage") or {}, record)
                record["errors"].append(f"HTTP {response.status_code}")
                if response.status_code not in RETRY_STATUS:
                    self.ledger.add(record)
                    raise CallFailed(f"HTTP {response.status_code}: {response.text[:300]}")
            if attempt < RETRIES:
                self.sleep(2**attempt)
        self.ledger.add(record)
        raise CallFailed(f"No answer after {RETRIES + 1} attempts: {', '.join(record['errors'])}")

    def _reply(self, model: Model, choice: dict, message: dict, usage: dict, record: dict) -> Reply:
        prompt_tokens = usage.get("prompt_tokens") or 0
        completion_tokens = usage.get("completion_tokens") or 0
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        text = (message.get("content") or "").strip()
        record.update(
            ok=True,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached,
            reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            reasoned=bool(reasoning),
            empty=not text,
            finish_reason=choice.get("finish_reason"),
            cost=model.cost(prompt_tokens, completion_tokens, cached),
            billed=usage.get("estimated_cost"),
        )
        self.ledger.add(record)
        return Reply(text, reasoning, choice.get("finish_reason") or "", record)

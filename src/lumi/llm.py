"""Lumi's language models, called through DeepInfra. The README explains the choice."""

import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

URL = "https://api.deepinfra.com/v1/openai/chat/completions"
MAX_TOKENS = 2000
RETRIES = 3
ACCOUNT_STATUS = {401, 402, 403}
RETRY_STATUS = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Model:
    name: str
    temperature: float
    top_p: float


MAIN = Model("deepseek-ai/DeepSeek-V4.1-Flash-1214", temperature=0.7, top_p=1.0)
# Nothing switches to it automatically.
RESERVE = Model("XiaomiMiMo/MiMo-V2.6-Pro", temperature=0.7, top_p=0.95)


class CallFailed(Exception):
    """DeepInfra gave no usable answer."""


class AccountProblem(CallFailed):
    """The key was rejected or has no credit, so trying again is pointless."""


@dataclass(frozen=True)
class Reply:
    text: str
    # US dollars, as billed by DeepInfra.
    cost: float


class DeepInfra:
    def __init__(
        self,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.sleep = sleep
        self.http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(120, connect=15),
            transport=transport,
        )

    def ask(self, messages: list[dict[str, str]], model: Model = MAIN) -> Reply:
        """Send the conversation and return the reply, which can be empty."""
        body = {
            "model": model.name,
            "messages": messages,
            "temperature": model.temperature,
            "top_p": model.top_p,
            "reasoning_effort": "none",
            "max_tokens": MAX_TOKENS,
        }
        for attempt in range(RETRIES + 1):
            if attempt:
                self.sleep(2 ** (attempt - 1))
            try:
                response = self.http.post(URL, json=body)
            except httpx.TransportError as error:
                problem = type(error).__name__
                continue
            if response.is_success:
                return read_reply(response)
            problem = f"HTTP {response.status_code}"
            if response.status_code in ACCOUNT_STATUS:
                raise AccountProblem(problem)
            if response.status_code not in RETRY_STATUS:
                raise CallFailed(f"{problem}: {response.text[:300]}")
        raise CallFailed(f"No answer after {RETRIES + 1} attempts. The last problem: {problem}")


def read_reply(response: httpx.Response) -> Reply:
    try:
        data = response.json()
        text = data["choices"][0]["message"]["content"] or ""
        cost = (data.get("usage") or {}).get("estimated_cost") or 0.0
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise CallFailed("DeepInfra sent a malformed answer.") from error
    return Reply(text.strip(), cost)

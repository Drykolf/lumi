"""Lumi's language models, called through DeepInfra. The README explains the choice."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

API = "https://api.deepinfra.com/v1/openai"
URL = f"{API}/chat/completions"
MAX_TOKENS = 2000
RETRIES = 3
# Turns texts into vectors that are close when they mean something similar. To
# change it or its size, empty the "embedding" column in a migration.
EMBEDDER = "Qwen/Qwen3-Embedding-4B"
DIMENSIONS = 1024
EMBED_SECONDS = 2
QUESTION = (
    "Instruct: Dado un mensaje de Jose, encuentra los datos sobre él que ayudan a responderlo\n"
    "Query: "
)
# A long list of things to remember has to fit.
MAX_JSON_TOKENS = 4000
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
            timeout=httpx.Timeout(30, connect=15),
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
        return read_reply(self.post(body, RETRIES))

    def ask_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], model: Model = MAIN
    ) -> tuple[Any, float]:
        """Return an answer that follows the schema, and its cost."""
        body = {
            "model": model.name,
            "messages": messages,
            "temperature": 0,
            "reasoning_effort": "none",
            "max_tokens": MAX_JSON_TOKENS,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            },
        }
        # Only one retry: the reply comes next and has its own.
        reply = read_reply(self.post(body, retries=1))
        try:
            return json.loads(reply.text), reply.cost
        except ValueError as error:
            raise CallFailed("DeepInfra sent an answer that is not JSON.") from error

    def embed(self, texts: list[str], *, question: bool) -> list[list[float]]:
        """Return the vector of each text. It gives up soon: there is a search by words."""
        body = {
            "model": EMBEDDER,
            "input": [QUESTION + text if question else text for text in texts],
            "dimensions": DIMENSIONS,
            "encoding_format": "float",
        }
        try:
            response = self.http.post(f"{API}/embeddings", json=body, timeout=EMBED_SECONDS)
            response.raise_for_status()
            found = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [item["embedding"] for item in found]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise CallFailed(f"No vectors: {type(error).__name__}") from error
        if [len(vector) for vector in vectors] != [DIMENSIONS] * len(texts):
            raise CallFailed("DeepInfra sent vectors of another size.")
        return vectors

    def post(self, body: dict[str, Any], retries: int) -> httpx.Response:
        for attempt in range(retries + 1):
            if attempt:
                self.sleep(2 ** (attempt - 1))
            try:
                response = self.http.post(URL, json=body)
            except httpx.TransportError as error:
                problem = type(error).__name__
                continue
            if response.is_success:
                return response
            problem = f"HTTP {response.status_code}"
            if response.status_code in ACCOUNT_STATUS:
                raise AccountProblem(problem)
            if response.status_code not in RETRY_STATUS:
                raise CallFailed(f"{problem}: {response.text[:300]}")
        raise CallFailed(f"No answer after {retries + 1} attempts. The last problem: {problem}")


def read_reply(response: httpx.Response) -> Reply:
    try:
        data = response.json()
        text = data["choices"][0]["message"]["content"] or ""
        cost = (data.get("usage") or {}).get("estimated_cost") or 0.0
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise CallFailed("DeepInfra sent a malformed answer.") from error
    return Reply(text.strip(), cost)

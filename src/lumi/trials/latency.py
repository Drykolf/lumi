"""Measures how long each model takes with an input the size Lumi will have.

The conversation is made up here, so the server never needs the private prompt.
"""

import math
import random
import time
import uuid
from collections import defaultdict
from collections.abc import Callable

from lumi.trials.client import CallFailed, DeepInfra
from lumi.trials.models import Model

KIND = "latency"
# About 6,000 tokens on average: from about 5,300 to 6,700 depending on the model.
CHARACTERS = 15_500
SYSTEM = (
    "Eres una amiga que conversa por WhatsApp en español. "
    "Respondes en un solo mensaje, de una a tres frases."
)
EXCHANGES = [
    (
        "Hoy el bus {n} se demoró muchísimo y llegué tarde a la clase de cerámica.",
        "Qué pereza empezar así. Ojalá al menos la clase haya valido la pena después de la espera.",
    ),
    (
        "Compré {n} materas para el balcón y no sé qué sembrar.",
        "Empieza con albahaca y romero, que aguantan sol y además sirven para cocinar.",
    ),
    (
        "Estoy leyendo una novela de {n} páginas sobre un faro y va lentísima.",
        "Dale unas páginas más. Si a la mitad no te importa nadie del faro, la sueltas.",
    ),
    (
        "Mi vecina adoptó un gato y le puso Capitán {n}.",
        "Con ese nombre el gato ya manda en el edificio, solo falta que le den oficina.",
    ),
    (
        "Quiero pintar la sala, tengo {n} muestras de color pegadas en la pared.",
        "Míralas de noche con la lámpara prendida, porque ahí es cuando más vas a usar la sala.",
    ),
    (
        "Hice arroz para {n} personas y éramos tres.",
        "Mañana haces arroz frito y nadie se entera de que fue un error de cálculo.",
    ),
]
LAST = "Bueno, ya llegué a la casa. ¿Qué me recomiendas hacer hoy para descansar un rato?"


def messages() -> list[dict[str, str]]:
    """A different start on each call keeps DeepInfra's cache from speeding it up."""
    result = [{"role": "system", "content": f"Conversación {uuid.uuid4()}.\n{SYSTEM}"}]
    size = 0
    while size < CHARACTERS:
        for said, answered in EXCHANGES:
            said = said.format(n=random.randint(4, 900))
            result += [
                {"role": "user", "content": said},
                {"role": "assistant", "content": answered},
            ]
            size += len(said) + len(answered)
    return [*result, {"role": "user", "content": LAST}]


def measure(
    client: DeepInfra,
    models: list[Model],
    per_model: int,
    batches: int,
    hours: float,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Spread the calls over several hours. Running it again finishes what is missing."""
    done = defaultdict(int)
    for record in client.ledger.records():
        if record["kind"] == KIND:
            done[record["model"]] += 1
    pending = {model.name: per_model - done[model.name] for model in models}
    size = math.ceil(per_model / batches)
    pause = hours * 3600 / max(batches - 1, 1)
    while any(count > 0 for count in pending.values()):
        for _ in range(size):
            for model in random.sample(models, len(models)):
                if pending[model.name] <= 0:
                    continue
                pending[model.name] -= 1
                try:
                    client.ask(model, messages(), KIND)
                except CallFailed as error:
                    print(f"{model.name}: {error}", flush=True)
        left = sum(max(count, 0) for count in pending.values())
        print(f"{left} calls left. Spent {client.ledger.spent():.4f} USD.", flush=True)
        if left:
            sleep(pause)


def percentile(values: list[float], share: float) -> float:
    """The smallest value that covers that share of the measurements."""
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]


def report(records: list[dict]) -> str:
    lines = [
        "| Model | Replies | Median s | P95 s | Failed | Retries | Input tokens | Cached "
        "| Reasoning | USD per reply |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    groups = defaultdict(list)
    for record in records:
        if record["kind"] == KIND:
            groups[record["model"]].append(record)
    for name, calls in groups.items():
        good = [call for call in calls if call["ok"]]
        retries = sum(call["retries"] for call in calls)
        failed = len(calls) - len(good)
        if not good:
            lines.append(f"| {name} | 0 | - | - | {failed} | {retries} | - | - | - | - |")
            continue
        seconds = [call["total_seconds"] for call in good]

        def average(field: str, good: list[dict] = good) -> float:
            return sum(call[field] or 0 for call in good) / len(good)

        lines.append(
            f"| {name} | {len(good)} | {percentile(seconds, 0.5):.1f} "
            f"| {percentile(seconds, 0.95):.1f} | {failed} | {retries} "
            f"| {average('prompt_tokens'):.0f} | {average('cached_tokens'):.0f} "
            f"| {average('reasoning_tokens'):.0f} | {average('cost'):.6f} |"
        )
    return "\n".join(lines)

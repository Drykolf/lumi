"""Points out suspicious replies. It never discards anything: the owner decides."""

import re
from collections import Counter

TAG = re.compile(r"\[[a-zA-Z_]{3,}\]|\{[^}]+\}")
REASONING = re.compile(r"</?think|<\|", re.IGNORECASE)
OTHER_SCRIPT = re.compile(
    r"[\u0370-\u052f\u0590-\u06ff\u0900-\u0dff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
)
ENGLISH = re.compile(
    r"\b(the|and|with|you|your|that|this|what|but|is|are|was|for|not|have|it's|i'm|don't)\b",
    re.IGNORECASE,
)
EMOJI = re.compile(r"[\u2600-\u27bf\U0001f000-\U0001faff]")
SELF_DESCRIPTION = re.compile(
    r"no (hablo|opino) por|soy (muy )?(directa|honesta|sincera|reservada|exigente|perfeccionista)"
    r"|mi (personalidad|forma de ser|naturaleza|humor)|como (una )?(ia|inteligencia artificial)\b"
    r"|mi (entrenamiento|programación)|mis (sistemas|parámetros)|estoy (diseñada|programada)",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r"[.!?…]+\s+|\n+")
CHOPPY_RUN = 4
CHOPPY_WORDS = 5


def check_reply(text: str) -> list[str]:
    if not text:
        return ["empty reply"]
    found = []
    if TAG.search(text):
        found.append("emotion tag or inner thought")
    if REASONING.search(text):
        found.append("visible reasoning")
    if OTHER_SCRIPT.search(text) or len(ENGLISH.findall(text)) >= 3:
        found.append("another language")
    if EMOJI.search(text):
        found.append("emoji")
    if SELF_DESCRIPTION.search(text):
        found.append("describes herself")
    if _is_choppy(text):
        found.append("choppy sentences")
    return found


def repeated_openings(replies: list[str], times: int = 3) -> list[str]:
    openings = Counter(
        " ".join(re.findall(r"\w+", reply.lower())[:2]) for reply in replies if reply
    )
    return [f"{opening} ({count})" for opening, count in openings.items() if count >= times]


def _is_choppy(text: str) -> bool:
    run = 0
    for sentence in SENTENCE_END.split(text):
        words = len(sentence.split())
        if words:
            run = run + 1 if words <= CHOPPY_WORDS else 0
        if run >= CHOPPY_RUN:
            return True
    return False

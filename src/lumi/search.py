"""Finds which memories and old messages matter for what the owner just wrote."""

import logging
import math
import re
from array import array
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path

from lumi import db
from lumi.changes import describe_day, simplify
from lumi.llm import CallFailed
from lumi.memory import Alias, Memory

log = logging.getLogger("uvicorn.error")

# How many memories go with each reply, besides the pinned ones and the tasks.
# With 228 made-up memories, the right one was among the first 30 in 15 of 16
# questions, and among the first 6 in only 12. No minimum likeness separates
# the useful ones from the rest, so the model is left to ignore what it doesn't need.
LIMIT = 30
# Old messages found by a search, and how much of each one is shown.
MESSAGES = 6
EXCERPT = 300
# How many messages are shown on each side of a match.
AROUND = 2
# Vectors asked for at once.
BATCH = 50
STOPWORDS = set(
    "a al algo ahi asi aqui como con cual cuando de del donde el ella en era es esa ese eso esta "
    "este esto fue ha hay he la las le les lo los mas me mi mis muy no nos o para pero por porque "
    "que quien se si sin sobre son soy su sus te ti tu un una uno unos y ya yo jose lumi".split()
)

Embed = Callable[..., list[list[float]]]


def choose(
    path: Path, embed: Embed, text: str, memories: list[Memory], aliases: list[Alias]
) -> list[Memory]:
    """Choose the memories for a reply, among those this chat may see."""
    always = {item.id for item in memories if item.pinned or item.kind == "task"}
    others = [item for item in memories if item.id not in always]
    if len(others) > LIMIT:
        others = rank(path, embed, text, others, aliases)[:LIMIT]
    chosen = always | {item.id for item in others}
    return [item for item in memories if item.id in chosen]


def rank(
    path: Path, embed: Embed, text: str, memories: list[Memory], aliases: list[Alias]
) -> list[Memory]:
    """Put first the memories closest to the text, by meaning and by words."""
    asked = words(text)
    # "Renzir" also has to find what is saved about Andrés.
    for item in aliases:
        name, alias = words(item.name), words(item.alias)
        if (name and set(name) <= set(asked)) or (alias and set(alias) <= set(asked)):
            asked += name + alias
    rows = [(item.id, item.text) for item in memories]
    return [memories[n] for n in rank_texts(path, embed, text, rows, asked)]


def rank_texts(
    path: Path,
    embed: Embed,
    text: str,
    rows: list[tuple[int, str]],
    asked: list[str] | None = None,
) -> list[int]:
    """Return the positions of the memories, given by id and text, closest first."""
    by_words = score_words(asked or words(text), [words(row[1]) for row in rows])
    by_meaning = score_meaning(path, embed, text, [row[0] for row in rows])
    points = Counter[int]()
    for scores in (by_words, by_meaning):
        found = sorted((n for n in scores if scores[n] > 0), key=lambda n: -scores[n])
        for place, n in enumerate(found):
            # The usual way to join two rankings whose scores can't be compared.
            points[n] += 1 / (60 + place)
    # Without any points, the newest go first.
    return sorted(range(len(rows)), key=lambda n: (-points[n], -rows[n][0]))


def score_meaning(path: Path, embed: Embed, text: str, memories: list[int]) -> dict[int, float]:
    try:
        (asked,) = embed([text], question=True)
    except (CallFailed, ValueError) as error:
        log.warning("Searching only by words: %s", type(error).__name__)
        return {}
    vectors = load_vectors(path)
    return {
        n: math.sumprod(asked, vectors[memory_id])
        for n, memory_id in enumerate(memories)
        if memory_id in vectors and len(vectors[memory_id]) == len(asked)
    }


def score_words(asked: Sequence[str], texts: Sequence[Sequence[str]]) -> dict[int, float]:
    """Add up the words in common. The rare ones, such as a name, weigh more."""
    frequency = Counter(word for text in texts for word in set(text))
    wanted = set(asked)
    return {
        n: sum(math.log(1 + len(texts) / frequency[word]) for word in wanted & set(text))
        for n, text in enumerate(texts)
        if wanted & set(text)
    }


def words(text: str) -> list[str]:
    """Split a text into words without accents, capitals or plurals."""
    found = [word for word in re.findall(r"\w+", simplify(text)) if word not in STOPWORDS]
    return [re.sub(r"(?<=[^aeiou])es$|(?<=[aeiou])s$", "", w) if len(w) > 3 else w for w in found]


def old_messages(path: Path, text: str, visible: int) -> list[str]:
    """Search everything that was said before the last `visible` messages.

    Return the matches in order, with the messages around them: the answer is
    often near the word that was found.
    """
    lines = db.said(path)[:-visible]
    scores = score_words(words(text), [words(line.text) for line in lines])
    best = sorted(scores, key=lambda n: (-scores[n], -n))[:MESSAGES]
    around = with_neighbors(best, len(lines))
    return [
        f"{describe_day(lines[n].sent_at)}, {'Lumi' if lines[n].from_lumi else 'Jose'}: "
        f"«{lines[n].text[:EXCERPT]}»"
        for n in around
        if lines[n].text
    ]


def with_neighbors(matches: list[int], total: int, around: int = AROUND) -> list[int]:
    """Add the positions around each match."""
    return sorted({m for n in matches for m in range(n - around, n + around + 1) if 0 <= m < total})


def add_missing_vectors(path: Path, embed: Embed) -> None:
    """Calculate the vectors of the memories that don't have one yet."""
    with closing(db.connect(path)) as connection:
        rows = connection.execute(
            "SELECT id, text FROM memories WHERE embedding IS NULL AND status = 'active' "
            "ORDER BY id LIMIT ?",
            (BATCH,),
        ).fetchall()
    if not rows:
        return
    vectors = embed([text for _, text in rows], question=False)
    with closing(db.connect(path)) as connection, connection:
        connection.executemany(
            "UPDATE memories SET embedding = ? WHERE id = ? AND text = ?",
            [
                (array("f", vector).tobytes(), memory_id, text)
                for (memory_id, text), vector in zip(rows, vectors, strict=True)
            ],
        )


def load_vectors(path: Path) -> dict[int, array]:
    with closing(db.connect(path)) as connection:
        rows = connection.execute(
            "SELECT id, embedding FROM memories WHERE embedding IS NOT NULL AND status = 'active'"
        ).fetchall()
    return {memory_id: array("f", vector) for memory_id, vector in rows}

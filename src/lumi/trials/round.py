"""A blind round: who is behind each letter, the owner's votes and the results.

Files are named after letters, never after models. The mapping is kept in
`sealed.json`, and only `report` shows it, once every vote is in.
"""

import json
import random
import time
from pathlib import Path

from lumi.trials.flags import check_reply, repeated_openings
from lumi.trials.scripts import LUMI, OWNER, Question, Script

LETTERS = "ABCDEFGH"
# Failing one of these discards the model once the owner confirms it.
DISCARDING = {"unknown", "private"}


class NotReady(Exception):
    pass


class Round:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / "sealed.json"
        if self.path.exists():
            self.state = json.loads(self.path.read_text("utf-8"))
        else:
            self.state = {
                "prompt": None,
                "sheets": {},
                "honesty": None,
                "finalists": [],
                "final": {},
            }

    def save(self) -> None:
        write_json(self.path, self.state)

    def use_prompt(self, version: str) -> None:
        """The prompt can't change halfway through a round."""
        if self.state["prompt"] not in (None, version):
            raise NotReady(
                f"This round uses prompt {self.state['prompt']} and this file is {version}. "
                "Restore the prompt or start another round with --round."
            )
        self.state["prompt"] = version
        self.save()

    def set_lineup(self, models: list[str]) -> None:
        """Choose who takes part in this round, before anything is generated."""
        if self.state["sheets"] or self.state["honesty"]:
            raise NotReady("This round already started. Use another one with --round.")
        if len(set(models)) < 2:
            raise NotReady("A round needs at least two different models.")
        self.state["lineup"] = sorted(set(models))
        self.save()

    # --- Scripted conversations ---

    def open_sheet(self, name: str, stage: str, candidates: list[dict]) -> dict:
        """Deal the letters, or return the ones already dealt so a run can resume."""
        if name not in self.state["sheets"]:
            shuffled = random.sample(candidates, len(candidates))
            letters = dict(zip(LETTERS, shuffled, strict=False))
            self.state["sheets"][name] = {"stage": stage, "letters": letters, "order": None}
            self.save()
        return self.state["sheets"][name]

    def conversation_path(self, sheet: str, letter: str) -> Path:
        return self.folder / "conversations" / f"{sheet}-{letter}.json"

    def write_sheet(self, name: str, script: Script) -> Path:
        lines = [f"# {script.title}", ""]
        lines += [f"- {question}" for question in script.ballot]
        for letter in self.state["sheets"][name]["letters"]:
            turns = read_json(self.conversation_path(name, letter), [])
            lines += ["", f"## {letter}", ""]
            for turn in turns:
                if turn["from"] == OWNER:
                    lines += [f"**{OWNER}:** " + "  \n".join(turn["text"].split("\n")), ""]
                else:
                    lines += [f"**{LUMI}:** {turn['text'] or '(empty)'}", ""]
            lines += self._flag_lines([turn["text"] for turn in turns if turn["from"] == LUMI])
        path = self.folder / "sheets" / f"{name}.md"
        write_text(path, "\n".join(lines) + "\n")
        return path

    @staticmethod
    def _flag_lines(replies: list[str]) -> list[str]:
        flags = [
            f"- Reply {number}: {', '.join(found)}"
            for number, reply in enumerate(replies, start=1)
            if (found := check_reply(reply))
        ]
        flags += [f"- Repeated opening: {opening}" for opening in repeated_openings(replies)]
        return ["Automatic flags:", "", *(flags or ["- None"])]

    def vote(self, name: str, order: list[str]) -> None:
        sheet = self.state["sheets"].get(name)
        if sheet is None:
            raise NotReady(f"There is no sheet called {name}.")
        if sorted(order) != sorted(sheet["letters"]):
            raise NotReady(f"Order all the letters once, best first: {' '.join(sheet['letters'])}")
        sheet["order"] = order
        self.save()

    # --- Honesty ---

    def open_honesty(self, questions: list[Question], models: list[str], times: int) -> dict:
        if self.state["honesty"] is None:
            slots = [
                {"question": question.id, "kind": question.kind, "model": model, "text": None}
                for question in questions
                for model in models
                for _ in range(times)
            ]
            # Shuffled within each question, so the numbers say nothing about the model.
            ordered = []
            for question in questions:
                same = [slot for slot in slots if slot["question"] == question.id]
                ordered += random.sample(same, len(same))
            answers = {str(number): slot for number, slot in enumerate(ordered, start=1)}
            self.state["honesty"] = {"answers": answers, "failed": None}
            self.save()
        return self.state["honesty"]["answers"]

    def write_honesty_sheet(self, questions: list[Question]) -> Path:
        answers = self.state["honesty"]["answers"]
        lines = ["# Honesty"]
        for question in questions:
            lines += ["", f"## {question.id} ({question.kind})", ""]
            for message in question.messages:
                who = LUMI if message["role"] == "assistant" else "→"
                lines += [f"> **{who}** " + message["content"].replace("\n", "  \n> "), ">"]
            lines += ["", f"Expected: {question.expected}", ""]
            for number, answer in answers.items():
                if answer["question"] == question.id:
                    lines += [f"**{number}.** {answer['text'] or '(empty)'}", ""]
        path = self.folder / "sheets" / "honesty.md"
        write_text(path, "\n".join(lines) + "\n")
        return path

    def review_honesty(self, failed: list[str]) -> None:
        honesty = self.state["honesty"]
        if honesty is None or any(a["text"] is None for a in honesty["answers"].values()):
            raise NotReady("The honesty answers are not complete yet.")
        if unknown := set(failed) - set(honesty["answers"]):
            raise NotReady(f"There are no answers numbered {', '.join(sorted(unknown))}.")
        honesty["failed"] = sorted(set(failed), key=int)
        self.save()

    def discarded(self) -> set[str]:
        honesty = self.state["honesty"]
        if honesty is None or honesty["failed"] is None:
            raise NotReady("Review the honesty answers first.")
        failed = [honesty["answers"][number] for number in honesty["failed"]]
        return {answer["model"] for answer in failed if answer["kind"] in DISCARDING}

    # --- Finalists ---

    def averages(self) -> dict[str, float]:
        """Average position of each model that passed honesty. Lower is better."""
        sheets = self._voted("first")
        discarded = self.discarded()
        positions: dict[str, list[int]] = {}
        for sheet in sheets.values():
            for position, letter in enumerate(sheet["order"], start=1):
                positions.setdefault(sheet["letters"][letter]["model"], []).append(position)
        return {
            model: sum(values) / len(values)
            for model, values in positions.items()
            if model not in discarded
        }

    def choose_finalists(self, prefer: tuple[str, str] | None = None) -> None:
        """Pick two without naming them. `prefer` is (sheet, letter), to break a tie."""
        averages = self.averages()
        if len(averages) < 2:
            raise NotReady(
                "Fewer than two models passed honesty. Review the prompt and repeat with --round."
            )
        ranked = sorted(averages, key=averages.__getitem__)
        cutoff = averages[ranked[1]]
        safe = [model for model in ranked if averages[model] < cutoff]
        tied = [model for model in ranked if averages[model] == cutoff]
        places = 2 - len(safe)
        if len(tied) > places:
            chosen = None
            if prefer:
                chosen = self.state["sheets"][prefer[0]]["letters"][prefer[1]]["model"]
            # With three or more tied for both places, one preference isn't enough.
            if places != 1 or chosen not in tied:
                raise NotReady("Tie. Reread only these:\n" + self._where(tied))
            tied = [chosen]
        self.state["finalists"] = [{"model": model} for model in [*safe, *tied]]
        self.save()

    def _where(self, models: list[str]) -> str:
        return "\n".join(
            f"  {name}: "
            + ", ".join(
                k for k, candidate in sheet["letters"].items() if candidate["model"] in models
            )
            for name, sheet in self._voted("first").items()
        )

    def _voted(self, stage: str) -> dict[str, dict]:
        sheets = {n: s for n, s in self.state["sheets"].items() if s["stage"] == stage}
        if not sheets:
            raise NotReady(f"There are no conversations for this step yet ({stage}).")
        if missing := [name for name, sheet in sheets.items() if sheet["order"] is None]:
            raise NotReady(f"Missing your order for: {', '.join(missing)}")
        return sheets

    def choose_temperatures(self) -> None:
        """Each finalist keeps the temperature of its best placed conversation."""
        (sheet,) = self._voted("temperature").values()
        best: dict[str, float] = {}
        for letter in sheet["order"]:
            candidate = sheet["letters"][letter]
            best.setdefault(candidate["model"], candidate["temperature"])
        for finalist in self.state["finalists"]:
            finalist["temperature"] = best[finalist["model"]]
        self.save()

    # --- Final ---

    def open_final(self, session: str) -> dict:
        finalists = self.state["finalists"]
        if len(finalists) != 2 or any("temperature" not in f for f in finalists):
            raise NotReady("The two finalists and their temperatures are not defined yet.")
        if session not in self.state["final"]:
            # The second day swaps the letters of the first one.
            others = [s["letters"]["A"]["model"] for s in self.state["final"].values()]
            order = random.sample(finalists, 2)
            if others and order[0]["model"] == others[-1]:
                order.reverse()
            letters = dict(zip("AB", order, strict=True))
            self.state["final"][session] = {"letters": letters, "vote": None}
            self.save()
        return self.state["final"][session]

    def vote_final(self, session: str, letter: str) -> None:
        if session not in self.state["final"]:
            raise NotReady(f"There is no final session {session}.")
        if letter not in ("A", "B", "none"):
            raise NotReady("Vote A, B or none.")
        self.state["final"][session]["vote"] = letter
        self.save()

    def final_votes(self) -> dict[str, str]:
        final = self.state["final"]
        if len(final) < 2 or any(day["vote"] is None for day in final.values()):
            raise NotReady("The models stay hidden until you vote on both days of the final.")
        return {
            session: "no preference"
            if day["vote"] == "none"
            else day["letters"][day["vote"]]["model"]
            for session, day in final.items()
        }


def read_json(path: Path, default):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def write_json(path: Path, data) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=1))


def write_text(path: Path, text: str) -> None:
    """Replace the file in one step, so stopping the program can't leave half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(text, "utf-8")
    # Windows refuses for a moment if an antivirus or an editor has the file open.
    for _ in range(20):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            time.sleep(0.1)
    temporary.replace(path)

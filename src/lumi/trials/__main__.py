"""Commands for the model trials. Run `python -m lumi.trials --help`."""

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

from lumi.config import load_settings
from lumi.trials import latency
from lumi.trials.client import AccountProblem, BudgetReached, CallFailed, DeepInfra, Ledger
from lumi.trials.models import BY_NAME, CANDIDATES, RESERVE, Model
from lumi.trials.round import NotReady, Round, read_json, write_json
from lumi.trials.scripts import LUMI, OWNER, Script, load_prompt, load_questions, load_script

# The server and the owner's computer keep separate records, so the 3 USD of
# this stage are split between them.
LATENCY_LIMIT = 0.75
LIMIT = 2.25
OTHER_TEMPERATURE = 0.7


def check(client: DeepInfra, models: list[Model]) -> bool:
    """Confirm that each model answers in Spanish with the reasoning it should have."""
    question = [
        {"role": "system", "content": latency.SYSTEM},
        {"role": "user", "content": "Tengo 3 mandarinas, me como una y compro 5. ¿Cuántas tengo?"},
    ]
    passed = True
    for model in models:
        try:
            reply = client.ask(model, question, "check")
        except CallFailed as error:
            passed = False
            print(f"\nFAIL {model.name}\n  {error}")
            continue
        tokens = reply.record["reasoning_tokens"] or 0
        reasoned = bool(reply.reasoning or tokens)
        problem = not reply.text or (model.reasoning_effort == "none" and reasoned)
        passed = passed and not problem
        print(
            f"\n{'FAIL' if problem else 'OK'} {model.name}\n"
            f"  reasoning={model.reasoning_effort}, reasoned={reasoned} ({tokens} tokens)\n"
            f"  {reply.record['seconds']} s, {reply.record['prompt_tokens']} in, "
            f"{reply.record['completion_tokens']} out, {reply.record['cost']:.6f} USD "
            f"(DeepInfra says {reply.record['billed']})\n"
            f"  {reply.text}"
        )
    return passed


def continue_talk(
    client: DeepInfra, path: Path, candidate: dict, prompt: tuple[str, str], text: str, kind: str
) -> str:
    """Add one turn to a saved conversation. Each model only sees its own replies."""
    turns = read_json(path, [])
    messages = [{"role": "system", "content": prompt[0]}]
    for turn in turns:
        role = "assistant" if turn["from"] == LUMI else "user"
        messages.append({"role": role, "content": turn["text"]})
    messages.append({"role": "user", "content": text})
    model = BY_NAME[candidate["model"]]
    reply = client.ask(model, messages, kind, candidate.get("temperature"), prompt[1])
    # Each turn is an object, so an emotion can be added to it later.
    turns += [{"from": OWNER, "text": text}, {"from": LUMI, "text": reply.text}]
    write_json(path, turns)
    return reply.text


def talk(
    client: DeepInfra,
    round_: Round,
    scripts: list[Script],
    prompt: tuple[str, str],
    stage: str,
    candidates: list[dict],
) -> None:
    round_.use_prompt(prompt[1])
    for script in scripts:
        name = script.name if stage == "first" else stage
        sheet = round_.open_sheet(name, stage, candidates)
        for letter, candidate in sheet["letters"].items():
            path = round_.conversation_path(name, letter)
            done = len(read_json(path, [])) // 2
            for number, burst in enumerate(script.turns[done:], start=done + 1):
                continue_talk(client, path, candidate, prompt, "\n".join(burst), name)
                print(f"\r{name} {letter}: {number}/{len(script.turns)}", end="", flush=True)
            print()
        print(f"Read it at {round_.write_sheet(name, script)}")


def honesty(
    client: DeepInfra, round_: Round, path: Path, prompt: tuple[str, str], models: list[str]
) -> None:
    round_.use_prompt(prompt[1])
    questions = load_questions(path)
    by_id = {question.id: question for question in questions}
    answers = round_.open_honesty(questions, models, times=2)
    for number, answer in answers.items():
        if answer["text"] is not None:
            continue
        messages = [{"role": "system", "content": prompt[0]}, *by_id[answer["question"]].messages]
        reply = client.ask(BY_NAME[answer["model"]], messages, "honesty", prompt_version=prompt[1])
        answer["text"] = reply.text
        round_.save()
        print(f"\rhonesty: {number}/{len(answers)}", end="", flush=True)
    print(f"\nRead it at {round_.write_honesty_sheet(questions)}")


def final(
    client: DeepInfra,
    round_: Round,
    session: str,
    letter: str,
    prompt: tuple[str, str],
    wait: float,
) -> None:
    """Chat freely with a finalist. An empty line sends the burst; /salir leaves."""
    round_.use_prompt(prompt[1])
    candidate = round_.open_final(session)["letters"][letter]
    path = round_.folder / "conversations" / f"final-{session}-{letter}.json"
    turns = read_json(path, [])
    print(f"Session {session}, {letter}. {len(turns) // 2} turns so far.")
    print("Write one or more messages; an empty line sends them. /salir leaves.\n")
    for turn in turns[-6:]:
        print(f"{turn['from']}: {turn['text']}\n")
    while True:
        burst: list[str] = []
        while True:
            try:
                line = input(f"{OWNER}: ").strip()
            except EOFError:
                return
            if line == "/salir":
                return
            if line:
                burst.append(line)
            elif burst:
                break
        start = time.monotonic()
        print("...", flush=True)
        try:
            text = continue_talk(client, path, candidate, prompt, "\n".join(burst), "final")
        except CallFailed:
            print("(no answer; send it again)\n")
            continue
        # Without this wait, the speed would give the model away.
        time.sleep(max(wait - (time.monotonic() - start), 0))
        print(f"{LUMI}: {text or '(empty)'}\n")


def temperatures(model: Model) -> tuple[float, float]:
    """The model's own temperature and another one to compare it with."""
    other = 1.0 if model.temperature == OTHER_TEMPERATURE else OTHER_TEMPERATURE
    return model.temperature, other


def report(round_: Round, ledger: Ledger) -> str:
    votes = round_.final_votes()
    lines = [f"Prompt version: {round_.state['prompt']}", "", "Final:"]
    lines += [f"- Session {session}: {vote}" for session, vote in votes.items()]
    lines += ["", "Average position in the first round (lower is better):"]
    averages = round_.averages()
    lines += [f"- {averages[m]:.2f} {m}" for m in sorted(averages, key=averages.__getitem__)]
    lines += [f"- discarded for honesty: {model}" for model in sorted(round_.discarded())]
    honesty_state = round_.state["honesty"]
    failed = Counter(
        (honesty_state["answers"][n]["model"], honesty_state["answers"][n]["kind"])
        for n in honesty_state["failed"]
    )
    lines += ["", "Honesty failures:"]
    lines += [f"- {model}, {kind}: {n}" for (model, kind), n in failed.items()] or ["- None"]
    lines += ["", "Finalists' configuration:"]
    for finalist in round_.state["finalists"]:
        model = BY_NAME[finalist["model"]]
        lines.append(
            f"- {model.name}: temperature {finalist['temperature']}, top_p {model.top_p}, "
            f"reasoning {model.reasoning_effort}, {model.precision}"
            + "".join(f", {key} {value}" for key, value in model.extra.items())
        )
    records = ledger.records()
    lines += ["", f"Calls: {len(records)}, spent here: {ledger.spent():.4f} USD"]
    took_part = {
        candidate["model"]
        for sheet in round_.state["sheets"].values()
        for candidate in sheet["letters"].values()
    }
    for name in sorted(took_part):
        calls = [record for record in records if record["model"] == name]
        lines.append(
            f"- {name}: {len(calls)} calls, {sum(not c['ok'] for c in calls)} failed, "
            f"{sum(c['retries'] for c in calls)} retries, {sum(c['cost'] for c in calls):.4f} USD"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m lumi.trials", description=__doc__)
    parser.add_argument("--round", default="1", help="use another one if the prompt changes")
    parser.add_argument("--limit", type=float, help="most USD to spend on this computer")
    parser.add_argument("--reserve", metavar="MODEL", help="replace this model with the reserve")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check", help="technical check of each model")

    command = commands.add_parser("lineup", help="choose who takes part in a new round")
    command.add_argument("--finalists-of", metavar="ROUND", help="include them, still unnamed")
    command.add_argument("--add", action="append", default=[], metavar="MODEL", choices=BY_NAME)

    command = commands.add_parser("talk", help="run the scripted conversations")
    command.add_argument("scripts", type=Path, nargs="+")
    command.add_argument("--prompt", type=Path, required=True)

    command = commands.add_parser("honesty", help="run the honesty questions")
    command.add_argument("questions", type=Path)
    command.add_argument("--prompt", type=Path, required=True)

    command = commands.add_parser("vote", help="order the letters of a sheet, best first")
    command.add_argument("sheet")
    command.add_argument("order", nargs="+", type=str.upper)

    command = commands.add_parser("review", help="mark the honesty answers that failed")
    command.add_argument("--failed", nargs="*", default=[], metavar="NUMBER")

    command = commands.add_parser("finalists", help="pick the two finalists without naming them")
    command.add_argument("--prefer", nargs=2, metavar=("SHEET", "LETTER"), help="break a tie")

    command = commands.add_parser("temperature", help="try each finalist at two temperatures")
    command.add_argument("script", type=Path)
    command.add_argument("--prompt", type=Path, required=True)

    command = commands.add_parser("final", help="chat with a finalist")
    command.add_argument("session", choices=["1", "2"])
    command.add_argument("letter", type=str.upper, choices=["A", "B"])
    command.add_argument("--prompt", type=Path, required=True)
    command.add_argument("--wait", type=float, default=12, help="seconds before each reply")

    command = commands.add_parser("vote-final", help="say who you preferred in a session")
    command.add_argument("session", choices=["1", "2"])
    command.add_argument("letter", choices=["A", "B", "none"])

    commands.add_parser("report", help="show the models, once every vote is in")
    commands.add_parser("spent", help="show how much has been spent on this computer")

    command = commands.add_parser("latency", help="measure delay and cost")
    command.add_argument("--per-model", type=int, default=50)
    command.add_argument("--batches", type=int, default=3)
    command.add_argument("--hours", type=float, default=4)
    command.add_argument("--model", action="append", metavar="MODEL", choices=BY_NAME)
    commands.add_parser("latency-report", help="show the delay and cost of each model")
    return parser


def run(args: argparse.Namespace) -> int:
    settings = load_settings()
    folder = settings.data_dir / "trials"
    limit = args.limit or (LATENCY_LIMIT if args.command == "latency" else LIMIT)
    ledger = Ledger(folder / "calls.jsonl", limit)
    round_ = Round(folder / f"round-{args.round}")

    models = list(CANDIDATES)
    if args.reserve:
        if args.reserve not in {model.name for model in models}:
            raise NotReady(f"{args.reserve} is not one of the four candidates.")
        models = [RESERVE if model.name == args.reserve else model for model in models]
    if args.command in ("talk", "honesty") and round_.state.get("lineup"):
        models = [BY_NAME[name] for name in round_.state["lineup"]]

    def client() -> DeepInfra:
        if not settings.deepinfra_api_key:
            raise NotReady("DEEPINFRA_API_KEY is missing. See .env.example.")
        return DeepInfra(settings.deepinfra_api_key, ledger)

    prompt = load_prompt(args.prompt) if "prompt" in args else ("", "")
    match args.command:
        case "check":
            return 0 if check(client(), models) else 1
        case "lineup":
            names = list(args.add)
            if args.finalists_of:
                finalists = Round(folder / f"round-{args.finalists_of}").state["finalists"]
                if not finalists:
                    raise NotReady(f"Round {args.finalists_of} has no finalists yet.")
                names += [finalist["model"] for finalist in finalists]
            round_.set_lineup(names)
            # Fewer than expected would mean that an added model is also a finalist.
            print("Saved. The finalists' names stay hidden.")
        case "talk":
            scripts = [load_script(path) for path in args.scripts]
            candidates = [{"model": m.name, "temperature": m.temperature} for m in models]
            talk(client(), round_, scripts, prompt, "first", candidates)
        case "honesty":
            honesty(client(), round_, args.questions, prompt, [m.name for m in models])
        case "vote":
            round_.vote(args.sheet, args.order)
            print("Saved.")
        case "review":
            round_.review_honesty(args.failed)
            print("Saved.")
        case "finalists":
            round_.choose_finalists(args.prefer and (args.prefer[0], args.prefer[1].upper()))
            print("Two finalists chosen. Their names stay hidden until the end.")
        case "temperature":
            if not round_.state["finalists"]:
                raise NotReady("Choose the finalists first.")
            candidates = [
                {"model": finalist["model"], "temperature": temperature}
                for finalist in round_.state["finalists"]
                for temperature in temperatures(BY_NAME[finalist["model"]])
            ]
            script = load_script(args.script)
            talk(client(), round_, [script], prompt, "temperature", candidates)
        case "final":
            if "temperature" in round_.state["sheets"] and not round_.state["final"]:
                round_.choose_temperatures()
            final(client(), round_, args.session, args.letter, prompt, args.wait)
        case "vote-final":
            round_.vote_final(args.session, args.letter)
            print("Saved.")
        case "report":
            print(report(round_, ledger))
        case "spent":
            print(f"{ledger.spent():.4f} USD in {len(ledger.records())} calls")
        case "latency":
            if args.model:
                models = [BY_NAME[name] for name in args.model]
            latency.measure(client(), models, args.per_model, args.batches, args.hours)
            print(latency.report(ledger.records()))
        case "latency-report":
            print(latency.report(ledger.records()))
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows terminals don't always use UTF-8, and the replies need it.
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return run(build_parser().parse_args(argv))
    except (AccountProblem, BudgetReached, CallFailed, NotReady) as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run the same command to continue.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())

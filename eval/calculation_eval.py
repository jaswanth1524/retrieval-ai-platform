"""Score SPREADSHEET_CALCULATIONS: questions over spreadsheets whose answers are known.

``eval/corpus_calculations`` holds invented orders and deliveries (CSV), a workbook of machines
and a page of rules; ``eval/datasets/calculation_questions.jsonl`` asks 47 questions of
them. Thirty-two need a figure from every row of a sheet; fifteen must not lead to a
calculation (a rule in the text, or one row's own value). ``--dataset`` takes
``calculation_ranks_questions.jsonl`` too: ranks, the top few, shares and differences.
Asked of a running server through the public API::

    python -m eval.calculation_eval --server http://localhost:8000 --output results.json

The server needs ``SPREADSHEET_CALCULATIONS=true``, ``RAW_DOCUMENT_DIR`` and a model; run
it with the setting off for the comparison. ``--validate-only`` works every labelled
calculation out here and compares it with its label, and needs neither.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api.calculation import Calculation, TableQuery
from api.settings import AppSettings
from api.table_query import calculate
from cli.client import DocragClient, DocragError
from eval.answer_eval import states_facts

EVAL = Path(__file__).resolve().parent
CORPUS = EVAL / "corpus_calculations"
DATASET = EVAL / "datasets" / "calculation_questions.jsonl"


class CalculationDataError(ValueError):
    """The dataset is malformed, or a label isn't what its calculation gives."""


@dataclass(frozen=True)
class CalculationQuestion:
    question: str
    filename: str
    # One wording of every group must be in the answer.
    expect: tuple[tuple[str, ...], ...]
    # The right calculation and its result; None when there is none to do.
    query: TableQuery | None = None
    value: str | None = None
    # With a group: the one the largest result belongs to.
    largest_group: str | None = None


def load_questions(path: Path = DATASET) -> list[CalculationQuestion]:
    questions: list[CalculationQuestion] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            questions.append(
                CalculationQuestion(
                    raw["question"],
                    raw["filename"],
                    tuple(tuple(group) for group in raw["expect"]),
                    _query(raw["query"]) if raw.get("query") else None,
                    raw.get("value"),
                    raw.get("largest_group"),
                )
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise CalculationDataError(f"{path.name} line {number}: {exc!r}") from exc
    if not questions:
        raise CalculationDataError(f"{path.name} holds no questions")
    return questions


def _query(data: dict[str, Any]) -> TableQuery:
    return Calculation.from_dict(
        {"query": data, "value": None, "rows_used": 0, "rows_skipped": 0, "text": ""}
    ).query


def validate(questions: Sequence[CalculationQuestion], corpus: Path = CORPUS) -> None:
    """Each label against its calculation, done here."""

    settings = AppSettings(_env_file=None)  # type: ignore[call-arg]
    for item in questions:
        document = corpus / item.filename
        if not document.is_file():
            raise CalculationDataError(f"{item.filename} is not in {corpus.name}")
        if item.query is None:
            continue
        found = calculate(item.query, item.filename, document.read_bytes(), settings)
        if not same_figure(found.value, item.value):
            raise CalculationDataError(f"{item.question}: {found.value}, labelled {item.value}")
        if item.largest_group is not None and found.groups[0].group != item.largest_group:
            raise CalculationDataError(f"{item.question}: largest is {found.groups[0].group}")


def same_figure(one: str | None, other: str | None) -> bool:
    """Whether two written figures are one: "$4,941.00" and "$4,941"."""

    def bare(text: str) -> str:
        return text.removesuffix(".00").replace(",", "")

    return one is not None and other is not None and bare(one) == bare(other)


def score(item: CalculationQuestion, answer: str, sources: Sequence[dict[str, Any]]) -> str:
    """How the calculation came out. Where one is needed: ``calculated``, ``wrong`` (another
    figure) or ``missing``. Where none is: ``none``, or ``uncalled`` when one was done."""

    done = next((each["calculation"] for each in sources if each.get("calculation")), None)
    if item.query is None:
        return "none" if done is None else "uncalled"
    if done is None:
        return "missing"
    if not same_figure(done["value"], item.value):
        return "wrong"
    if item.largest_group is not None and not done["query"].get("group_by"):
        return "wrong"
    if done["query"].get("group_by_period") != item.query.group_by_period:
        # Every order date on its own has the months' total too.
        return "wrong"
    return "calculated"


def metrics(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    needed = [row for row in rows if row["needed"]]
    others = [row for row in rows if not row["needed"]]

    def share(part: Sequence[dict[str, Any]], **where: Any) -> float:
        hits = sum(1 for row in part if all(row[key] == value for key, value in where.items()))
        return round(hits / len(part), 4) if part else 0.0

    return {
        "needed": len(needed),
        "answered_right": share(needed, right=True),
        "calculated": share(needed, calculation="calculated"),
        "calculated_wrong": share(needed, calculation="wrong"),
        "others": len(others),
        "others_answered_right": share(others, right=True),
        "others_calculated": share(others, calculation="uncalled"),
    }


def run(
    client: DocragClient,
    questions: Sequence[CalculationQuestion],
    *,
    corpus: Path = CORPUS,
    provider: str | None = None,
    parallel: int = 1,
) -> dict[str, Any]:
    """Upload the documents, ask every question over all of them (``parallel`` at once,
    for a hosted model), and score the answers."""

    for filename in sorted({item.filename for item in questions}):
        client.wait_for_job(str(client.upload(corpus / filename)["job_id"]))

    def ask(item: CalculationQuestion) -> dict[str, Any]:
        began = time.monotonic()
        try:
            result = client.ask(item.question, provider=provider)
        except DocragError as exc:
            return _row(item, {}, error=str(exc))
        done = result.done
        row = _row(item, done)
        return {**row, "seconds": round(time.monotonic() - began, 1)}

    with ThreadPoolExecutor(max_workers=parallel) as pool:
        rows = list(pool.map(ask, questions))
    return {"metrics": metrics(rows), "rows": rows}


def is_right(item: CalculationQuestion, done: Mapping[str, Any]) -> bool:
    """The answer states the facts, and doesn't refuse: "the context doesn't say; it only
    mentions a sum of 173" has the figure and still tells the reader there is none."""

    if done.get("answer_status") == "insufficient_context":
        return False
    return bool(states_facts(str(done.get("answer") or ""), item.expect))


def _row(
    item: CalculationQuestion, done: Mapping[str, Any], error: str | None = None
) -> dict[str, Any]:
    answer, sources = str(done.get("answer") or ""), done.get("sources") or []
    return {
        "question": item.question,
        "needed": item.query is not None,
        "right": is_right(item, done),
        "answer_status": done.get("answer_status"),
        "calculation": score(item, answer, sources),
        "done": next((s["calculation"]["text"] for s in sources if s.get("calculation")), None),
        "answer": answer,
        "error": error,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.calculation_eval", description=__doc__)
    parser.add_argument("--server", help="the DocRAG server's URL (default: DOCRAG_URL)")
    parser.add_argument("--provider", help="the answering provider (default: the server's)")
    parser.add_argument("--parallel", type=int, default=1, help="questions asked at once")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--output", type=Path, help="write metrics and every answer as JSON")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        questions = load_questions(args.dataset)
        if args.validate_only:
            validate(questions, args.corpus)
            needed = sum(1 for item in questions if item.query is not None)
            print(f"{len(questions)} questions, {needed} calculations: OK")
            return 0
    except CalculationDataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        with DocragClient(args.server) as client:
            results = run(
                client,
                questions,
                corpus=args.corpus,
                provider=args.provider,
                parallel=args.parallel,
            )
    except DocragError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.output:
        args.output.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(results["metrics"], indent=2))
    failed = [row for row in results["rows"] if row["error"]]
    if failed:
        print(f"{len(failed)} not answered: {failed[0]['error']}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

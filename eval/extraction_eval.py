"""Score structured extraction (``POST /extractions``) against documents whose values
are known.

``eval/corpus_extraction`` holds invented documents longer than one extraction prompt
(``SUMMARY_BATCH_CHARS``), with facts from the first page to the last annex;
``eval/datasets/extraction_fields.jsonl`` names twenty fields of each, a few of which
the document doesn't state. The documents are uploaded to a running server and every
field is asked for at each list size (one at a time, then in lists of 5, 10 and 20: a
short list and a long one fail in different ways), through the public API, so the same
run scores any version of the server::

    python -m eval.extraction_eval --server http://localhost:8000 --output results.json

The server needs ``EXTRACTION_ENABLED=true`` and a model; the key is ``DOCRAG_API_KEY``.
``--validate-only`` checks the labels against the documents and needs neither.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api.extraction import EXTRACTION_MAX_FIELDS
from cli.client import DocragClient
from cli.document_commands import follow_extraction
from eval.answer_eval import _normalized, states_facts

EVAL = Path(__file__).resolve().parent
CORPUS = EVAL / "corpus_extraction"
DATASET = EVAL / "datasets" / "extraction_fields.jsonl"
SIZES = (1, 5, 10, 20)
POLL_SECONDS = 0.5


class ExtractionDataError(ValueError):
    """The dataset is malformed, or says something its document doesn't."""


@dataclass(frozen=True)
class ExpectedField:
    name: str
    description: str
    # One wording of every group must be in the value; empty: the document doesn't say.
    expect: tuple[tuple[str, ...], ...] = ()
    # The document's own words that state it, for whether the citation is right.
    passage: str = ""


@dataclass(frozen=True)
class ExtractionExample:
    filename: str
    fields: tuple[ExpectedField, ...]


def load_examples(path: Path = DATASET, corpus: Path = CORPUS) -> list[ExtractionExample]:
    """The dataset, each label checked against the document it is about."""

    examples: list[ExtractionExample] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            fields = tuple(
                ExpectedField(
                    item["name"],
                    item["description"],
                    tuple(tuple(group) for group in item.get("expect", [])),
                    item.get("passage", ""),
                )
                for item in raw["fields"]
            )
            example = ExtractionExample(raw["filename"], fields)
        except (ValueError, KeyError, TypeError) as exc:
            raise ExtractionDataError(f"{path.name} line {number}: {exc!r}") from exc
        _check(example, corpus)
        examples.append(example)
    if not examples:
        raise ExtractionDataError(f"{path.name} holds no examples")
    return examples


def _check(example: ExtractionExample, corpus: Path) -> None:
    document = corpus / example.filename
    if not document.is_file():
        raise ExtractionDataError(f"{example.filename} is not in {corpus.name}")
    text = _normalized(document.read_text(encoding="utf-8"))
    if not 0 < len(example.fields) <= EXTRACTION_MAX_FIELDS:
        raise ExtractionDataError(f"{example.filename}: 1 to {EXTRACTION_MAX_FIELDS} fields")
    if len({item.name for item in example.fields}) != len(example.fields):
        raise ExtractionDataError(f"{example.filename}: a field is named twice")
    for item in example.fields:
        if not item.expect:
            continue
        if not item.passage or _normalized(item.passage) not in text:
            raise ExtractionDataError(f"{example.filename}: {item.name}'s passage isn't in it")
        if not states_facts(text, item.expect):
            raise ExtractionDataError(f"{example.filename}: {item.name}'s value isn't in it")


def score_value(expected: ExpectedField, value: dict[str, Any], texts: dict[str, str]) -> str:
    """How one value came out. A stated field: ``correct``, ``uncited`` (right, citing
    nothing), ``miscited`` (right, citing passages that don't state it), ``wrong`` or
    ``missed`` (read as not found). One the document doesn't state: ``declined``,
    ``invented``, or ``unread`` when no value came back (the document's row failed).
    ``texts``: the document's passages by chunk id."""

    status = value.get("status")
    if not expected.expect:
        if status is None:
            return "unread"
        return "declined" if status == "not_found" else "invented"
    if status in (None, "not_found"):
        return "missed"
    if not states_facts(str(value.get("value") or ""), expected.expect):
        return "wrong"
    cited = [texts.get(str(source.get("chunk_id")), "") for source in value.get("sources") or []]
    if not cited:
        return "uncited"
    passage = _normalized(expected.passage)
    return "correct" if any(passage in text for text in cited) else "miscited"


def extraction_metrics(outcomes: Iterable[str]) -> dict[str, float]:
    """Rates over the fields a document states, and over those it doesn't. ``unread``
    ones (counted only when there are any) say nothing about the model: in neither."""

    counted: dict[str, int] = {}
    for outcome in outcomes:
        counted[outcome] = counted.get(outcome, 0) + 1
    unstated = counted.get("declined", 0) + counted.get("invented", 0)
    unread = counted.get("unread", 0)
    stated = sum(counted.values()) - unstated - unread
    metrics: dict[str, float] = {"stated": stated, "unstated": unstated}
    right = sum(counted.get(name, 0) for name in ("correct", "uncited", "miscited"))
    if stated:
        metrics["value_accuracy"] = round(right / stated, 4)
        metrics["cited_accuracy"] = round(counted.get("correct", 0) / stated, 4)
        metrics["missed_rate"] = round(counted.get("missed", 0) / stated, 4)
        metrics["wrong_rate"] = round(counted.get("wrong", 0) / stated, 4)
    if unstated:
        metrics["invented_rate"] = round(counted.get("invented", 0) / unstated, 4)
    if unread:
        metrics["unread"] = unread
    return metrics


def _passages(client: DocragClient, filename: str) -> dict[str, str]:
    texts: dict[str, str] = {}
    start = 1
    while True:
        page = client.content(filename, start=start, end=start + 99)
        chunks = page.get("chunks", [])
        texts.update({str(c["chunk_id"]): _normalized(str(c["text"])) for c in chunks})
        start += 100
        if not chunks or start > int(page.get("total_chunks") or 0):
            return texts


def run(
    client: DocragClient,
    examples: Sequence[ExtractionExample],
    sizes: Sequence[int] = SIZES,
    *,
    corpus: Path = CORPUS,
    poll: float = POLL_SECONDS,
) -> dict[str, Any]:
    """Upload each document, extract all its fields in lists of N for every size N, and
    score them."""

    for example in examples:
        job = client.upload(corpus / example.filename)
        client.wait_for_job(str(job["job_id"]))
    texts = {example.filename: _passages(client, example.filename) for example in examples}
    results: list[dict[str, Any]] = []
    for size in sizes:
        lists = [
            (example, example.fields[first : first + size])
            for example in examples
            for first in range(0, len(example.fields), size)
        ]
        for example, fields in lists:
            asked = [{"name": item.name, "description": item.description} for item in fields]
            began = time.monotonic()
            started = client.start_extraction(asked, [example.filename])
            job = follow_extraction(client, str(started["extraction_id"]), poll)
            row: dict[str, Any] = next(iter(job.get("rows") or []), {})
            values = {value.get("field"): value for value in row.get("values") or []}
            results.append(
                {
                    "filename": example.filename,
                    "size": size,
                    "seconds": round(time.monotonic() - began, 1),
                    "error": row.get("error") or job.get("error"),
                    "truncated": bool(row.get("truncated")),
                    "prompt_cut": bool(row.get("prompt_cut")),
                    "fields": [
                        {
                            "name": item.name,
                            "outcome": score_value(
                                item, values.get(item.name, {}), texts[example.filename]
                            ),
                            "value": values.get(item.name, {}).get("value"),
                        }
                        for item in fields
                    ],
                }
            )
    return {
        "metrics": {
            str(size): extraction_metrics(
                field["outcome"]
                for row in results
                if row["size"] == size
                for field in row["fields"]
            )
            for size in sizes
        },
        "rows": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.extraction_eval", description=__doc__)
    parser.add_argument("--server", help="the DocRAG server's URL (default: DOCRAG_URL)")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument(
        "--size",
        type=int,
        action="append",
        help="fields asked at once (repeatable; default 1, 5, 10 and 20)",
    )
    parser.add_argument("--output", type=Path, help="write metrics and every value as JSON")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        examples = load_examples(args.dataset, args.corpus)
    except ExtractionDataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.validate_only:
        fields = [item for example in examples for item in example.fields]
        stated = sum(1 for item in fields if item.expect)
        print(f"{len(examples)} documents, {len(fields)} fields, {stated} stated: OK")
        return 0
    with DocragClient(args.server) as client:
        results = run(client, examples, args.size or SIZES, corpus=args.corpus)
    if args.output:
        args.output.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(results["metrics"], indent=2))
    return 1 if any(row["error"] for row in results["rows"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())

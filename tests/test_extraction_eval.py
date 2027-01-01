"""The extraction test set: its labels hold, and values are scored as they should be."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from api.settings import AppSettings
from eval.extraction_eval import (
    CORPUS,
    ExpectedField,
    ExtractionDataError,
    extraction_metrics,
    load_examples,
    main,
    run,
    score_value,
)

STATED = ExpectedField("rent", "", (("21,500", "21500"),), "The rent is 21,500 euros")
LISTED = ExpectedField("towns", "", (("Odense",), ("Kolding",)), "in Odense and Kolding")
UNSTATED = ExpectedField("broker", "")
TEXTS = {"c1": "the rent is 21,500 euros a month.", "c2": "in odense and kolding", "c3": "else"}


def test_the_committed_set_holds_and_is_longer_than_one_prompt() -> None:
    examples = load_examples()
    assert {example.filename for example in examples} == {p.name for p in CORPUS.glob("*.md")}
    budget = AppSettings.model_fields["summary_batch_chars"].default
    for example in examples:
        assert len(example.fields) == 20
        assert len((CORPUS / example.filename).read_text(encoding="utf-8")) > 1.25 * budget
        assert sum(not item.expect for item in example.fields) == 2
    assert main(["--validate-only"]) == 0


@pytest.mark.parametrize(
    ("field", "value", "outcome"),
    [
        (STATED, {"status": "found", "value": "21,500 EUR", "sources": ["c1"]}, "correct"),
        (STATED, {"status": "found", "value": "21,500 EUR", "sources": ["c3"]}, "miscited"),
        (STATED, {"status": "unsupported", "value": "21500"}, "uncited"),
        (STATED, {"status": "found", "value": "2,150", "sources": ["c1"]}, "wrong"),
        (STATED, {"status": "not_found"}, "missed"),
        (STATED, {}, "missed"),
        (LISTED, {"status": "found", "value": "Odense, Kolding", "sources": ["c2"]}, "correct"),
        (LISTED, {"status": "found", "value": "Odense", "sources": ["c2"]}, "wrong"),
        (UNSTATED, {"status": "not_found"}, "declined"),
        (UNSTATED, {"status": "found", "value": "2%", "sources": ["c1"]}, "invented"),
    ],
)
def test_a_value_is_scored(field: ExpectedField, value: dict[str, Any], outcome: str) -> None:
    sources = [{"chunk_id": name} for name in value.get("sources", [])]
    assert score_value(field, {**value, "sources": sources}, TEXTS) == outcome


def test_the_rates_keep_stated_and_unstated_fields_apart() -> None:
    metrics = extraction_metrics(["correct", "miscited", "missed", "wrong", "declined", "invented"])
    assert metrics == {
        "stated": 4,
        "unstated": 2,
        "value_accuracy": 0.5,
        "cited_accuracy": 0.25,
        "missed_rate": 0.25,
        "wrong_rate": 0.25,
        "invented_rate": 0.5,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"passage": "The rent is 9 euros"},
        {"expect": [["9 euros"]]},
        {"passage": ""},
    ],
)
def test_a_label_its_document_does_not_hold_is_refused(
    tmp_path: Path, change: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.md").write_text("The rent is 21,500 euros.")
    good = {"name": "rent", "description": "", "expect": [["21,500"]], "passage": "The rent is"}
    dataset = tmp_path / "set.jsonl"
    dataset.write_text(json.dumps({"filename": "a.md", "fields": [good]}))
    assert len(load_examples(dataset, tmp_path)) == 1
    dataset.write_text(json.dumps({"filename": "a.md", "fields": [{**good, **change}]}))
    with pytest.raises(ExtractionDataError):
        load_examples(dataset, tmp_path)
    assert main(["--validate-only", "--dataset", str(dataset), "--corpus", str(tmp_path)]) == 2
    assert "error:" in capsys.readouterr().err


class _Server:
    def __init__(self) -> None:
        self.asked: list[int] = []

    def upload(self, path: Path) -> dict[str, Any]:
        return {"job_id": path.name}

    def wait_for_job(self, job_id: str) -> dict[str, Any]:
        return {"state": "done"}

    def content(self, filename: str, start: int, end: int) -> dict[str, Any]:
        text = (CORPUS / filename).read_text(encoding="utf-8")
        chunks = [{"chunk_id": "all", "text": text}] if start == 1 else []
        return {"chunks": chunks, "total_chunks": 1}

    def start_extraction(self, fields: list[Any], filenames: list[str]) -> dict[str, Any]:
        self.asked.append(len(fields))
        return {"extraction_id": filenames[0]}

    def extraction(self, extraction_id: str) -> dict[str, Any]:
        rent = {
            "field": "monthly_rent",
            "status": "found",
            "value": "21,500 euros",
            "sources": [{"chunk_id": "all"}],
        }
        return {"state": "done", "rows": [{"filename": extraction_id, "values": [rent]}]}


def test_a_run_asks_each_size_and_scores_the_rows() -> None:
    server = _Server()
    examples = [item for item in load_examples() if item.filename == "office_lease.md"]
    results = run(server, examples, (5, 20), poll=0.0)  # type: ignore[arg-type]
    # Every field at every size.
    assert server.asked == [5, 5, 5, 5, 20]
    assert results["metrics"]["5"]["stated"] == results["metrics"]["20"]["stated"] == 18
    assert results["metrics"]["20"]["value_accuracy"] == round(1 / 18, 4)
    outcomes = {field["name"]: field["outcome"] for field in results["rows"][0]["fields"]}
    assert outcomes["monthly_rent"] == "correct" and outcomes["tenant"] == "missed"


def test_a_field_that_was_never_read_is_not_invented() -> None:
    unstated = ExpectedField("broker", "")
    assert score_value(unstated, {}, {}) == "unread"
    # Nor is it declined, which would credit the model with an answer it never gave.
    assert extraction_metrics(["unread"]) == {"stated": 0, "unstated": 0, "unread": 1}
    both = extraction_metrics(["correct", "declined", "invented", "unread"])
    assert both["stated"] == 1 and both["value_accuracy"] == 1.0
    assert both["unstated"] == 2 and both["invented_rate"] == 0.5


def test_an_errored_document_invents_nothing(tmp_path: Path) -> None:
    from eval.extraction_eval import load_examples

    class Failing(_Server):
        def extraction(self, extraction_id: str) -> dict[str, Any]:
            return {
                "state": "done",
                "rows": [{"filename": extraction_id, "error": "no", "values": []}],
            }

    examples = [item for item in load_examples() if item.filename == "office_lease.md"]
    metrics = run(Failing(), examples, (20,), poll=0.0)["metrics"]["20"]  # type: ignore[arg-type]
    assert metrics["stated"] == 18 and metrics["missed_rate"] == 1.0
    assert "invented_rate" not in metrics and metrics["unread"] == 2

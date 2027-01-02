"""The calculation test set: its labels hold, and answers are scored as they should be."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.calculation_eval import (
    CORPUS,
    DATASET,
    CalculationDataError,
    CalculationQuestion,
    is_right,
    load_questions,
    main,
    metrics,
    same_figure,
    score,
    validate,
)

TOTAL = {"operation": "sum", "column": "Q1", "sheet": None, "filters": [], "group_by": None}


def _labelled(path: Path, **values: object) -> list[CalculationQuestion]:
    record = {"question": "Total?", "filename": "furniture-orders-2026.csv", "expect": [["1"]]}
    path.write_text(json.dumps({**record, **values}) + "\n")
    return load_questions(path)


def test_the_committed_set_holds() -> None:
    assert main(["--validate-only"]) == 0
    questions = load_questions()
    assert len(questions) == 47 and sum(1 for item in questions if item.query is None) == 15


def test_the_committed_set_of_ranks_and_shares_holds() -> None:
    path = DATASET.with_name("calculation_ranks_questions.jsonl")
    assert main(["--validate-only", "--dataset", str(path)]) == 0
    questions = load_questions(path)
    assert len(questions) == 23 and sum(1 for item in questions if item.query is None) == 3


def test_a_wrong_label_is_refused(tmp_path: Path) -> None:
    units = {**TOTAL, "column": "Units"}
    with pytest.raises(CalculationDataError, match="labelled 7"):
        validate(_labelled(tmp_path / "a.jsonl", query=units, value="7"), CORPUS)
    with pytest.raises(CalculationDataError, match="not in"):
        validate(_labelled(tmp_path / "b.jsonl", filename="x.csv"), CORPUS)
    (tmp_path / "c.jsonl").write_text('{"question": "?"}\n')
    with pytest.raises(CalculationDataError, match="line 1"):
        load_questions(tmp_path / "c.jsonl")


def test_how_a_calculation_is_scored(tmp_path: Path) -> None:
    (needed,) = _labelled(tmp_path / "a.jsonl", query=TOTAL, value="$4,941.00")
    (other,) = _labelled(tmp_path / "b.jsonl")
    right = [{"calculation": {"value": "$4,941", "query": TOTAL}}]
    assert score(needed, "", right) == "calculated"
    assert score(needed, "", [{"calculation": {"value": "$5", "query": TOTAL}}]) == "wrong"
    assert score(needed, "", [{"calculation": None}]) == "missing"
    assert (score(other, "", []), score(other, "", right)) == ("none", "uncalled")
    assert not same_figure(None, None)
    said = {"answer": "The context doesn't say; it only mentions a sum of 1."}
    assert is_right(needed, {**said, "answer_status": "answered"})
    assert not is_right(needed, {**said, "answer_status": "insufficient_context"})
    rows = [
        {"needed": True, "right": True, "calculation": "calculated"},
        {"needed": True, "right": False, "calculation": "wrong"},
        {"needed": False, "right": True, "calculation": "none"},
    ]
    found = metrics(rows)
    assert (found["answered_right"], found["calculated_wrong"]) == (0.5, 0.5)
    assert (found["others_answered_right"], found["others_calculated"]) == (1.0, 0.0)

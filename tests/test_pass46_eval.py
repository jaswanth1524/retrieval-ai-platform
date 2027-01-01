"""Pass 46: eval runs compared, replayed and scored: refusals, baselines that keep their
rows, errored extractions and mixed reference columns."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eval.extraction_eval import ExpectedField, extraction_metrics, run, score_value
from tests.test_extraction_eval import _Server

# ---- harness diff -------------------------------------------------------------------------


# ---- answer baselines ---------------------------------------------------------------------


# ---- replay, extraction, RAGAS ------------------------------------------------------------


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

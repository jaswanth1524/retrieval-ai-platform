"""Pass 46: eval runs compared, replayed and scored: refusals, baselines that keep their
rows, errored extractions and mixed reference columns."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.baseline_guard import dropped
from eval.compare import Run, diff_runs
from eval.extraction_eval import ExpectedField, extraction_metrics, run, score_value
from eval.harness import RetrievalExample, main, run_answer_eval
from eval.ragas_runner import EvaluationExample, run_ragas_evaluation
from eval.replay import RecordingGenerator, ReplayGenerator
from tests.helpers.eval_runs import Collab
from tests.test_eval_harness import ScriptedGenerator, make_settings
from tests.test_extraction_eval import _Server

# ---- harness diff -------------------------------------------------------------------------


def _diff(before: str, after: str, **flags: Any) -> tuple[int, int]:
    def one(status: str) -> Run:
        error = {"error": "timeout"} if status == "error" else {}
        row = {"question": "q", "answer": "", "answer_status": status, **error, **flags}
        return Run("answer", [row])

    diff = diff_runs(one(before), one(after))
    return len(diff.regressed), len(diff.improved)


def test_inventing_an_answer_is_a_regression_on_an_unanswerable_question() -> None:
    unanswerable = {"expect_no_context": True}
    assert _diff("no_context", "answered", **unanswerable) == (1, 0)
    assert _diff("answered", "insufficient_context", **unanswerable) == (0, 1)
    assert _diff("no_context", "empty_scope", **unanswerable) == (0, 0)
    assert _diff("no_context", "error", **unanswerable) == (1, 0)
    # Uncited: it answered, only without saying from what.
    assert _diff("no_context", "uncited", **unanswerable) == (1, 0)


@pytest.mark.parametrize("flags", [{}, {"expect_no_context": False}, {"labelled": False}])
def test_refusing_is_a_regression_on_any_other_question(flags: dict[str, bool]) -> None:
    # {}: a run from before rows carried it. labelled False only means no file is named.
    assert _diff("no_context", "answered", **flags) == (0, 1)
    assert _diff("answered", "no_context", **flags) == (1, 0)


def test_one_run_that_marks_the_question_is_enough() -> None:
    old = Run("answer", [{"question": "q", "answer": "", "answer_status": "no_context"}])
    new = Run(
        "answer",
        [{"question": "q", "answer": "a", "answer_status": "answered", "expect_no_context": True}],
    )
    assert len(diff_runs(old, new).regressed) == 1


def _example(question: str, relevant: tuple[str, ...] = (), **fields: Any) -> RetrievalExample:
    return RetrievalExample(question, None, frozenset(relevant), frozenset(), **fields)


def _answer_run(tmp_path: Path, name: str, reply: str) -> Path:
    examples = [
        *(_example(f"q{n}?", ("a.md",), answer_contains=("c1",)) for n in range(4)),
        _example("unknown?", expect_no_context=True),
    ]
    path = tmp_path / name
    assert run_answer_eval(examples, Collab(ScriptedGenerator(reply)), path) == 0  # type: ignore[arg-type]
    return path


def test_an_answer_run_marks_its_unanswerable_questions(tmp_path: Path) -> None:
    path = _answer_run(tmp_path, "run.json", "It is c1 [1].")
    rows = json.loads(path.read_text())["examples"]
    assert [row["expect_no_context"] for row in rows] == [False] * 4 + [True]


# ---- answer baselines ---------------------------------------------------------------------


def test_a_baseline_made_from_a_run_says_what_is_noise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eval.harness import _check_answer_baseline

    good = _answer_run(tmp_path, "good.json", "It is c1 [1].")
    worse = _answer_run(tmp_path, "worse.json", "It is something else [1].")
    baseline = tmp_path / "baseline.json"
    assert main(["baseline-from", str(good), str(baseline)]) == 0
    capsys.readouterr()
    assert _check_answer_baseline(worse, baseline, 0.06) == 1
    assert "note: fact_hit_rate -1.000" in capsys.readouterr().err
    assert _check_answer_baseline(good, baseline, 0.0) == 0

    kept = json.loads(baseline.read_text())
    whole = json.loads(good.read_text())
    # What the note reads and no more: the answers and their passages stay out of git.
    assert set(kept["examples"][0]) == {"question", "fact_hit", "answer_status", "labelled"}
    assert (kept["fingerprint"], kept["metrics"]) == (whole["fingerprint"], whole["metrics"])
    # The guard judges the metrics alone, whether or not a side has rows.
    bare = {"fingerprint": kept["fingerprint"], "metrics": kept["metrics"]}
    assert dropped(bare, kept) == [] and dropped(kept, bare) == []


def test_a_baseline_keeps_a_failed_rows_error(tmp_path: Path) -> None:
    failed = {"question": "q", "answer": "", "answer_status": "error", "error": "timeout"}
    path, baseline = tmp_path / "run.json", tmp_path / "baseline.json"
    path.write_text(json.dumps({"fingerprint": {}, "metrics": {}, "examples": [failed]}))
    assert main(["baseline-from", str(path), str(baseline)]) == 0
    (row,) = json.loads(baseline.read_text())["examples"]
    assert row == {"question": "q", "answer_status": "error", "error": "timeout"}


# ---- replay, extraction, RAGAS ------------------------------------------------------------


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\x0c"])
def test_a_recorded_reply_with_a_line_separator_replays(tmp_path: Path, separator: str) -> None:
    # splitlines() cut the JSON in two there: the whole recording was unreadable.
    path = tmp_path / "replies.jsonl"
    reply = f"One line{separator}and another [1]."
    ask: Any = [{"role": "user", "content": "q"}]
    settings = make_settings()
    recorder = RecordingGenerator(ScriptedGenerator(reply), path)
    assert recorder.complete(ask, settings) == reply
    assert ReplayGenerator(path).complete(ask, settings) == reply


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


def test_a_first_row_without_a_reference_keeps_the_others(tmp_path: Path) -> None:
    # datasets takes its columns from the first row, and RAGAS checks the first sample's.
    seen: list[dict[str, Any]] = []

    def factory(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        columns = list(rows[0])
        seen.extend({name: row.get(name) for name in columns} for row in rows)
        return seen

    examples = [
        EvaluationExample("q1", "a", ["c"]),
        EvaluationExample("q2", "a", ["c"], "R2"),
        EvaluationExample("q3", "a", ["c"]),
        EvaluationExample("q4", "a", ["c"], "R4"),
    ]
    run_ragas_evaluation(
        examples, evaluate_func=lambda **_: {}, dataset_factory=factory, metric_objects=["m"]
    )
    assert seen[0]["reference"] is not None
    assert {row["user_input"]: row["reference"] for row in seen} == {
        "q1": None,
        "q2": "R2",
        "q3": None,
        "q4": "R4",
    }


def test_ragas_accepts_a_mixed_reference_column() -> None:
    datasets = pytest.importorskip("datasets")
    schema = pytest.importorskip("ragas.dataset_schema")

    seen: dict[str, Any] = {}

    def evaluate(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {}

    run_ragas_evaluation(
        [EvaluationExample("q1", "a", ["c"]), EvaluationExample("q2", "a", ["c"], "R2")],
        evaluate_func=evaluate,
        dataset_factory=datasets.Dataset.from_list,
        metric_objects=["m"],
    )
    samples = schema.EvaluationDataset.from_hf_dataset(seen["dataset"])
    assert "reference" in samples.features()  # what validate_required_columns reads

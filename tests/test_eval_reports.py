"""Eval runs compared and reported."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.compare import Run, diff_runs, format_diff, load_run, ragas_scores, render_report
from eval.harness import RetrievalExample, run_answer_eval
from eval.harness import main as harness_main
from tests.helpers.eval_runs import Collab
from tests.test_eval_harness import ScriptedGenerator


def _retrieval(path: Path, scores: dict[str, float], aggregate: float) -> Path:
    path.write_text(
        json.dumps(
            {
                "aggregate": {"filename": {"hit@1": aggregate, "mrr": aggregate}},
                "per_question": [
                    {"question": q, "filename": {"hit@1": s, "mrr": s}} for q, s in scores.items()
                ],
            }
        )
    )
    return path


def test_a_diff_names_each_question_that_flipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _retrieval(tmp_path / "a.json", {"q1": 1.0, "q2": 0.0, "q3": 1.0}, 0.67)
    after = _retrieval(tmp_path / "b.json", {"q1": 0.0, "q2": 1.0, "q4": 1.0}, 0.67)

    diff = diff_runs(load_run(before), load_run(after))
    assert [c.question for c in diff.regressed] == ["q1"]
    assert [c.question for c in diff.improved] == ["q2"]
    assert diff.only_before == ["q3"] and diff.only_after == ["q4"]
    assert "- q1  [filename hit@1 1.00→0.00; filename mrr 1.00→0.00]" in format_diff(diff)

    assert harness_main(["diff", str(before), str(after)]) == 0
    assert harness_main(["diff", str(before), str(after), "--fail-on-regression"]) == 1
    assert harness_main(["diff", str(before), str(tmp_path / "missing.json")]) == 2
    capsys.readouterr()


def test_answer_runs_diff_on_status_and_facts(tmp_path: Path) -> None:
    before = tmp_path / "a.json"
    after = tmp_path / "b.json"
    before.write_text(
        json.dumps(
            [{"question": "q", "answer": "x", "answer_status": "answered", "fact_hit": True}]
        )
    )
    after.write_text(
        json.dumps(
            [{"question": "q", "answer": "", "answer_status": "answered", "error": "timeout"}]
        )
    )
    diff = diff_runs(load_run(before), load_run(after))
    assert [c.question for c in diff.regressed] == ["q"]
    assert "status answered→error" in diff.regressed[0].details


def test_a_report_is_one_escaped_page(tmp_path: Path) -> None:
    run_path = tmp_path / "answers.json"
    run_path.write_text(
        json.dumps(
            [
                {
                    "question": "<script>alert(1)</script>",
                    "answer": "20 days [1]",
                    "answer_status": "answered",
                    "fact_hit": True,
                    "cited_filenames": ["a.pdf"],
                }
            ]
        )
    )
    ragas = tmp_path / "ragas.json"
    ragas.write_text(json.dumps({"rows": [{"faithfulness": 0.5}, {"faithfulness": 1.0}]}))
    output = tmp_path / "report.html"

    assert (
        harness_main(
            [
                "report",
                str(run_path),
                "--output",
                str(output),
                "--ragas",
                str(ragas),
                "--title",
                "T",
            ]
        )
        == 0
    )
    page = output.read_text()
    assert "<script>alert" not in page and "&lt;script&gt;" in page
    assert "faithfulness" in page and "0.750" in page
    assert "facts stated" in page
    assert ragas_scores({"faithfulness": 0.9, "label": "x"}) == {"faithfulness": 0.9}
    with_base = render_report(load_run(run_path), title="T", base=load_run(run_path))
    assert "0 regressed" in with_base


def test_latency_is_summarized_and_shown_but_never_judged(tmp_path: Path) -> None:
    from eval.compare import render_report
    from eval.harness import latency_summary

    assert latency_summary([]) == {}
    assert latency_summary([10.0, 30.0, 20.0, 400.0]) == {"p50": 20.0, "p95": 400.0, "mean": 115.0}

    before = _retrieval(tmp_path / "a.json", {"q1": 1.0}, 1.0)
    after = _retrieval(tmp_path / "b.json", {"q1": 1.0}, 1.0)
    for path, p50 in ((before, 100.0), (after, 160.0)):
        data = json.loads(path.read_text())
        data["latency_ms"] = {"p50": p50, "p95": p50 * 2, "mean": p50}
        data["per_question"][0]["latency_ms"] = {"total_ms": p50}
        path.write_text(json.dumps(data))

    diff = diff_runs(load_run(before), load_run(after))
    assert not diff.regressed and not diff.improved
    assert "  latency p50: 100 → 160 ms (+60)" in format_diff(diff)
    page = render_report(load_run(after), title="t")
    assert "<td>p50 (ms)</td><td>160</td>" in page


def test_per_format_metrics_are_reported_and_diffed(tmp_path: Path) -> None:
    from eval.compare import render_report

    before = _retrieval(tmp_path / "a.json", {"q1": 1.0}, 1.0)
    after = _retrieval(tmp_path / "b.json", {"q1": 1.0}, 1.0)
    for path, hit in ((before, 1.0), (after, 0.5)):
        data = json.loads(path.read_text())
        data["by_format"] = {
            ".pdf": {"filename": {"hit@1": hit, "questions": 2.0}},
            ".docx": {"filename": {"hit@1": 1.0, "questions": 1.0}},
        }
        path.write_text(json.dumps(data))

    diff = diff_runs(load_run(before), load_run(after))
    assert diff.by_format == [(".pdf filename hit@1", 1.0, 0.5)]
    assert "  .pdf filename hit@1: 1.000 → 0.500 (-0.500)" in format_diff(diff)
    page = render_report(load_run(after), title="t")
    assert "<h2>By format</h2>" in page and "<td>.docx</td>" in page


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

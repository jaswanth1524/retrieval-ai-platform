"""Pass 18: answer-path fixes found in review."""

from __future__ import annotations


def test_answer_rows_say_when_an_answer_was_cut_and_what_it_cost() -> None:
    from eval.answer_eval import AnswerRow, answer_metrics
    from eval.harness import RetrievalExample

    rows = [
        AnswerRow("q1", "a", [""], None, truncated=True, usage=(100, 20), cost_usd=0.001),
        AnswerRow("q2", "a", [""], None, prompt_cut=True, top_rerank_score=0.42),
    ]
    examples = [RetrievalExample(q, None, frozenset(), frozenset()) for q in ("q1", "q2")]
    metrics = answer_metrics(examples, rows)
    assert metrics["truncated_rate"] == 0.5 and metrics["prompt_cut_rate"] == 0.5
    back = [AnswerRow.from_dict(row.to_dict()) for row in rows]
    assert back[0].usage == (100, 20) and back[0].cost_usd == 0.001 and back[0].truncated
    assert back[1].prompt_cut and back[1].top_rerank_score == 0.42


def test_an_answer_run_file_carries_its_settings_and_scores(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from eval.compare import load_run

    rows = [{"question": "q", "answer": "a", "contexts": [""], "answer_status": "answered"}]
    new = tmp_path / "new.json"
    new.write_text(json.dumps({"fingerprint": {}, "metrics": {}, "examples": rows}))
    old = tmp_path / "old.json"
    old.write_text(json.dumps(rows))
    assert load_run(new).kind == "answer" and load_run(old).kind == "answer"
    assert load_run(new).data == load_run(old).data

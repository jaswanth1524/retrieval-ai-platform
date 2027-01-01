"""Pass 18: answer-path fixes found in review."""

from __future__ import annotations

from tests.factories import make_test_settings
from tests.helpers.answers import (
    retrieved_chunk,
    scored_chunk,
)


def test_explain_judges_a_file_by_the_passage_that_got_furthest() -> None:
    from api.explain import explain
    from api.pipeline import RetrievalPhase

    settings = make_test_settings(rerank_min_score=0.3, rerank_top_k=2, rerank_candidates=3)
    # b.md's first fused passage scores under the bar; its second is returned.
    fused = [retrieved_chunk("b1", "b.md"), retrieved_chunk("a1"), retrieved_chunk("b2", "b.md")]
    scored = [
        scored_chunk("a1", 0.9),
        scored_chunk("b2", 0.7, "b.md"),
        scored_chunk("b1", 0.1, "b.md"),
    ]
    phase = RetrievalPhase(
        context_chunks=scored[:2],
        fused_candidates=fused,
        scored_chunks=scored,
        embed_ms=0,
        search_ms=0,
        rerank_ms=0,
    )
    found = explain(phase, settings, filename="b.md")
    assert (found.outcome, found.chunk_id, found.returned_rank) == ("returned", "b2", 2)

    missing = explain(phase, settings, chunk_id="gone", narrowed=True)
    assert missing.outcome == "not_retrieved" and "limited" in missing.detail
    assert "limited" not in explain(phase, settings, chunk_id="gone").detail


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

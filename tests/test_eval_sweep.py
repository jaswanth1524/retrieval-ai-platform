"""The retrieval sweep replays the reranked arm."""

from __future__ import annotations


def test_a_sweep_replays_the_reranked_arm_exactly_and_scores_each_combination() -> None:
    from eval.harness import Collaborators, RetrievalExample, rank_for_question, run_sweep
    from eval.sweep import parse_grid
    from tests.test_eval_harness import (
        FakeEmbeddingProvider,
        FakeRepository,
        FakeReranker,
        _point,
        make_settings,
    )

    points = [_point("c1", "a.md"), _point("c2", "b.md"), _point("c3", "a.md")]
    reranker = FakeReranker(["c3", "c1", "c2"])  # sigmoid scores ~0.95, 0.88, 0.73
    settings = make_settings(rerank_min_score=0.0, rerank_top_k=3)

    class FakeCollaborators(Collaborators):
        def __init__(self) -> None:
            self.settings = settings
            self.repository = FakeRepository(points)
            self.embedding_provider = FakeEmbeddingProvider()
            self.reranker = reranker
            self.generator = None  # type: ignore[assignment]

    example = RetrievalExample(
        question="q",
        reference=None,
        relevant_filenames=frozenset({"b.md"}),
        relevant_chunk_ids=frozenset({"c2"}),
    )
    result = run_sweep(
        [example],
        FakeCollaborators(),
        parse_grid(["rerank_min_score=0.8", "rerank_top_k=1"]),
        (1, 3),
        "chunk.mrr",
    )
    rows = {
        (r["settings"]["rerank_min_score"], r["settings"]["rerank_top_k"]): r
        for r in result["rows"]
    }
    assert len(rows) == 4
    # The current settings replay to exactly what the reranked arm returns.
    actual = rank_for_question(
        "q",
        repository=FakeRepository(points),
        embedding_provider=FakeEmbeddingProvider(),
        reranker=reranker,
        settings=settings,
    )
    assert actual.chunk_ids == ["c3", "c1", "c2"]
    assert rows[(0.0, 3)]["current"] and rows[(0.0, 3)]["aggregate"]["chunk"]["mrr"] == 1 / 3
    # Past the bar or the top-K cut, c2 is gone.
    assert rows[(0.8, 3)]["aggregate"]["chunk"]["mrr"] == 0.0
    assert rows[(0.0, 1)]["aggregate"]["chunk"]["mrr"] == 0.0
    assert result["rows"][0]["settings"] == {"rerank_min_score": 0.0, "rerank_top_k": 3}


def test_a_grid_naming_a_setting_the_sweep_cant_vary_is_refused() -> None:
    import pytest

    from eval.sweep import SweepGridError, parse_grid

    with pytest.raises(SweepGridError, match="rrf_k"):
        parse_grid(["rrf_k=30,60"])
    with pytest.raises(SweepGridError):
        parse_grid(["rerank_top_k=four"])

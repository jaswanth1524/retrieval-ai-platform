"""Pass 17: answer-path fixes."""

from __future__ import annotations

from qdrant_client import QdrantClient

from tests.factories import make_test_settings
from tests.helpers.answers import (
    retrieved_chunk,
    scored_chunk,
)


def test_a_search_explains_where_an_expected_passage_was_lost() -> None:
    from api.explain import explain
    from api.pipeline import RetrievalPhase

    settings = make_test_settings(rerank_min_score=0.3, rerank_top_k=1, rerank_candidates=3)
    fused = [retrieved_chunk(c) for c in ("c1", "c2", "c3", "c4", "c5")]
    scored = [scored_chunk("c1", 0.9), scored_chunk("c2", 0.6), scored_chunk("c3", 0.1)]
    phase = RetrievalPhase(
        context_chunks=[scored[0]],
        fused_candidates=fused,
        scored_chunks=scored,
        embed_ms=0,
        search_ms=0,
        rerank_ms=0,
        leg_ranks={"p-c4": [7, None]},
    )
    outcomes = {
        c: explain(phase, settings, chunk_id=c).outcome for c in ("c1", "c2", "c3", "c4", "gone")
    }
    assert outcomes == {
        "c1": "returned",
        "c2": "past_top_k",
        "c3": "below_min_score",
        "c4": "not_scored",
        "gone": "not_retrieved",
    }
    assert explain(phase, settings, chunk_id="c4").dense_rank == 7
    dropped = RetrievalPhase(
        context_chunks=[scored[0]],
        fused_candidates=fused,
        scored_chunks=scored,
        embed_ms=0,
        search_ms=0,
        rerank_ms=0,
        diversity_dropped_ids=frozenset({"p-c2"}),
    )
    loose = make_test_settings(rerank_min_score=0.3, rerank_top_k=5, rerank_candidates=3)
    assert explain(dropped, loose, chunk_id="c2").outcome == "near_duplicate"
    # A filename names its best-fused passage.
    assert explain(phase, settings, filename="a.md").chunk_id == "c1"


def test_search_explain_reports_leg_ranks_and_the_explanation_over_http() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        plain = client.post("/search", json={"query": "alpha"}).json()
        assert plain["explanation"] is None and plain["results"][0]["dense_rank"] is None
        asked = client.post(
            "/search",
            json={"query": "alpha", "explain": True, "expect_filename": "guide.txt"},
        ).json()
        assert asked["explanation"]["outcome"] == "returned"
        assert asked["results"][0]["dense_rank"] == 1
    clear_dependency_caches()

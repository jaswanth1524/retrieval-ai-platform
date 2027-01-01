"""The dense order blended in when the reranker is unsure."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.pipeline import IngestService, RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankOutcome, blended_when_unsure
from tests.factories import in_memory_qdrant, make_test_settings
from tests.helpers.answers import ranked_chunk
from tests.test_pipeline import FakeGenerator, StaticEmbeddingProvider, make_embedding


def _outcome(*scores: float) -> RerankOutcome:
    scored = [ranked_chunk(f"p{index}", score) for index, score in enumerate(scores)]
    return RerankOutcome(scored=scored, kept=[c for c in scored if c.rerank_score >= 0.15][:8])


def test_the_dense_blend_is_off_or_idle_when_the_reranker_is_sure() -> None:
    outcome = _outcome(0.1, 0.05, 0.04)
    reversed_ranks = {"p0": 3, "p1": 2, "p2": 1}
    off = make_test_settings(rerank_dense_blend=0.0)
    assert blended_when_unsure(outcome, reversed_ranks, off) is outcome
    sure = _outcome(0.9, 0.05, 0.04)
    settings = make_test_settings(rerank_dense_blend=0.5)
    assert blended_when_unsure(sure, reversed_ranks, settings) is sure
    assert blended_when_unsure(outcome, {}, settings) is outcome


def test_an_unsure_reranker_is_blended_with_the_dense_order() -> None:
    outcome = _outcome(0.1, 0.05, 0.04)
    settings = make_test_settings(rerank_dense_blend=0.5, rerank_min_score=0.15)
    blended = blended_when_unsure(outcome, {"p0": 9, "p1": 5, "p2": 1}, settings)
    assert [c.point_id for c in blended.scored] == ["p2", "p1", "p0"]
    # Scores are untouched; none clears the floor, so nothing is kept (the fallback
    # then takes the first of `scored`, now the blended order).
    assert [c.rerank_score for c in blended.scored] == [0.04, 0.05, 0.1]
    assert blended.kept == []
    # A small weight leaves the cross-encoder's order.
    lighter = settings.model_copy(update={"rerank_dense_blend": 0.05})
    light = blended_when_unsure(outcome, {"p0": 9, "p1": 5, "p2": 1}, lighter)
    assert [c.point_id for c in light.scored] == ["p0", "p1", "p2"]


def test_a_candidate_the_dense_search_missed_ranks_after_the_ones_it_found() -> None:
    outcome = _outcome(0.2, 0.18, 0.16)
    settings = make_test_settings(rerank_dense_blend=0.9, rerank_min_score=0.17, rerank_top_k=1)
    blended = blended_when_unsure(outcome, {"p1": 1, "p2": 2}, settings)
    assert [c.point_id for c in blended.scored] == ["p1", "p2", "p0"]
    # Kept: the floor and top-K over the new order.
    assert [c.point_id for c in blended.kept] == ["p1"]


class _UnsureReranker:
    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [-3.0 for _ in documents]


class _RecordingRepository:
    def __init__(self, inner: VectorRepository) -> None:
        self.inner = inner
        self.seen: list[tuple[bool, bool]] = []
        self.rank_reads = 0

    def ensure_ready(self, settings: Any) -> None:
        self.inner.ensure_ready(settings)

    def record_leg_ranks(self, *args: Any) -> None:
        self.rank_reads += 1
        self.inner.record_leg_ranks(*args)

    def hybrid_search(self, settings: Any, embedding: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append((bool(settings.trace_leg_ranks), "leg_ranks" in kwargs))
        return self.inner.hybrid_search(settings, embedding, *args, **kwargs)

    def fetch_neighbors(self, settings: Any, filename: str, ordinals: Any) -> Any:
        return self.inner.fetch_neighbors(settings, filename, ordinals)


class _SureReranker:
    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [5.0 for _ in documents]


@pytest.mark.parametrize(
    ("blend", "reranker", "reads"),
    [(0.0, _UnsureReranker(), 0), (0.5, _UnsureReranker(), 1), (0.5, _SureReranker(), 0)],
)
def test_the_blend_reads_the_legs_ranks_only_when_the_reranker_is_unsure(
    blend: float, reranker: Any, reads: int
) -> None:
    # Pass 33: the dense ranks were read with one more Qdrant query on every search;
    # they change the order only under RERANK_DENSE_BLEND_BELOW, so that is when.
    settings = make_test_settings(
        **in_memory_qdrant("pass30_blend"),
        chunk_size_tokens=20,
        chunk_overlap_tokens=0,
        rerank_dense_blend=blend,
    )
    inner = VectorRepository(QdrantClient(":memory:"))
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    repository = _RecordingRepository(inner)
    pipeline = RagPipeline(
        repository=repository,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    phase = pipeline.retrieve("alpha", for_generation=False)
    assert phase.scored_chunks
    assert repository.seen == [(False, blend > 0)]
    assert repository.rank_reads == reads
    if reads:
        assert phase.leg_ranks  # the blend had the dense ranks to work with
    assert settings.trace_leg_ranks is False  # the shared settings are never changed

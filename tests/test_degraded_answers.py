"""Answers that lost a step on the way are marked and never cached."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import pytest

from api.answer_cache import AnswerCache
from api.citations import retry_uncited_answer
from api.llm import ChatMessage, GenerationError, begin_usage, note_degraded, was_degraded
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.helpers.answers import FailingGenerator, done_event, one_document_pipeline
from tests.test_pipeline import FakeGenerator


def test_the_degraded_mark_is_per_answer() -> None:
    begin_usage()
    assert not was_degraded()
    note_degraded()
    assert was_degraded()
    begin_usage()
    assert not was_degraded()


def test_a_failed_citation_retry_marks_the_answer_degraded() -> None:
    begin_usage()
    prompt: list[ChatMessage] = [
        {"role": "system", "content": "Answer from the sources."},
        {"role": "user", "content": "Sources:\n[1] a\n\nQuestion: q"},
    ]
    assert (
        retry_uncited_answer(prompt, "An answer.", FailingGenerator(), make_test_settings(), 3)
        is None
    )
    assert was_degraded()


class _UncitedThenFailing:
    """The answer cites nothing; the citation retry's call fails."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls += 1
        if self.calls > 1:
            raise GenerationError("provider down")
        return "Alpha beta is what the guide covers."

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        yield self.complete(messages, settings)


@pytest.mark.parametrize("stream", [False, True])
def test_an_answer_whose_citation_retry_failed_is_not_cached(stream: bool) -> None:
    from qdrant_client import QdrantClient

    from api.ingest_service import IngestService
    from api.pipeline import RagPipeline
    from api.repository import VectorRepository
    from tests.test_pipeline import (
        FakeReranker,
        ListTraceStore,
        StaticEmbeddingProvider,
        make_embedding,
        make_settings,
    )

    settings = make_settings(citation_retry_mode="llm")
    repository = VectorRepository(QdrantClient(":memory:"))
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    IngestService(repository, embeddings, settings).ingest("guide.txt", b"Intro\nalpha beta")
    cache = AnswerCache(16, 600)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=FakeReranker(),
        generator=_UncitedThenFailing(),
        settings=settings,
        trace_store=ListTraceStore(),
        answer_cache=cache,
    )

    if stream:
        events = list(pipeline.answer_stream("What is alpha?"))
        assert events[-1]["type"] == "done"
    else:
        assert pipeline.answer("What is alpha?").answer
    assert len(cache) == 0


def test_failed_follow_ups_keep_the_answer_out_of_the_cache() -> None:
    from api.llm import begin_usage, was_degraded
    from api.prompting import generate_followups
    from tests.factories import make_test_settings
    from tests.helpers.answers import FailingGenerator, scored_file

    begin_usage()
    settings = make_test_settings(followups_enabled=True)
    sources = [scored_file("a.txt", 0.9)]
    assert generate_followups("q", "An answer.", sources, FailingGenerator(), settings) == []
    assert was_degraded()


class _FollowupsFail(FakeGenerator):
    """Answers; the follow-up call fails."""

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if "follow-up" in messages[0]["content"].lower():
            raise GenerationError("provider down")
        return super().complete(messages, settings)


def test_a_streamed_answer_whose_followups_failed_is_not_kept_like_the_sync_one() -> None:
    streamed = one_document_pipeline(_FollowupsFail("Alpha is documented [1]."))
    assert not done_event(streamed, "alpha").get("cached")
    assert not done_event(streamed, "alpha").get("cached")

    synced = one_document_pipeline(_FollowupsFail("Alpha is documented [1]."))
    assert not synced.answer("alpha").cached
    assert not synced.answer("alpha").cached

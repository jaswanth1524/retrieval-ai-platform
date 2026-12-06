from __future__ import annotations

import math
import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

from api.embeddings import EmbeddedText
from api.generation import (
    CITATION_RETRY_REMINDER,
    INSUFFICIENT_CONTEXT_ANSWER,
    ChatMessage,
    GenerationError,
)
from api.llm import reset_finish_reason
from api.pipeline import (
    AnswerOverrides,
    IngestService,
    RagPipeline,
    _clip_head,
    _clip_tail,
    _strip_overlap,
    expand_with_neighbors,
)
from api.prompting import WEAK_MATCH_INSTRUCTION
from api.repository import VectorRepository
from api.reranking import RerankedChunk, rerank_candidates_detailed
from api.retrieval import RetrievalConfigError, RetrievalError, points_to_chunks
from api.settings import AppSettings
from tests.factories import in_memory_qdrant, make_test_settings


class StaticEmbeddingProvider:
    def __init__(self, embeddings: list[EmbeddedText]) -> None:
        self.embeddings = embeddings
        self.seen_texts: list[str] = []
        # Every text across calls (a follow-up embeds its rewrite and the raw question).
        self.all_texts: list[str] = []

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        self.seen_texts = list(texts)
        self.all_texts.extend(texts)
        return self.embeddings


class FakeReranker:
    def __init__(self) -> None:
        self.seen_documents: list[str] = []
        self.seen_query: str | None = None
        self.seen_queries: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        if self.seen_query is None:
            self.seen_query = query
        self.seen_queries.append(query)
        self.seen_documents = list(documents)
        return [1.0 for _ in documents]


class FakeGenerator:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.messages: list[ChatMessage] = []
        self.seen_provider: str | None = None
        self.seen_temperature: float | None = None

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.messages = list(messages)
        self.seen_provider = settings.llm_provider
        self.seen_temperature = settings.llm_temperature
        return self.answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        self.messages = list(messages)
        self.seen_provider = settings.llm_provider
        self.seen_temperature = settings.llm_temperature
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else word + " "


class RaisingGenerator:
    """Fails ``complete`` outright, and ``stream`` after yielding a partial answer —
    for exercising the pipeline's partial-trace-on-error paths."""

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        raise RuntimeError("generation boom")

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        yield "partial "
        raise RuntimeError("generation boom mid-stream")


class SequencedGenerator:
    """Returns a different ``complete``/``stream`` response on each successive call —
    for asserting on the condense call distinctly from the final-answer call."""

    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.call_count = 0
        self.calls: list[tuple[list[ChatMessage], AppSettings]] = []

    def _next_answer(self) -> str:
        answer = self.answers[min(self.call_count, len(self.answers) - 1)]
        self.call_count += 1
        return answer

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls.append((list(messages), settings))
        return self._next_answer()

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        self.calls.append((list(messages), settings))
        answer = self._next_answer()
        words = answer.split(" ")
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else word + " "


class GenerationErrorOnceGenerator:
    """Raises ``GenerationError`` on the first ``complete`` call (the condense call),
    then answers normally — for exercising the condense-failure fallback path."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.call_count = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.call_count += 1
        if self.call_count == 1:
            raise GenerationError("condense boom")
        return self.answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else word + " "


class EmptyThenAnswerGenerator:
    """Returns an empty/whitespace ``complete`` response the first call (the condense
    call), then answers normally — exercises the empty-condense-result fallback."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.call_count = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.call_count += 1
        if self.call_count == 1:
            return "   "
        return self.answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else word + " "


def _without_stage_events(events: list[Any]) -> list[Any]:
    """Drop `stage` progress frames so positional assertions stay about the payload.

    Stage frames are advisory UI progress and deliberately allowed to grow, so a test
    that pins `events[0]` to a payload event must filter rather than index around them.
    """

    return [event for event in events if event["type"] != "stage"]


class ListTraceStore:
    """Minimal in-memory ``TraceSink`` for asserting on what the pipeline records."""

    def __init__(self) -> None:
        self.traces: list[Any] = []

    def add(self, trace: Any) -> None:
        self.traces.append(trace)


def make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        **in_memory_qdrant("pipeline_documents"),
        "chunk_size_tokens": 20,
        "chunk_overlap_tokens": 0,
        "fused_top_n": 5,
        "rerank_top_k": 3,
        "max_context_chunks": 2,
    }
    defaults.update(overrides)
    return make_test_settings(**defaults)


def make_embedding(value: float) -> EmbeddedText:
    return EmbeddedText(
        dense=[value, 0.0, 0.0],
        sparse=models.SparseVector(indices=[1], values=[1.0]),
    )


def search_and_rerank(
    repository: VectorRepository, settings: AppSettings, query: str
) -> list[RerankedChunk]:
    """Hybrid search, then rerank: the primitives ``RagPipeline.retrieve`` composes."""

    candidates = points_to_chunks(repository.hybrid_search(settings, make_embedding(1.0)))
    return rerank_candidates_detailed(query, candidates, FakeReranker(), settings).kept


class WordTokenCounter:
    """Deterministic 1-token-per-word counter for predictable chunk boundaries."""

    def count(self, text: str) -> int:
        return len(text.split())


def test_ingest_service_parses_chunks_and_indexes_them() -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings)

    outcome = service.ingest("guide.txt", b"Intro\nalpha beta")

    assert outcome.filename == "guide.txt"
    assert outcome.sections_parsed == 1
    assert outcome.chunks_ingested == 1
    assert outcome.collection_name == "pipeline_documents"


def test_ingest_service_stamps_byte_size_and_upload_time_on_every_chunk() -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings)
    content = b"Intro\nalpha beta"

    service.ingest("guide.txt", content)

    metadata = repository.filename_metadata(settings)["guide.txt"]
    assert metadata.byte_size == len(content)
    assert metadata.uploaded_at is not None
    assert metadata.uploaded_at > 0


def test_rag_pipeline_answers_from_ingested_document() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )

    reranker = FakeReranker()
    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=generator,
        settings=settings,
    )

    grounded = pipeline.answer("alpha")

    assert grounded.answer == "Alpha is documented [1]."
    assert [source.filename for source in grounded.sources] == ["guide.txt"]
    assert reranker.seen_documents == ["guide.txt › Intro\nIntro alpha beta"]
    assert "Intro alpha beta" in generator.messages[1]["content"]
    # No override → generation uses the base provider.
    assert generator.seen_provider == "ollama"


def test_rag_pipeline_provider_override_does_not_mutate_base_settings() -> None:
    settings = make_settings()  # llm_provider defaults to "ollama"
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )

    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )

    pipeline.answer("alpha", AnswerOverrides(llm_provider="openai"))

    # The override reached generation, but the shared singleton is untouched.
    assert generator.seen_provider == "openai"
    assert settings.llm_provider == "ollama"


def _ingest_three_matching_docs(repository: VectorRepository, settings: AppSettings) -> None:
    for name, text in [
        ("guide1.txt", "First alpha document."),
        ("guide2.txt", "Second alpha document."),
        ("guide3.txt", "Third alpha document."),
    ]:
        IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
            name, text.encode()
        )


def test_rag_pipeline_max_context_chunks_override_limits_sources() -> None:
    settings = make_settings(fused_top_n=5, rerank_top_k=3, max_context_chunks=2)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    _ingest_three_matching_docs(repository, settings)

    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Documented [1][2][3]."),
        settings=settings,
    )

    default_answer = pipeline.answer("alpha")
    overridden_answer = pipeline.answer("alpha", AnswerOverrides(max_context_chunks=1))

    assert len(default_answer.sources) == 2
    assert len(overridden_answer.sources) == 1
    # The base singleton's own max_context_chunks is untouched by the override.
    assert settings.max_context_chunks == 2


def test_rag_pipeline_rerank_top_k_override_limits_sources() -> None:
    settings = make_settings(fused_top_n=5, rerank_top_k=3, max_context_chunks=5)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    _ingest_three_matching_docs(repository, settings)

    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Documented [1][2][3]."),
        settings=settings,
    )

    overridden_answer = pipeline.answer("alpha", AnswerOverrides(rerank_top_k=1))

    # rerank_top_k=1 truncates before generation's own max_context_chunks=5 slice.
    assert len(overridden_answer.sources) == 1
    assert settings.rerank_top_k == 3


def test_rag_pipeline_llm_temperature_override_reaches_generation() -> None:
    settings = make_settings(llm_temperature=0.0)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro alpha beta"
    )

    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )

    pipeline.answer("alpha", AnswerOverrides(llm_temperature=1.5))

    assert generator.seen_temperature == 1.5
    assert settings.llm_temperature == 0.0


def test_rag_pipeline_rejects_rerank_top_k_above_fused_top_n() -> None:
    settings = make_settings(fused_top_n=5, rerank_top_k=3, max_context_chunks=2)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro alpha beta"
    )

    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Documented [1]."),
        settings=settings,
    )

    with pytest.raises(RetrievalConfigError, match="fused_top_n"):
        pipeline.answer("alpha", AnswerOverrides(rerank_top_k=6))


def test_rag_pipeline_multiple_overrides_isolated_across_concurrent_style_calls() -> None:
    settings = make_settings(fused_top_n=5, rerank_top_k=3, max_context_chunks=2)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    _ingest_three_matching_docs(repository, settings)

    generator_a = FakeGenerator("A [1].")
    generator_b = FakeGenerator("B [1].")
    pipeline_a = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator_a,
        settings=settings,
    )
    pipeline_b = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator_b,
        settings=settings,
    )

    pipeline_a.answer(
        "alpha", AnswerOverrides(llm_provider="openai", max_context_chunks=1, llm_temperature=1.0)
    )
    pipeline_b.answer("alpha", AnswerOverrides(llm_provider="ollama"))

    assert generator_a.seen_provider == "openai"
    assert generator_a.seen_temperature == 1.0
    assert generator_b.seen_provider == "ollama"
    assert generator_b.seen_temperature == settings.llm_temperature
    # Neither call mutated the shared singleton.
    assert settings.llm_provider == "ollama"
    assert settings.max_context_chunks == 2


def test_rag_pipeline_answer_records_stage_timings() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
    )

    grounded = pipeline.answer("alpha")

    assert grounded.timings is not None
    assert grounded.timings.embed_ms >= 0
    assert grounded.timings.search_ms >= 0
    assert grounded.timings.rerank_ms >= 0
    assert grounded.timings.generate_ms >= 0
    assert grounded.timings.total_ms >= 0


def test_rag_pipeline_answer_filters_by_filenames() -> None:
    settings = make_settings(fused_top_n=5, rerank_top_k=5, max_context_chunks=5)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    for name, text in [("a.txt", "alpha in a"), ("b.txt", "alpha in b")]:
        IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
            name, text.encode()
        )

    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Found in b [1]."),
        settings=settings,
    )

    grounded = pipeline.answer("alpha", filenames=["b.txt"])

    assert [source.filename for source in grounded.sources] == ["b.txt"]


def test_rag_pipeline_answer_stream_emits_sources_then_deltas_then_done() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
    )

    events = _without_stage_events(list(pipeline.answer_stream("alpha")))

    assert events[0]["type"] == "sources"
    assert events[0]["sources"][0]["filename"] == "guide.txt"
    delta_events = events[1:-1]
    assert delta_events
    assert all(event["type"] == "delta" for event in delta_events)
    assert "".join(event["text"] for event in delta_events) == "Alpha is documented [1]."
    done = events[-1]
    assert done["type"] == "done"
    assert done["answer"] == "Alpha is documented [1]."
    assert [source["source_number"] for source in done["sources"]] == [1]
    assert done["timings"]["total_ms"] >= 0


def test_rag_pipeline_answer_stream_returns_insufficient_context_for_empty_collection() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("unused"),
        settings=settings,
    )

    events = _without_stage_events(list(pipeline.answer_stream("alpha")))

    assert events[0] == {"type": "sources", "sources": [], "trace_id": None}
    assert events[-1]["type"] == "done"
    assert "not have enough information" in events[-1]["answer"]
    assert events[-1]["sources"] == []


def test_expand_with_neighbors_merges_adjacent_chunk_text() -> None:
    # budget = 8 - 3 (prefix words) = 5, so each sentence becomes its own chunk
    # (ordinals 1, 2, 3) under the injected word counter.
    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=8, chunk_overlap_tokens=0)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    embeddings = [make_embedding(1.0), make_embedding(1.0), make_embedding(1.0)]
    IngestService(
        repository,
        StaticEmbeddingProvider(embeddings),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest("guide.md", b"# Notes\nOne two three. Four five six. Seven eight nine.")

    reranked = search_and_rerank(repository, settings, "one")
    middle = next(chunk for chunk in reranked if chunk.chunk_ordinal == 2)

    [expanded_middle] = expand_with_neighbors([middle], repository, settings)

    assert middle.expanded_text is None
    assert expanded_middle.expanded_text is not None
    assert "One two three" in expanded_middle.expanded_text
    assert "Seven eight nine" in expanded_middle.expanded_text


def test_expand_with_neighbors_fetches_once_per_filename_not_once_per_chunk() -> None:
    """Neighbour lookup is batched per document.

    A per-chunk round trip meant up to rerank_top_k sequential Qdrant scrolls on every
    question, for data one query per file returns. This pins the call count so the N+1
    cannot come back, and re-asserts the merged text so batching didn't change output.
    """

    settings = make_settings(
        context_neighbor_radius=1, chunk_size_tokens=8, chunk_overlap_tokens=0, rerank_top_k=5
    )
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    embeddings = [make_embedding(1.0) for _ in range(5)]
    IngestService(
        repository,
        StaticEmbeddingProvider(embeddings),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest(
        "guide.md",
        b"# Notes\nOne two three. Four five six. Seven eight nine. Ten eleven twelve. "
        b"Thirteen fourteen fifteen.",
    )

    reranked = search_and_rerank(repository, settings, "one")
    by_ordinal = {chunk.chunk_ordinal: chunk for chunk in reranked}
    selected = [by_ordinal[2], by_ordinal[4]]

    calls: list[tuple[str, list[int]]] = []
    real_fetch = repository.fetch_neighbors

    def counting_fetch(settings_arg: AppSettings, filename: str, ordinals: Sequence[int]) -> Any:
        calls.append((filename, list(ordinals)))
        return real_fetch(settings_arg, filename, ordinals)

    repository.fetch_neighbors = counting_fetch  # type: ignore[method-assign]
    second, fourth = expand_with_neighbors(selected, repository, settings)

    # One call, because both chunks came from the same document, asking for the union
    # of their neighbours, deduplicated and sorted.
    assert calls == [("guide.md", [1, 3, 5])]

    text = {ordinal: chunk.text for ordinal, chunk in by_ordinal.items()}
    assert second.expanded_text == "\n\n".join([text[1], text[2], text[3]])
    # Ordinal 3 already went out in the higher-ranked block, so it is not sent twice.
    assert fourth.expanded_text == "\n\n".join([text[4], text[5]])


def test_expand_with_neighbors_never_pulls_in_a_chunk_that_has_its_own_block() -> None:
    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=8, chunk_overlap_tokens=0)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(
        repository,
        StaticEmbeddingProvider([make_embedding(1.0) for _ in range(3)]),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest("guide.md", b"# Notes\nOne two three. Four five six. Seven eight nine.")
    reranked = search_and_rerank(repository, settings, "one")
    by_ordinal = {chunk.chunk_ordinal: chunk for chunk in reranked}

    first, second = expand_with_neighbors([by_ordinal[1], by_ordinal[2]], repository, settings)

    assert first.expanded_text is None
    assert second.expanded_text == f"{by_ordinal[2].text}\n\n{by_ordinal[3].text}"


def test_strip_overlap_removes_only_the_repeated_sentence_prefix() -> None:
    previous = "Alpha sentence one here. Shared overlap sentence goes here."
    following = "Shared overlap sentence goes here. Fresh content follows it."

    assert _strip_overlap(previous, following, 20) == "Fresh content follows it."
    # No overlap: unchanged.
    assert _strip_overlap("Totally different text.", following, 20) == following
    # A coincidental short shared word is not treated as overlap.
    assert _strip_overlap("ends with the", "the start of something", 20) == (
        "the start of something"
    )
    # Fully contained in the previous tail: nothing new to send.
    assert _strip_overlap(previous, "Shared overlap sentence goes here.", 20) == ""
    # Must match at a word boundary in previous too.
    assert _strip_overlap("xShared overlap sentence goes here.", following, 20) == following


def test_strip_overlap_never_drops_a_genuinely_repeated_line() -> None:
    """Units [A, X, X, X, C] windowed 3-wide with 1-unit overlap give "A X X" and
    "X X C": only one X is shared. Taking the longest match used to trim "X X" and
    lose a real row (duplicate CSV rows, repeated log lines)."""

    row = "status=ok latency=5ms region=eu."
    previous = f"Header row here. {row} {row}"
    following = f"{row} {row} Closing row here."

    assert _strip_overlap(previous, following, 12) == f"{row} Closing row here."


def test_strip_overlap_is_a_no_op_without_chunk_overlap() -> None:
    """With CHUNK_OVERLAP_TOKENS=0 nothing is written twice, so any match is a
    coincidence (a repeated heading) and must be kept."""

    previous = "Intro text. Shared overlap sentence goes here."
    following = "Shared overlap sentence goes here. More."

    assert _strip_overlap(previous, following, 0) == following


def test_strip_overlap_caps_the_match_near_the_configured_overlap() -> None:
    previous = "Start. " + "word " * 40 + "end of a long shared passage."
    following = "word " * 40 + "end of a long shared passage. New text."

    # 2 overlap tokens can't span ~230 characters: that match is a coincidence.
    assert _strip_overlap(previous, following, 2) == following


def test_expand_with_neighbors_disabled_by_zero_radius() -> None:
    settings = make_settings(context_neighbor_radius=0)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro alpha beta"
    )
    reranked = search_and_rerank(repository, settings, "alpha")

    expanded = expand_with_neighbors(reranked, repository, settings)

    assert expanded == reranked


def test_rag_pipeline_answer_records_a_trace_when_a_store_is_configured() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
    )

    grounded = pipeline.answer("alpha")

    assert grounded.trace_id is not None
    assert len(trace_store.traces) == 1
    trace = trace_store.traces[0]
    assert trace.trace_id == grounded.trace_id
    assert trace.mode == "sync"
    assert trace.status == "ok"
    assert trace.question == "alpha"
    assert trace.answer == "Alpha is documented [1]."
    assert trace.cited_source_numbers == [1]
    assert trace.error is None
    assert trace.timings is not None and trace.timings["total_ms"] >= 0
    assert trace.config is not None
    assert trace.config.llm_provider == "ollama"
    assert len(trace.candidates) == 1
    assert trace.candidates[0].filename == "guide.txt"
    assert trace.candidates[0].kept is True
    assert trace.candidates[0].selected_for_context is True
    assert trace.prompt_messages is not None
    assert "Intro alpha beta" in trace.prompt_messages[1]["content"]


def test_rag_pipeline_answer_without_trace_store_leaves_trace_id_none() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
    )

    grounded = pipeline.answer("alpha")

    assert grounded.trace_id is None


def test_a_provider_config_error_reaches_the_pipeline_not_the_cache_key() -> None:
    """Building the answer-cache key resolves the provider; an OpenAI provider with no
    key raised there, before the pipeline's own handling and its error trace."""

    from api.answer_cache import AnswerCache

    settings = make_settings(llm_provider="openai", openai_api_key=None)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
        answer_cache=AnswerCache(max_entries=8, ttl_seconds=60),
    )

    grounded = pipeline.answer("alpha")

    assert grounded.answer == "Alpha is documented [1]."
    assert len(trace_store.traces) == 1


def test_rag_pipeline_answer_records_partial_trace_on_generation_error() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=RaisingGenerator(),
        settings=settings,
        trace_store=trace_store,
    )

    with pytest.raises(RuntimeError, match="generation boom"):
        pipeline.answer("alpha")

    assert len(trace_store.traces) == 1
    trace = trace_store.traces[0]
    assert trace.status == "error"
    # Not the exception text: traces are readable with the read-only key.
    assert trace.error == "The question could not be answered due to an unexpected server error."
    assert trace.answer is None
    # The retrieval phase completed before generation failed, so the effective
    # config is still captured even though the trace as a whole is an error.
    assert trace.config is not None
    # ...and what retrieval found: the passage that would have been sent.
    assert [c.filename for c in trace.candidates if c.selected_for_context] == ["guide.txt"]


def test_rag_pipeline_answer_stream_carries_matching_trace_id_in_sources_and_done() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
    )

    events = _without_stage_events(list(pipeline.answer_stream("alpha")))

    sources_event = events[0]
    done_event = events[-1]
    assert sources_event["trace_id"] is not None
    assert sources_event["trace_id"] == done_event["trace_id"]
    assert len(trace_store.traces) == 1
    trace = trace_store.traces[0]
    assert trace.trace_id == done_event["trace_id"]
    assert trace.mode == "stream"
    assert trace.status == "ok"
    assert trace.prompt_messages is not None


def test_rag_pipeline_answer_stream_records_partial_trace_on_mid_stream_error() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=RaisingGenerator(),
        settings=settings,
        trace_store=trace_store,
    )

    with pytest.raises(RuntimeError, match="generation boom mid-stream"):
        list(pipeline.answer_stream("alpha"))

    assert len(trace_store.traces) == 1
    trace = trace_store.traces[0]
    assert trace.mode == "stream"
    assert trace.status == "error"
    assert trace.error == "The question could not be answered due to an unexpected server error."
    assert trace.answer == "partial"


def test_rag_pipeline_answer_stream_records_closed_trace_on_early_generator_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client disconnecting mid-stream closes the generator (GeneratorExit) before
    any `except Exception`/success path runs — the `finally` clause must still record
    a trace rather than silently dropping it.

    The inner (uncached) stream is kept referenced here, as a tracer or a traceback can:
    closing must reach it directly, not when garbage collection frees it (CI under
    coverage lost the trace that way)."""

    held: list[Any] = []
    uncached = RagPipeline._answer_stream_uncached

    def still_referenced(self: RagPipeline, *args: Any, **kwargs: Any) -> Any:
        events = uncached(self, *args, **kwargs)
        held.append(events)
        return events

    monkeypatch.setattr(RagPipeline, "_answer_stream_uncached", still_referenced)
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
    )

    generator = pipeline.answer_stream("alpha")
    next(generator)  # advance to the first yield (the sources event), then abandon it
    generator.close()

    assert len(trace_store.traces) == 1
    trace = trace_store.traces[0]
    assert trace.status == "error"
    assert trace.error == "Stream closed before completion."


@pytest.mark.parametrize("stop_after", ["searching", "sources"])
def test_answer_stream_stops_before_the_next_costly_stage_once_the_client_is_gone(
    stop_after: str,
) -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    reranker = FakeReranker()
    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )
    gone = threading.Event()

    events = []
    for event in pipeline.answer_stream("alpha", use_cache=False, should_stop=gone.is_set):
        events.append(event)
        if event["type"] == "stage" and event.get("stage") == stop_after:
            gone.set()
        if event["type"] == "sources" and stop_after == "sources":
            gone.set()

    if stop_after == "searching":
        assert reranker.seen_documents == []  # stopped before the rerank
        assert [event["type"] for event in events] == ["stage"]
    else:
        assert reranker.seen_documents != []
        assert [event["type"] for event in events] == ["stage", "sources"]
    assert generator.messages == []  # never called the LLM
    assert [trace.error for trace in trace_store.traces] == ["Stream closed before completion."]


_HISTORY: list[ChatMessage] = [
    {"role": "user", "content": "Tell me about doc A and doc B."},
    {"role": "assistant", "content": "Doc A covers setup [1]. Doc B covers billing [2]."},
]


def test_rag_pipeline_answer_with_history_condenses_before_retrieval() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    reranker = FakeReranker()
    generator = SequencedGenerator(["What is the second document about?", "Doc B is billing [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=reranker,
        generator=generator,
        settings=settings,
    )

    grounded = pipeline.answer("What about the second one?", history=_HISTORY)

    assert generator.call_count == 2
    # The rewrite and the raw follow-up are both searched; the rerank uses the rewrite.
    assert sorted(embeddings.all_texts) == [
        "What about the second one?",
        "What is the second document about?",
    ]
    assert reranker.seen_query == "What is the second document about?"
    assert grounded.answer == "Doc B is billing [1]."
    # Generation still sees the raw question plus the history, not the condensed one.
    final_call_messages = generator.calls[-1][0]
    assert any("What about the second one?" in m["content"] for m in final_call_messages)
    assert _HISTORY[0] in final_call_messages
    # The earlier answer goes back without its [n] markers: they numbered that turn's
    # sources, and this prompt numbers its own from 1 again.
    assert {
        "role": "assistant",
        "content": "Doc A covers setup. Doc B covers billing.",
    } in final_call_messages
    condense_messages = generator.calls[0][0]
    assert not any("[1]" in m["content"] or "[2]" in m["content"] for m in condense_messages)


def test_history_answers_lose_their_citation_markers_in_both_answer_modes() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    history: list[ChatMessage] = [
        {"role": "user", "content": "Tell me about alpha."},
        {"role": "assistant", "content": "Alpha is first [1, 2] and also [1-3][4]."},
        {"role": "user", "content": "And beta?"},
        {"role": "assistant", "content": "[2]"},
    ]

    for mode in ("sync", "stream"):
        generator = SequencedGenerator(["alpha beta standalone question", "Alpha beta [1]."])
        pipeline = RagPipeline(
            repository=repository,
            embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
            reranker=FakeReranker(),
            generator=generator,
            settings=settings,
        )
        if mode == "sync":
            pipeline.answer("And what about it?", history=history)
        else:
            list(pipeline.answer_stream("And what about it?", history=history))
        sent = [m for call in generator.calls for m in call[0] if m["role"] == "assistant"]
        assert {"role": "assistant", "content": "Alpha is first and also."} in sent, mode
        # A bare marker keeps its turn, so user and assistant still alternate.
        assert {"role": "assistant", "content": "(answer omitted)"} in sent, mode
        assert history[1]["content"] == "Alpha is first [1, 2] and also [1-3][4]."


def test_rag_pipeline_answer_without_history_makes_a_single_generation_call() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    generator = SequencedGenerator(["Alpha is documented [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )

    grounded = pipeline.answer("alpha")

    assert generator.call_count == 1
    assert grounded.answer == "Alpha is documented [1]."
    assert grounded.timings is not None
    assert grounded.timings.condense_ms == 0.0


def test_rag_pipeline_answer_condense_disabled_skips_condense_but_keeps_history() -> None:
    settings = make_settings(conversation_condense_enabled=False)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    generator = SequencedGenerator(["Alpha is documented [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )

    grounded = pipeline.answer("alpha", history=_HISTORY)

    assert generator.call_count == 1
    assert embeddings.seen_texts == ["alpha"]
    final_call_messages = generator.calls[-1][0]
    assert _HISTORY[0] in final_call_messages
    assert grounded.answer == "Alpha is documented [1]."


def test_rag_pipeline_answer_condense_generation_error_falls_back_to_raw_question() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=FakeReranker(),
        generator=GenerationErrorOnceGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
    )

    grounded = pipeline.answer("alpha", history=_HISTORY)

    assert grounded.answer == "Alpha is documented [1]."
    assert embeddings.seen_texts == ["alpha"]
    trace = trace_store.traces[0]
    assert trace.condensed_question is None
    assert trace.history_message_count == len(_HISTORY)


def test_rag_pipeline_answer_condense_empty_result_falls_back_to_raw_question() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=FakeReranker(),
        generator=EmptyThenAnswerGenerator("Alpha is documented [1]."),
        settings=settings,
    )

    grounded = pipeline.answer("alpha", history=_HISTORY)

    assert grounded.answer == "Alpha is documented [1]."
    assert embeddings.seen_texts == ["alpha"]


def test_rag_pipeline_answer_history_truncated_to_max_history_messages() -> None:
    settings = make_settings(conversation_max_history_messages=2)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    long_history: list[ChatMessage] = [
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "reply 1"},
        {"role": "user", "content": "turn 2"},
        {"role": "assistant", "content": "reply 2"},
    ]
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=SequencedGenerator(["condensed query", "Alpha is documented [1]."]),
        settings=settings,
        trace_store=trace_store,
    )

    pipeline.answer("alpha", history=long_history)

    trace = trace_store.traces[0]
    assert trace.history_message_count == 2
    final_call_messages = trace_store.traces[0].prompt_messages
    assert final_call_messages is not None
    assert {"role": "user", "content": "turn 1"} not in final_call_messages
    assert {"role": "user", "content": "turn 2"} in final_call_messages
    assert {"role": "assistant", "content": "reply 2"} in final_call_messages


def test_rag_pipeline_answer_records_condensed_question_in_trace() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=SequencedGenerator(
            ["What is the second document about?", "Doc B is billing [1]."]
        ),
        settings=settings,
        trace_store=trace_store,
    )

    grounded = pipeline.answer("What about the second one?", history=_HISTORY)

    trace = trace_store.traces[0]
    assert trace.condensed_question == "What is the second document about?"
    assert trace.history_message_count == len(_HISTORY)
    assert grounded.timings is not None
    assert grounded.timings.condense_ms > 0.0


def test_rag_pipeline_answer_stream_condense_parity_with_sync() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    embeddings = StaticEmbeddingProvider([make_embedding(1.0)])
    generator = SequencedGenerator(["What is the second document about?", "Doc B is billing [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=embeddings,
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )

    events = list(pipeline.answer_stream("What about the second one?", history=_HISTORY))

    # The condense call (via `complete`) happens before the sources event, which
    # itself happens before any `stream` delta call.
    assert generator.call_count == 2
    # The rewrite and the raw follow-up are both searched; the rerank uses the rewrite.
    assert sorted(embeddings.all_texts) == [
        "What about the second one?",
        "What is the second document about?",
    ]
    done = events[-1]
    assert done["type"] == "done"
    assert done["timings"]["condense_ms"] > 0.0


class CountingRepository:
    """Wraps a real repository to count hybrid_search calls (multi-query assertions)."""

    def __init__(self, inner: VectorRepository) -> None:
        self.inner = inner
        self.search_calls = 0

    def ensure_ready(self, settings: AppSettings) -> None:
        self.inner.ensure_ready(settings)

    def hybrid_search(
        self,
        settings: AppSettings,
        query_embedding: Any,
        filenames: Any = None,
        tags: Any = None,
        **kwargs: Any,
    ) -> Any:
        self.search_calls += 1
        return self.inner.hybrid_search(settings, query_embedding, filenames, tags, **kwargs)

    def fetch_neighbors(self, settings: AppSettings, filename: str, ordinals: Any) -> Any:
        return self.inner.fetch_neighbors(settings, filename, ordinals)


def test_multi_query_expansion_runs_extra_searches_and_records_variants() -> None:
    settings = make_settings(query_expansion_enabled=True, query_expansion_count=2)
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    counting = CountingRepository(inner)
    trace_store = ListTraceStore()
    generator = SequencedGenerator(["rewrite one\nrewrite two", "Alpha is documented [1]."])
    pipeline = RagPipeline(
        repository=counting,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )

    result = pipeline.answer("alpha")

    assert result.answer == "Alpha is documented [1]."
    # Original query + 2 variants => 3 hybrid searches.
    assert counting.search_calls == 3
    assert trace_store.traces[0].query_variants == ["rewrite one", "rewrite two"]


def test_no_expansion_runs_single_search_and_no_variants() -> None:
    settings = make_settings(query_expansion_enabled=False)
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    counting = CountingRepository(inner)
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=counting,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
        trace_store=trace_store,
    )

    pipeline.answer("alpha")

    assert counting.search_calls == 1
    assert trace_store.traces[0].query_variants == []


def test_streaming_citation_retry_swaps_corrected_answer_into_done() -> None:
    settings = make_settings(citation_retry_enabled=True)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    trace_store = ListTraceStore()
    # Streamed answer has no citation; the retry supplies one.
    generator = SequencedGenerator(["alpha is documented plainly", "Alpha is documented [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )

    events = list(pipeline.answer_stream("alpha"))
    done = next(event for event in events if event["type"] == "done")

    assert done["answer"] == "Alpha is documented [1]."
    assert [source["source_number"] for source in done["sources"]] == [1]
    assert trace_store.traces[0].citation_retry_used is True


def test_stream_announces_searching_before_retrieval_starts() -> None:
    """The `searching` frame must precede `sources`, not accompany it.

    Retrieval measured 25-80s against a real corpus, and the UI previously showed one
    static label for all of it — a frame that only arrived alongside `sources` would be
    announcing a stage that had already finished.
    """

    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
    )

    types = [event["type"] for event in pipeline.answer_stream("alpha")]

    assert types[0] == "stage"
    assert types.index("stage") < types.index("sources")
    stages = [
        event["stage"] for event in pipeline.answer_stream("alpha") if event["type"] == "stage"
    ]
    # No history, so condense never runs and must not be announced. "reading" comes
    # after the sources, right before the model is called.
    assert stages == ["searching", "reading"]


def test_stream_announces_condensing_only_when_the_condense_call_will_run() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )

    def stages_for(question: str) -> list[str]:
        pipeline = RagPipeline(
            repository=repository,
            embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
            reranker=FakeReranker(),
            generator=SequencedGenerator(["alpha", "Alpha is documented [1]."]),
            settings=settings,
        )
        return [
            event["stage"]
            for event in pipeline.answer_stream(question, history=_HISTORY)
            if event["type"] == "stage"
        ]

    assert stages_for("What about the second one?") == ["condensing", "searching", "reading"]
    # Standalone despite the history, so the condense call is skipped — and announcing
    # a stage that never runs is worse than announcing nothing.
    standalone = stages_for("What is the referral bonus amount?")
    assert "condensing" not in standalone
    assert standalone[0] == "searching"


def test_stream_announces_verifying_citations_only_when_the_retry_will_run() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )

    def events_for(answers: list[str]) -> list[Any]:
        pipeline = RagPipeline(
            repository=repository,
            embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
            reranker=FakeReranker(),
            generator=SequencedGenerator(answers),
            settings=settings,
        )
        return list(pipeline.answer_stream("alpha"))

    retried = events_for(["Alpha is documented.", "Alpha is documented [1]."])
    stages = [event["stage"] for event in retried if event["type"] == "stage"]
    assert stages == ["searching", "reading", "verifying_citations"]
    types = [event["type"] for event in retried]
    last_delta = len(types) - 1 - types[::-1].index("delta")
    assert types.index("stage", last_delta) < types.index("done")
    assert retried[-1]["answer"] == "Alpha is documented [1]."

    cited = events_for(["Alpha is documented [1]."])
    assert [event["stage"] for event in cited if event["type"] == "stage"] == [
        "searching",
        "reading",
    ]


def test_condense_is_skipped_for_a_standalone_follow_up() -> None:
    """A self-contained follow-up must not pay the condense LLM round trip.

    Measured at 2.5-7.3s against a local model, fully serial ahead of embed/search/
    rerank, and for a question like this the rewrite returns approximately the input.
    """

    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    # A single already-cited answer: if condense ran it would consume this call and
    # generation would take the second, so call_count alone detects the skip.
    generator = SequencedGenerator(["Alpha is documented [1]."])
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )

    grounded = pipeline.answer(
        "What is the annual training budget for engineers?", history=_HISTORY
    )

    assert grounded.timings is not None
    assert grounded.timings.condense_ms == 0.0
    # One call — generation. A condense call would have made it two and, worse, would
    # have consumed "condensed rewrite" as the answer.
    assert generator.call_count == 1
    assert trace_store.traces[0].condensed_question is None
    # The raw question, not a rewrite, is what retrieval actually embedded.
    assert grounded.answer == "Alpha is documented [1]."


def test_condense_still_runs_for_an_anaphoric_follow_up() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    generator = SequencedGenerator(["alpha coverage details", "Alpha is documented [1]."])
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )

    grounded = pipeline.answer("How much does it cover?", history=_HISTORY)

    assert grounded.timings is not None
    assert grounded.timings.condense_ms > 0.0
    assert trace_store.traces[0].condensed_question == "alpha coverage details"


class SlowRetryGenerator(SequencedGenerator):
    """Like ``SequencedGenerator``, but every ``complete`` call after the first sleeps.

    The first call is the streamed/initial answer; the second is the citation retry. The
    sleep makes the retry's cost large enough to assert on without timing noise.
    """

    # Large enough that a loaded CI runner's scheduling jitter on the un-slept call
    # (asserted to stay below it) cannot reach it.
    RETRY_DELAY_SECONDS = 0.5

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if self.call_count > 0:
            time.sleep(self.RETRY_DELAY_SECONDS)
        return super().complete(messages, settings)


_RETRY_DELAY_MS = SlowRetryGenerator.RETRY_DELAY_SECONDS * 1000


def test_streaming_reports_the_citation_retry_as_its_own_stage() -> None:
    """The retry's LLM round trip must land in citation_retry_ms, not vanish.

    generate_ms is stamped when the delta loop exits and total_ms only after
    finalize_citations, so before this the retry fell entirely into the unaccounted
    total_ms remainder — invisible in the response, the trace, and every metric series.
    """

    generator = SlowRetryGenerator(["alpha is documented plainly", "Alpha is documented [1]."])
    pipeline = _retrying_pipeline(ListTraceStore(), generator)

    events = list(pipeline.answer_stream("alpha"))
    timings = next(event for event in events if event["type"] == "done")["timings"]

    assert timings["citation_retry_ms"] >= _RETRY_DELAY_MS
    # The retry is not generation: the streamed call didn't sleep, so generate_ms must
    # stay well clear of the retry's cost.
    assert timings["generate_ms"] < _RETRY_DELAY_MS
    assert timings["total_ms"] >= timings["generate_ms"] + timings["citation_retry_ms"]


def test_sync_reports_the_citation_retry_as_its_own_stage() -> None:
    """Same split on the sync path, which had the opposite bug.

    finalize_citations runs inside generate_grounded_answer there, so the retry used to
    be silently folded into generate_ms — the two response modes disagreed about what
    generate_ms even meant.
    """

    generator = SlowRetryGenerator(["alpha is documented plainly", "Alpha is documented [1]."])
    pipeline = _retrying_pipeline(ListTraceStore(), generator)

    grounded = pipeline.answer("alpha")

    assert grounded.timings is not None
    assert grounded.timings.citation_retry_ms >= _RETRY_DELAY_MS
    assert grounded.timings.generate_ms < _RETRY_DELAY_MS


def test_citation_retry_stage_is_zero_when_the_retry_does_not_fire() -> None:
    generator = SequencedGenerator(["Alpha is documented [1]."])
    pipeline = _retrying_pipeline(ListTraceStore(), generator)

    grounded = pipeline.answer("alpha")

    assert grounded.timings is not None
    assert grounded.timings.citation_retry_ms == 0.0


def _retrying_pipeline(trace_store: ListTraceStore, generator: SequencedGenerator) -> RagPipeline:
    settings = make_settings(citation_retry_enabled=True)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    return RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )


def test_streaming_trace_records_the_retry_prompt_not_the_first_one() -> None:
    """When the citation retry fires, the trace must show the prompt that produced the
    stored answer — the retry's continuation, not the prompt that was streamed.

    A debug trace showing a prompt the model was never asked is worse than no trace at
    all in a product whose purpose includes debugging retrieval.
    """

    trace_store = ListTraceStore()
    generator = SequencedGenerator(["alpha is documented plainly", "Alpha is documented [1]."])
    pipeline = _retrying_pipeline(trace_store, generator)

    list(pipeline.answer_stream("alpha"))

    trace = trace_store.traces[0]
    assert trace.citation_retry_used is True
    assert trace.answer == "Alpha is documented [1]."
    assert trace.prompt_messages[-1] == {"role": "user", "content": CITATION_RETRY_REMINDER}
    assert trace.prompt_messages[-2] == {
        "role": "assistant",
        "content": "alpha is documented plainly",
    }
    # It is the message list the generator was really called with for that answer.
    assert trace.prompt_messages == generator.calls[-1][0]


def test_sync_trace_records_the_retry_prompt_not_a_rebuild() -> None:
    trace_store = ListTraceStore()
    generator = SequencedGenerator(["alpha is documented plainly", "Alpha is documented [1]."])
    pipeline = _retrying_pipeline(trace_store, generator)

    grounded = pipeline.answer("alpha")

    trace = trace_store.traces[0]
    assert grounded.citation_retry_used is True
    assert trace.prompt_messages[-1] == {"role": "user", "content": CITATION_RETRY_REMINDER}
    assert trace.prompt_messages == generator.calls[-1][0]


def test_sync_trace_records_the_plain_prompt_when_no_retry_happens() -> None:
    """The no-retry path still records the exact messages generation used."""

    trace_store = ListTraceStore()
    generator = SequencedGenerator(["Alpha is documented [1]."])
    pipeline = _retrying_pipeline(trace_store, generator)

    pipeline.answer("alpha")

    trace = trace_store.traces[0]
    assert trace.citation_retry_used is False
    assert trace.prompt_messages == generator.calls[-1][0]
    assert trace.prompt_messages[-1]["role"] == "user"
    assert CITATION_RETRY_REMINDER not in trace.prompt_messages[-1]["content"]


def test_a_prompt_too_big_for_the_context_window_drops_sources_and_says_so_in_the_trace() -> None:
    from api.documents import DocumentChunk
    from api.ingestion import ingest_chunks

    settings = make_settings(
        llm_context_window=1000, llm_max_tokens=256, max_context_chunks=2, context_neighbor_radius=0
    )
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    # ~500 estimated tokens each, so two don't fit; distinct so neither is a duplicate.
    texts = ["alpha " * 250, "omega " * 250]
    ingest_chunks(
        repository,
        settings,
        [
            DocumentChunk(filename="guide.txt", page=1, section="S", chunk_id=f"c{i}", text=text)
            for i, text in enumerate(texts)
        ],
        StaticEmbeddingProvider([make_embedding(1.0), make_embedding(1.0)]),
    )
    traces = ListTraceStore()
    generator = SequencedGenerator(["Alpha [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        trace_store=traces,
    )

    events = list(pipeline.answer_stream("alpha"))

    sources = next(event for event in events if event["type"] == "sources")["sources"]
    assert len(sources) == 1
    prompt = generator.calls[0][0][-1]["content"]
    assert "[1] filename=guide.txt" in prompt
    assert "[2] filename=" not in prompt
    reasons = [candidate.drop_reason for candidate in traces.traces[0].candidates]
    assert reasons.count("context_budget") == 1


def test_expansion_variants_are_searched_side_by_side() -> None:
    settings = make_settings(query_expansion_enabled=True, query_expansion_count=3)
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )

    # All four searches (the question plus three variants) must be in flight at once:
    # run one after another, the first would wait at the barrier alone and break it.
    # Deterministic, unlike the wall-clock bound this replaced.
    all_in_flight = threading.Barrier(4, timeout=5)

    class BarrierRepository(CountingRepository):
        def hybrid_search(self, *args: Any, **kwargs: Any) -> Any:
            all_in_flight.wait()
            return super().hybrid_search(*args, **kwargs)

    repository = BarrierRepository(inner)
    pipeline = RagPipeline(
        repository=repository,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=SequencedGenerator(["one\ntwo\nthree", "Alpha is documented [1]."]),
        settings=settings,
    )

    pipeline.answer("alpha", use_cache=False)

    assert repository.search_calls == 4
    assert not all_in_flight.broken


def test_rag_pipeline_retrieve_rejects_an_empty_query() -> None:
    settings = make_settings()
    pipeline = RagPipeline(
        repository=VectorRepository(QdrantClient(":memory:")),
        embedding_provider=StaticEmbeddingProvider([]),
        reranker=FakeReranker(),
        generator=FakeGenerator("unused"),
        settings=settings,
    )

    with pytest.raises(RetrievalError, match="Query text"):
        pipeline.retrieve("   ")


def test_rag_pipeline_retrieve_checks_the_collection_before_embedding() -> None:
    """An embedding-tag mismatch refuses the query without paying for embedding."""

    class RefusingRepository(VectorRepository):
        def ensure_ready(self, settings: AppSettings) -> None:
            raise RetrievalError("refused")

        def hybrid_search(self, *args: Any, **kwargs: Any) -> list[models.ScoredPoint]:
            raise AssertionError("hybrid_search must not run when ensure_ready refuses")

    class FailingEmbeddingProvider:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            raise AssertionError("embedding must not run when ensure_ready refuses")

    settings = make_settings()
    pipeline = RagPipeline(
        repository=RefusingRepository(QdrantClient(":memory:")),
        embedding_provider=FailingEmbeddingProvider(),
        reranker=FakeReranker(),
        generator=FakeGenerator("unused"),
        settings=settings,
    )

    with pytest.raises(RetrievalError, match="refused"):
        pipeline.retrieve("alpha")


def test_streaming_reports_time_to_first_token() -> None:
    """first_token_ms is what a user waits for before anything appears; /questions has
    no first token and reports 0.0."""

    generator = SequencedGenerator(["Alpha is documented [1]."])
    pipeline = _retrying_pipeline(ListTraceStore(), generator)

    events = list(pipeline.answer_stream("alpha"))
    timings = next(event for event in events if event["type"] == "done")["timings"]

    assert 0 < timings["first_token_ms"] <= timings["total_ms"]
    assert timings["first_token_ms"] >= timings["rerank_ms"]
    assert timings["rerank_wait_ms"] == 0.0  # the fake reranker never queues

    grounded = _retrying_pipeline(
        ListTraceStore(), SequencedGenerator(["Alpha is documented [1]."])
    ).answer("alpha")
    assert grounded.timings is not None and grounded.timings.first_token_ms == 0.0


def test_rerank_wait_is_read_from_the_reranker_into_the_timings() -> None:
    class QueuedReranker(FakeReranker):
        last_wait_ms = 125.0

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=QueuedReranker(),
        generator=SequencedGenerator(["Alpha [1]."]),
        settings=settings,
        trace_store=ListTraceStore(),
    )

    grounded = pipeline.answer("alpha")

    assert grounded.timings is not None and grounded.timings.rerank_wait_ms == 125.0


def test_clip_head_and_tail_keep_the_text_nearest_the_chunk_at_word_boundaries() -> None:
    text = "alpha beta gamma delta"
    assert _clip_head(text, 0) == text
    assert _clip_head(text, 100) == text
    assert _clip_head(text, 13) == "alpha beta"  # "gamma" would be cut mid-word
    assert _clip_head(text, 11) == "alpha beta"
    assert _clip_tail(text, 10) == "delta"  # "gamma" would be cut mid-word
    assert _clip_tail(text, 13) == "gamma delta"
    assert _clip_tail(text, 0) == text


def test_expand_with_neighbors_caps_neighbour_text_on_each_side() -> None:
    """Only the neighbour text next to the chunk is kept; the chunk itself and its
    citation are untouched."""

    settings = make_settings(
        context_neighbor_radius=1,
        chunk_size_tokens=8,
        chunk_overlap_tokens=0,
        context_neighbor_max_chars=12,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(
        repository,
        StaticEmbeddingProvider([make_embedding(1.0) for _ in range(3)]),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest("guide.md", b"# Notes\nOne two three. Four five six. Seven eight nine.")
    by_ordinal = {
        chunk.chunk_ordinal: chunk for chunk in search_and_rerank(repository, settings, "one")
    }

    (middle,) = expand_with_neighbors([by_ordinal[2]], repository, settings)

    assert middle.text == by_ordinal[2].text
    assert middle.expanded_text == "\n\n".join(
        [_clip_tail(by_ordinal[1].text, 12), by_ordinal[2].text, _clip_head(by_ordinal[3].text, 12)]
    )
    assert middle.expanded_text is not None
    assert len(middle.expanded_text) < len(
        "\n\n".join(by_ordinal[ordinal].text for ordinal in (1, 2, 3))
    )


def _status_pipeline(generator: FakeGenerator, *, ingest: bool = True) -> RagPipeline:
    from api.answer_cache import AnswerCache

    settings = make_settings(citation_retry_enabled=False)
    repository = VectorRepository(QdrantClient(":memory:"))
    if ingest:
        IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
            "guide.txt", b"Intro\nalpha beta"
        )
    return RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        answer_cache=AnswerCache(max_entries=8, ttl_seconds=60),
    )


def _stream_done(pipeline: RagPipeline, question: str) -> dict[str, Any]:
    events = list(pipeline.answer_stream(question))
    return dict(next(event for event in events if event["type"] == "done"))


def test_answers_report_their_grounding_status_in_both_modes_and_from_the_cache() -> None:
    cited = _status_pipeline(FakeGenerator("Alpha is documented [1]."))
    grounded = cited.answer("alpha")
    assert grounded.answer_status == "answered"
    assert grounded.top_rerank_score == pytest.approx(1 / (1 + math.exp(-1.0)))
    replay = cited.answer("alpha")
    assert replay.cached and replay.answer_status == "answered"
    assert replay.top_rerank_score == grounded.top_rerank_score

    refused = _status_pipeline(
        FakeGenerator("The provided documents do not contain enough information.")
    )
    done = _stream_done(refused, "beta")
    assert done["answer_status"] == "insufficient_context"
    replayed = _stream_done(refused, "beta")
    assert replayed["cached"] and replayed["answer_status"] == "insufficient_context"

    empty = _status_pipeline(FakeGenerator("unused"), ingest=False)
    assert _stream_done(empty, "alpha")["answer_status"] == "no_context"
    assert _stream_done(empty, "alpha")["top_rerank_score"] is None
    assert empty.answer("gamma").answer_status == "no_context"


def test_a_partial_answer_that_cites_a_source_is_still_answered() -> None:
    """ "The documents don't cover X, but Y [1]" answers part of the question; the hint
    words alone must not label it as not found."""

    pipeline = _status_pipeline(
        FakeGenerator("The documents do not contain the date, but alpha is beta [1].")
    )
    assert pipeline.answer("alpha").answer_status == "answered"
    assert _stream_done(pipeline, "alpha beta")["answer_status"] == "answered"


def test_the_timings_response_has_exactly_the_pipeline_stage_fields() -> None:
    # timings_dict / timings_response copy every StageTimings field: a stage added to one
    # side only would vanish from traces or fail the response model.
    import dataclasses

    from api.generation import StageTimings
    from api.routes.responses import timings_response
    from api.schemas import TimingsResponse

    names = [field.name for field in dataclasses.fields(StageTimings)]
    assert names == list(TimingsResponse.model_fields)
    timings = StageTimings(*range(1, len(names) + 1))
    assert timings_response(timings) == TimingsResponse(
        **dict(zip(names, range(1, len(names) + 1), strict=True))
    )


def test_an_answer_that_cites_nothing_is_reported_as_uncited() -> None:
    """It used to read as "answered": nothing told the reader it had no sources."""

    pipeline = _status_pipeline(FakeGenerator("Alpha is beta, as everyone knows."))

    assert pipeline.answer("alpha").answer_status == "uncited"
    assert _stream_done(pipeline, "alpha beta")["answer_status"] == "uncited"


class _LengthLimitedGenerator(FakeGenerator):
    """Reports, as LiteLLM's generator does, that the provider stopped at max_tokens."""

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        from api.llm import reset_finish_reason

        answer = super().complete(messages, settings)
        reset_finish_reason("length")
        return answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        from api.llm import reset_finish_reason

        yield from super().stream(messages, settings)
        reset_finish_reason("length")


def test_an_answer_cut_off_at_the_token_limit_is_flagged_in_both_modes_and_never_cached() -> None:
    """Asked again, a cut-off answer may come out whole: it isn't replayed for the TTL."""

    pipeline = _status_pipeline(_LengthLimitedGenerator("Alpha is documented [1] and"))

    grounded = pipeline.answer("alpha")
    assert grounded.truncated is True
    again = pipeline.answer("alpha")
    assert not again.cached and again.truncated is True

    done = _stream_done(pipeline, "alpha beta")
    assert done["truncated"] is True
    asked_again = _stream_done(pipeline, "alpha beta")
    assert not asked_again.get("cached") and asked_again["truncated"] is True

    plain = _status_pipeline(FakeGenerator("Alpha is documented [1]."))
    assert plain.answer("alpha").truncated is False
    assert _stream_done(plain, "alpha beta")["truncated"] is False


def test_only_an_ingest_that_reached_its_first_write_moves_the_corpus_generation() -> None:
    """A cancelled or refused upload changed nothing, yet emptied the answer cache."""

    from api.corpus import corpus_generation
    from api.ingestion import IngestionError

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings)

    def refuse() -> None:
        raise IngestionError("cancelled")

    before = corpus_generation()
    with pytest.raises(IngestionError):
        service.ingest("guide.txt", b"Intro\nalpha beta", before_first_write=refuse)
    assert corpus_generation() == before

    service.ingest("guide.txt", b"Intro\nalpha beta")
    assert corpus_generation() > before


def test_fetch_neighbors_finds_every_ordinal_past_leftover_copies() -> None:
    """A partial re-ingest leaves old and new points with the same ordinals; with a
    limit of exactly one point per ordinal, the copies crowded out the rest."""

    import uuid

    settings = make_settings(chunk_size_tokens=8, chunk_overlap_tokens=0)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(
        repository,
        StaticEmbeddingProvider([make_embedding(1.0) for _ in range(5)]),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest(
        "guide.md",
        b"# Notes\nOne two three. Four five six. Seven eight nine. Ten eleven twelve. "
        b"Thirteen fourteen fifteen.",
    )
    points, _ = client.scroll(settings.qdrant_collection, with_vectors=True, limit=100)
    first = next(point for point in points if (point.payload or {}).get("chunk_ordinal") == 1)
    client.upsert(
        settings.qdrant_collection,
        [
            models.PointStruct(id=str(uuid.uuid4()), vector=first.vector, payload=first.payload)
            for _ in range(2)
        ],
    )

    fetched = repository.fetch_neighbors(settings, "guide.md", [1, 2, 3])

    assert {(point.payload or {}).get("chunk_ordinal") for point in fetched} == {1, 2, 3}


def test_a_streamed_answer_is_cached_when_the_client_leaves_at_done() -> None:
    from api.answer_cache import AnswerCache

    settings = make_settings(followups_enabled=True)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        answer_cache=AnswerCache(max_entries=8, ttl_seconds=60),
    )

    stream = pipeline.answer_stream("alpha")
    for event in stream:
        if event["type"] == "done":
            break  # the client leaves while follow-up questions would be generated
    stream.close()

    replay = [event for event in pipeline.answer_stream("alpha") if event["type"] == "done"]
    assert replay[0].get("cached") is True
    assert replay[0]["answer"] == "Alpha is documented [1]."


def test_a_capped_neighbour_expansion_keeps_adjacent_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The filter drops a chunk next to a kept one because expansion brings its text
    back; capped by CONTEXT_NEIGHBOR_MAX_CHARS, it brings back only a slice of it."""

    # Passage selection lives in api.passage_selection (re-exported by api.pipeline).
    import api.passage_selection as pipeline_module

    seen: list[bool] = []
    real = pipeline_module.select_diverse

    def spy(outcome, settings, drop_neighbours=True):  # type: ignore[no-untyped-def]
        seen.append(drop_neighbours)
        return real(outcome, settings, drop_neighbours=drop_neighbours)

    monkeypatch.setattr(pipeline_module, "select_diverse", spy)
    for cap, expected in ((0, True), (300, False)):
        settings = make_settings(context_neighbor_max_chars=cap)
        client = QdrantClient(":memory:")
        repository = VectorRepository(client)
        IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
            "guide.txt", b"Intro\nalpha beta"
        )
        RagPipeline(
            repository=repository,
            embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
            reranker=FakeReranker(),
            generator=SequencedGenerator(["unused"]),
            settings=settings,
        ).retrieve("alpha")
        assert seen[-1] is expected, cap


def _follow_up_pipeline(
    answers: list[str], **settings_overrides: Any
) -> tuple[RagPipeline, SequencedGenerator, FakeReranker, ListTraceStore]:
    settings = make_settings(**settings_overrides)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "leave.txt", b"Vacation\nvacation days"
    )
    generator = SequencedGenerator(answers)
    reranker = FakeReranker()
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=generator,
        settings=settings,
        trace_store=trace_store,
    )
    return pipeline, generator, reranker, trace_store


_VACATION_HISTORY: list[ChatMessage] = [
    {"role": "user", "content": "How many vacation days do full-time staff get?"},
    {"role": "assistant", "content": "Twenty-eight vacation days per year [1]."},
]


def test_an_elliptical_follow_up_is_condensed_and_both_queries_are_searched() -> None:
    # "Explain in more detail" names no pronoun and has three content words, so it was
    # judged standalone: searched as is, nothing cleared the rerank bar, and the second
    # question of a conversation was answered "not enough information".
    pipeline, generator, reranker, traces = _follow_up_pipeline(
        ["How are vacation days for full-time staff calculated?", "They accrue monthly [1]."]
    )

    grounded = pipeline.answer("Explain in more detail", history=_VACATION_HISTORY)

    assert grounded.answer == "They accrue monthly [1]."
    # Both readings are searched; the rerank scores against the rewrite.
    assert reranker.seen_queries == ["How are vacation days for full-time staff calculated?"]
    trace = traces.traces[0]
    assert trace.condensed_question == "How are vacation days for full-time staff calculated?"
    assert trace.condense_note is None
    assert trace.query_variants == ["Explain in more detail"]
    # The answering prompt shows the question as asked, plus how it was read.
    final_user = generator.calls[-1][0][-1]["content"]
    assert final_user.startswith(
        "Question:\nExplain in more detail\n(Read with the conversation as: "
        "How are vacation days for full-time staff calculated?)"
    )


def test_a_standalone_follow_up_is_noted_in_the_trace_and_searched_once() -> None:
    pipeline, generator, _, traces = _follow_up_pipeline(["Twenty-eight days [1]."])

    pipeline.answer("How many vacation days do full-time staff get?", history=_VACATION_HISTORY)

    assert generator.call_count == 1
    trace = traces.traces[0]
    assert trace.condensed_question is None
    assert trace.condense_note == "standalone"
    assert trace.query_variants == []
    assert trace.config.reranker_model == pipeline._settings.reranker_model


@pytest.mark.parametrize(
    ("condense_output", "expected_query", "note"),
    [
        (
            "Standalone question: How do vacation days accrue?",
            "How do vacation days accrue?",
            "cleaned",
        ),
        (
            "Standalone question:\nHow do vacation days accrue?",
            "How do vacation days accrue?",
            "cleaned",
        ),
        ('"How do vacation days accrue?"', "How do vacation days accrue?", None),
        (
            "The provided documents do not contain enough information.",
            None,
            "rejected: not a question",
        ),
        # A question that only uses the words is a rewrite.
        (
            "What happens if a receipt does not contain a date?",
            "What happens if a receipt does not contain a date?",
            None,
        ),
        ("   ", None, "empty"),
    ],
)
def test_the_condense_output_is_cleaned_or_rejected(
    condense_output: str, expected_query: str | None, note: str
) -> None:
    pipeline, _, reranker, traces = _follow_up_pipeline([condense_output, "Monthly [1]."])

    pipeline.answer("Explain in more detail", history=_VACATION_HISTORY)

    trace = traces.traces[0]
    assert trace.condensed_question == expected_query
    assert trace.condense_note == note
    # A rejected rewrite falls back to the raw question.
    assert reranker.seen_query == (expected_query or "Explain in more detail")


def test_a_condense_cut_off_at_its_token_limit_is_not_searched() -> None:
    class CutOffCondense(SequencedGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            answer = super().complete(messages, settings)
            reset_finish_reason("length" if self.call_count == 1 else "stop")
            return answer

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "leave.txt", b"Vacation\nvacation days"
    )
    traces = ListTraceStore()
    reranker = FakeReranker()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=CutOffCondense(["Full-time staff receive twenty-eight", "Monthly [1]."]),
        settings=settings,
        trace_store=traces,
    )

    pipeline.answer("Explain in more detail", history=_VACATION_HISTORY)

    assert traces.traces[0].condense_note == "rejected: hit condense_max_tokens"
    assert reranker.seen_query == "Explain in more detail"


@pytest.mark.parametrize("stream", [False, True])
def test_an_exchange_answered_not_enough_information_is_left_out_of_history(
    stream: bool,
) -> None:
    # Sent back, the refusal went into the condense prompt (it rewrote "What if they miss
    # it?" around the refusal) and primed the answering model to refuse again.
    history: list[ChatMessage] = [
        *_VACATION_HISTORY,
        {"role": "user", "content": "Explain the second point"},
        {"role": "assistant", "content": INSUFFICIENT_CONTEXT_ANSWER},
        {"role": "user", "content": "How many sick days do contractors get?"},
        {
            "role": "assistant",
            "content": "The provided documents do not contain enough information to "
            "determine how many sick days contractors get [1][2].",
        },
        {"role": "user", "content": "Is anything missing?"},
        {
            "role": "assistant",
            "content": "The documents do not contain the accrual rate, but days carry over [1].",
        },
    ]
    pipeline, generator, _, traces = _follow_up_pipeline(
        ["What happens to unused vacation days?", "They carry over [1]."]
    )

    if stream:
        list(pipeline.answer_stream("What happens to the unused ones?", history=history))
    else:
        pipeline.answer("What happens to the unused ones?", history=history)

    for messages, _ in generator.calls:
        text = "\n".join(message["content"] for message in messages)
        assert "Explain the second point" not in text
        assert INSUFFICIENT_CONTEXT_ANSWER not in text
        assert "sick days" not in text  # a refusal that cites its sources is one too
        # A partial answer that cites a source still answered something.
        assert "Is anything missing?" in text
    assert traces.traces[0].history_message_count == 4


def test_a_model_declared_insufficiency_is_traced_as_insufficient_context() -> None:
    pipeline, _, _, traces = _follow_up_pipeline(
        ["The provided documents do not contain enough information."]
    )

    pipeline.answer("How do I file a patent?")

    assert traces.traces[0].status == "insufficient_context"


class LowScoringReranker:
    """Scores every passage under rerank_min_score (sigmoid(-4) = 0.018)."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [-4.0 for _ in documents]


def _weak_match_pipeline(answer: str, **overrides: Any) -> tuple[RagPipeline, SequencedGenerator]:
    settings = make_settings(**overrides)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "models.txt", b"Kinds\nFoundation models"
    )
    generator = SequencedGenerator([answer])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=generator,
        settings=settings,
    )
    return pipeline, generator


@pytest.mark.parametrize("stream", [False, True])
def test_nothing_over_the_bar_still_asks_the_model_with_the_closest_passages(
    stream: bool,
) -> None:
    # "what are foundational models" was refused outright: the reranker in use scored
    # the passage that answers it 0.006, under a floor set on another model's scale.
    pipeline, generator = _weak_match_pipeline("Foundation models are trained in house [1].")

    if stream:
        done = [
            e for e in pipeline.answer_stream("what are foundational models") if e["type"] == "done"
        ][0]
        status, weak, sources = done["answer_status"], done["weak_matches"], done["sources"]
    else:
        grounded = pipeline.answer("what are foundational models")
        status, weak, sources = grounded.answer_status, grounded.weak_matches, grounded.sources

    assert status == "answered"
    assert weak is True
    assert len(sources) == 1
    prompt = generator.calls[-1][0][-1]["content"]
    assert WEAK_MATCH_INSTRUCTION in prompt


def test_a_weak_match_the_model_declines_is_insufficient_context() -> None:
    pipeline, _ = _weak_match_pipeline(
        "The provided documents do not contain enough information to answer that."
    )

    grounded = pipeline.answer("what is the boiling point of mercury")

    assert grounded.weak_matches is True
    assert grounded.answer_status == "insufficient_context"


def test_a_fallback_count_of_zero_refuses_at_once_as_before() -> None:
    pipeline, generator = _weak_match_pipeline("unused", rerank_fallback_count=0)

    grounded = pipeline.answer("what are foundational models")

    assert grounded.answer_status == "no_context"
    assert grounded.weak_matches is False
    assert generator.call_count == 0


def test_an_answer_over_the_bar_carries_no_weak_match_instruction() -> None:
    pipeline, generator, _, _ = _follow_up_pipeline(["Twenty-eight [1]."])

    grounded = pipeline.answer("How many vacation days do full-time staff get?")

    assert grounded.weak_matches is False
    assert WEAK_MATCH_INSTRUCTION not in generator.calls[-1][0][-1]["content"]


def test_a_weak_match_answer_keeps_its_flag_when_replayed_from_the_cache() -> None:
    from api.answer_cache import AnswerCache

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "models.txt", b"Kinds\nFoundation models"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=FakeGenerator("Foundation models are trained in house [1]."),
        settings=settings,
        answer_cache=AnswerCache(max_entries=8, ttl_seconds=60),
    )

    assert pipeline.answer("foundation models").weak_matches is True
    replay = pipeline.answer("foundation models")
    assert replay.cached and replay.weak_matches is True
    assert _stream_done(pipeline, "kinds of models")["weak_matches"] is True
    replayed = _stream_done(pipeline, "kinds of models")
    assert replayed.get("cached") and replayed["weak_matches"] is True


def test_the_weak_match_fallback_sends_only_rerank_fallback_count_passages() -> None:
    # select_diverse fills up to rerank_top_k from the scored list: the fallback sent 8
    # below-the-bar passages instead of 3.
    settings = make_settings(
        rerank_top_k=8, max_context_chunks=8, fused_top_n=8, rerank_fallback_count=3
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings)
    for name, word in [
        ("a", "apple"),
        ("b", "banana"),
        ("c", "cherry"),
        ("d", "damson"),
        ("e", "elder"),
    ]:
        service.ingest(f"{name}.txt", f"Fruit\n{word} grows here".encode())
    generator = SequencedGenerator(["Apples grow here [1]."])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=generator,
        settings=settings,
    )

    pipeline.answer("which fruit grows here")

    prompt = generator.calls[-1][0][-1]["content"]
    assert "[3] filename=" in prompt and "[4] filename=" not in prompt


@pytest.mark.parametrize("stream", [False, True])
def test_a_weak_match_answer_is_marked_in_its_trace(stream: bool) -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "models.txt", b"Kinds\nFoundation models"
    )
    traces = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=SequencedGenerator(["Trained in house [1]."]),
        settings=settings,
        trace_store=traces,
    )

    if stream:
        list(pipeline.answer_stream("what are foundational models"))
    else:
        pipeline.answer("what are foundational models")

    assert traces.traces[0].weak_matches is True
    assert traces.traces[0].config.reranker_model == settings.reranker_model


def _streaming_pipeline(settings: AppSettings) -> RagPipeline:
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    return RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented [1]."),
        settings=settings,
    )


def test_a_question_waits_for_the_local_model_and_says_so() -> None:
    from api.llm import GenerationSlot

    settings = make_settings(llm_provider="ollama")
    pipeline = _streaming_pipeline(settings)
    holder = GenerationSlot(settings)
    assert holder.acquire()  # another question is generating
    events: list[dict[str, Any]] = []
    waiting = threading.Event()

    def ask() -> None:
        for event in pipeline.answer_stream("alpha"):
            events.append(dict(event))
            if event.get("stage") == "waiting_for_model":
                waiting.set()

    thread = threading.Thread(target=ask)
    thread.start()
    assert waiting.wait(10)
    assert events[-1]["stage"] == "waiting_for_model"
    assert not any(event["type"] == "delta" for event in events)
    holder.release()
    thread.join(10)
    stages = [event["stage"] for event in events if event["type"] == "stage"]
    assert stages == ["searching", "waiting_for_model", "reading"]
    reading = next(event for event in events if event.get("stage") == "reading")
    assert reading["prompt_tokens"] > 0
    assert "eta_ms" not in reading  # nothing measured yet
    assert events[-1]["type"] == "done"
    # The finished question gave its place back.
    after = GenerationSlot(settings)
    assert after.try_acquire()
    after.release()


def test_a_question_whose_reader_left_while_waiting_never_calls_the_model() -> None:
    from api.llm import GenerationSlot

    settings = make_settings(llm_provider="ollama")
    pipeline = _streaming_pipeline(settings)
    holder = GenerationSlot(settings)
    assert holder.acquire()
    gone = threading.Event()
    events = []
    thread = threading.Thread(
        target=lambda: events.extend(pipeline.answer_stream("alpha", should_stop=gone.is_set))
    )
    thread.start()
    time.sleep(0.5)
    gone.set()
    thread.join(10)
    assert not thread.is_alive()
    assert [event["type"] for event in events][-1] == "stage"
    assert not any(event["type"] in ("delta", "done") for event in events)
    holder.release()


def test_the_reading_stage_carries_the_measured_eta() -> None:
    from api import llm

    settings = make_settings(llm_provider="ollama")
    llm._record_prefill(settings, 5000, 50.0)  # 100 estimated tokens/s measured
    events = list(_streaming_pipeline(settings).answer_stream("alpha"))
    reading = next(event for event in events if event.get("stage") == "reading")
    assert reading["eta_ms"] == round(reading["prompt_tokens"] / 100 * 1000)


class SlotRecordingGenerator(SequencedGenerator):
    """Records, per call, whether the calling thread held the local model's place."""

    def __init__(self, answers: list[str], settings: AppSettings) -> None:
        super().__init__(answers)
        self.settings = settings
        self.held: list[bool] = []

    def _record(self) -> None:
        from api.llm import GenerationSlot

        self.held.append(not GenerationSlot(self.settings).needed)

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self._record()
        return super().complete(messages, settings)

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):
        self._record()
        yield from super().stream(messages, settings)


_FOLLOW_UP_HISTORY: list[ChatMessage] = [
    {"role": "user", "content": "What is alpha?"},
    {"role": "assistant", "content": "Alpha is the first letter [1]."},
]


def test_a_follow_up_waits_for_the_local_model_before_condensing_and_says_so() -> None:
    from api.llm import GenerationSlot

    settings = make_settings(llm_provider="ollama")
    pipeline = _streaming_pipeline(settings)
    generator = SlotRecordingGenerator(["What is alpha in detail?", "Alpha [1]."], settings)
    pipeline._generator = generator
    holder = GenerationSlot(settings)
    assert holder.acquire()
    events: list[dict[str, Any]] = []
    waiting = threading.Event()

    def ask() -> None:
        for event in pipeline.answer_stream("Explain in more detail", history=_FOLLOW_UP_HISTORY):
            events.append(dict(event))
            if event.get("stage") == "waiting_for_model":
                waiting.set()

    thread = threading.Thread(target=ask)
    thread.start()
    assert waiting.wait(10)
    assert generator.calls == []  # the condense call waits too
    holder.release()
    thread.join(10)
    stages = [event["stage"] for event in events if event["type"] == "stage"]
    assert stages[:2] == ["waiting_for_model", "condensing"]
    assert events[-1]["type"] == "done"
    # Both calls ran holding the place; it was given back in between and at the end.
    assert generator.held == [True, True]
    after = GenerationSlot(settings)
    assert after.try_acquire()
    after.release()


def test_a_follow_up_whose_reader_left_while_waiting_never_condenses() -> None:
    from api.llm import GenerationSlot

    settings = make_settings(llm_provider="ollama")
    pipeline = _streaming_pipeline(settings)
    generator = SlotRecordingGenerator(["What is alpha?"], settings)
    pipeline._generator = generator
    holder = GenerationSlot(settings)
    assert holder.acquire()
    gone = threading.Event()
    events: list[Any] = []
    thread = threading.Thread(
        target=lambda: events.extend(
            pipeline.answer_stream(
                "Explain in more detail", history=_FOLLOW_UP_HISTORY, should_stop=gone.is_set
            )
        )
    )
    thread.start()
    time.sleep(0.5)
    gone.set()
    thread.join(10)
    assert not thread.is_alive()
    assert generator.calls == []
    assert events[-1]["stage"] == "waiting_for_model"
    holder.release()


def test_a_sync_answer_holds_the_local_model_through_its_citation_retry() -> None:
    settings = make_settings(llm_provider="ollama", citation_retry_mode="llm")
    pipeline = _streaming_pipeline(settings)
    generator = SlotRecordingGenerator(
        ["Alpha has no marker.", "Alpha is documented [1]."], settings
    )
    pipeline._generator = generator

    result = pipeline.answer("alpha")

    assert result.citation_retry_used
    assert generator.held == [True, True]


def test_an_ingest_already_refused_is_refused_before_it_parses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.ingest_service as ingest_service_module
    from api.ingestion import IngestionError

    parsed: list[str] = []
    real_parse = ingest_service_module.parse_with_limit

    def counting_parse(filename: str, content: bytes, settings: AppSettings) -> Any:
        parsed.append(filename)
        return real_parse(filename, content, settings)

    monkeypatch.setattr(ingest_service_module, "parse_with_limit", counting_parse)
    settings = make_settings()
    service = IngestService(
        VectorRepository(QdrantClient(":memory:")),
        StaticEmbeddingProvider([make_embedding(1.0)]),
        settings,
    )

    def deleted_while_queued() -> None:
        raise IngestionError("'guide.txt' was deleted before its re-index ran")

    with pytest.raises(IngestionError, match="deleted before"):
        service.ingest("guide.txt", b"Intro\nalpha beta", precondition=deleted_while_queued)
    assert parsed == []


def test_a_changed_upload_is_told_from_one_point_not_a_full_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings)
    service.ingest("guide.txt", b"Intro\nalpha beta", dedupe=True)
    scans: list[str] = []
    real_scan = VectorRepository.document_metadata

    def counting_scan(self: VectorRepository, s: AppSettings, filename: str) -> Any:
        scans.append(filename)
        return real_scan(self, s, filename)

    monkeypatch.setattr(VectorRepository, "document_metadata", counting_scan)
    edited = service.ingest("guide.txt", b"Intro\nalpha beta gamma", dedupe=True)
    assert edited.chunks_ingested == 1 and scans == []
    same = service.ingest("guide.txt", b"Intro\nalpha beta gamma", dedupe=True)
    assert same.unchanged and scans == ["guide.txt"]


def test_query_expansion_waits_for_the_local_model_and_says_so() -> None:
    from api.llm import GenerationSlot

    settings = make_settings(
        llm_provider="ollama", query_expansion_enabled=True, query_expansion_count=2
    )
    pipeline = _streaming_pipeline(settings)
    generator = SlotRecordingGenerator(
        ["alpha variant one\nalpha variant two", "Alpha [1]."], settings
    )
    pipeline._generator = generator
    holder = GenerationSlot(settings)
    assert holder.acquire()
    events: list[dict[str, Any]] = []
    waiting = threading.Event()

    def ask() -> None:
        for event in pipeline.answer_stream("alpha"):
            events.append(dict(event))
            if event.get("stage") == "waiting_for_model":
                waiting.set()

    thread = threading.Thread(target=ask)
    thread.start()
    assert waiting.wait(10)
    assert generator.calls == []
    holder.release()
    thread.join(10)
    stages = [event["stage"] for event in events if event["type"] == "stage"]
    assert stages[:2] == ["waiting_for_model", "searching"]
    assert events[-1]["type"] == "done"
    assert generator.held == [True, True]


class NarrowRecordingRepository(CountingRepository):
    """Records the narrowing each hybrid search was given."""

    def __init__(self, inner: VectorRepository) -> None:
        super().__init__(inner)
        self.narrowings: list[Any] = []

    def hybrid_search(  # type: ignore[override]
        self,
        settings: AppSettings,
        query_embedding: Any,
        filenames: Any = None,
        tags: Any = None,
        narrow: Any = None,
        **kwargs: Any,
    ) -> Any:
        self.search_calls += 1
        self.narrowings.append(narrow)
        return self.inner.hybrid_search(
            settings, query_embedding, filenames, tags, narrow=narrow, **kwargs
        )


def test_a_question_narrowing_reaches_every_search_leg() -> None:
    """The condensed rewrite, the raw follow-up searched beside it and each expansion
    variant are all narrowed — a leg searched unnarrowed would bring passages back
    from outside the pages the user asked about."""

    from api.pipeline import AnswerOverrides
    from api.repository import PassageFilter

    settings = make_settings(query_expansion_enabled=True, query_expansion_count=2)
    inner = VectorRepository(QdrantClient(":memory:"))
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    recording = NarrowRecordingRepository(inner)
    generator = SequencedGenerator(
        ["What does alpha cover?", "variant one\nvariant two", "Alpha is documented [1]."]
    )
    pipeline = RagPipeline(
        repository=recording,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
    )
    narrow = PassageFilter(page_min=1, page_max=1)

    pipeline.answer(
        "And what about it?",
        AnswerOverrides(narrow=narrow),
        history=[
            {"role": "user", "content": "Tell me about alpha."},
            {"role": "assistant", "content": "Alpha is a guide [1]."},
        ],
    )

    # Rewrite + raw follow-up + 2 variants.
    assert recording.search_calls == 4
    assert recording.narrowings == [narrow] * 4


def test_the_answer_format_and_language_reach_the_prompt_and_the_cache_key() -> None:
    from api.answer_cache import AnswerCache
    from api.pipeline import AnswerOverrides

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    generator = FakeGenerator("Alpha is documented [1].")
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=generator,
        settings=settings,
        answer_cache=AnswerCache(10, 600),
    )

    plain = pipeline.answer("alpha")
    bullets = pipeline.answer("alpha", AnswerOverrides(answer_format="bullets"))
    german = pipeline.answer("alpha", AnswerOverrides(answer_language="German"))

    assert not plain.cached and not bullets.cached and not german.cached
    assert "Write the answer in German." in generator.messages[0]["content"]
    assert pipeline.answer("alpha", AnswerOverrides(answer_format="bullets")).cached


def test_picked_passages_are_answered_without_their_neighbours() -> None:
    """A question over chunk_ids (Ask about these) reads only those passages."""

    from api.repository import PassageFilter

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=20)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
    )
    everything = pipeline.retrieve("alpha")
    assert any(chunk.expanded_text for chunk in everything.context_chunks)
    picked = everything.context_chunks[0].chunk_id

    phase = pipeline.retrieve("alpha", narrow=PassageFilter(chunk_ids=(picked,)))

    assert [chunk.chunk_id for chunk in phase.context_chunks] == [picked]
    assert phase.context_chunks[0].expanded_text is None


@pytest.mark.parametrize("low_scores", [False, True])
def test_adjacent_picked_passages_are_both_answered_from(low_scores: bool) -> None:
    """Two picked passages next to each other: the diversity filter used to drop the
    second as the first's neighbour, and (with no neighbour expansion for picks) its
    text never reached the prompt. Nor does the score floor decide what was picked."""

    from api.repository import PassageFilter

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=20)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    by_ordinal = {
        int(chunk["chunk_ordinal"]): str(chunk["chunk_id"])
        for chunk in repository.chunks_for_filename(settings, "guide.txt")
    }
    picked = (by_ordinal[4], by_ordinal[5])
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker() if low_scores else FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
    )

    phase = pipeline.retrieve("alpha", narrow=PassageFilter(chunk_ids=picked))

    assert sorted(chunk.chunk_id for chunk in phase.context_chunks) == sorted(picked)
    assert phase.below_min_score is False


def test_neighbour_text_stays_inside_a_section_narrowing() -> None:
    from api.repository import PassageFilter

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=60, min_section_words=5)
    repository = VectorRepository(QdrantClient(":memory:"))
    leave = " ".join(f"Annual leave rule {i} applies to every employee." for i in range(4))
    travel = " ".join(f"Travel needs approval from a manager, step {i}." for i in range(4))
    document = f"# Leave\n\n{leave}\n\n# Travel\n\n{travel}".encode()
    IngestService(repository, OnePerText(), settings).ingest("policy.md", document)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Twenty [1]."),
        settings=settings,
    )
    sections = {
        int(chunk["chunk_ordinal"]): chunk["section"]
        for chunk in repository.chunks_for_filename(settings, "policy.md")
    }
    assert set(sections.values()) == {"Leave", "Travel"}

    # The last Leave passage's next neighbour is the first Travel one.
    phase = pipeline.retrieve("leave", narrow=PassageFilter(section="Leave"))

    assert phase.context_chunks
    for chunk in phase.context_chunks:
        assert chunk.section == "Leave"
        assert "Travel needs approval" not in (chunk.expanded_text or "")


def test_a_similar_passages_search_queries_with_the_passages_own_vectors() -> None:
    class NoQueries:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            raise AssertionError("a passage search embeds no query")

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(chunk_size_tokens=20)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    seed = repository.chunks_for_filename(settings, "guide.txt")[0]
    reranker = FakeReranker()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=NoQueries(),
        reranker=reranker,
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    phase = pipeline.retrieve_similar(str(seed["chunk_id"]))

    assert phase is not None
    assert seed["chunk_id"] not in {chunk.chunk_id for chunk in phase.context_chunks}
    # Scored against the passage as it was embedded: its file and section, then text.
    assert reranker.seen_queries[0].startswith("guide.txt › ")
    assert pipeline.retrieve_similar("no-such-passage") is None


def test_stricter_answers_leave_out_neighbours_and_weak_matches() -> None:
    from api.answer_cache import AnswerCache
    from api.pipeline import AnswerOverrides

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=20)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    traces = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
        answer_cache=AnswerCache(10, 600),
        trace_store=traces,
    )
    assert any(c.expanded_text for c in pipeline.retrieve("alpha").context_chunks)
    strict = AnswerOverrides(passages_only=True)
    assert not any(c.expanded_text for c in pipeline.retrieve("alpha", strict).context_chunks)

    assert not pipeline.answer("alpha").cached
    # Another answer, not the unrestricted one's cache entry.
    assert not pipeline.answer("alpha", strict).cached
    assert traces.traces[-1].config is not None
    assert traces.traces[-1].config.context_neighbor_radius == 0

    weak = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
    )
    assert weak.answer("alpha").weak_matches is True
    refused = weak.answer("alpha", AnswerOverrides(strong_matches_only=True))
    assert refused.answer_status == "no_context" and refused.weak_matches is False


def test_a_sync_question_with_nothing_to_answer_from_never_waits_for_the_model() -> None:
    """The canned "not enough information" answer makes no LLM call, so it must not
    queue behind another question's generation at a local model."""

    from api.llm import GenerationSlot

    settings = make_settings(llm_provider="ollama", rerank_fallback_count=0)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "models.txt", b"Kinds\nFoundation models"
    )
    traces = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=SequencedGenerator([]),
        settings=settings,
        trace_store=traces,
    )
    holder = GenerationSlot(settings)
    assert holder.acquire()  # another question is generating
    try:
        result: list[Any] = []
        thread = threading.Thread(target=lambda: result.append(pipeline.answer("anything")))
        thread.start()
        thread.join(10)
        assert not thread.is_alive()
    finally:
        holder.release()
    assert result[0].answer_status == "no_context"
    assert traces.traces[0].answer_status == "no_context"


@pytest.mark.parametrize("stream", [False, True])
def test_a_trace_records_the_answer_status_and_what_the_prompt_left_out(stream: bool) -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    traces = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha is documented, with no marker."),
        settings=settings.model_copy(update={"citation_retry_mode": "off"}),
        trace_store=traces,
    )
    if stream:
        list(pipeline.answer_stream("alpha"))
    else:
        pipeline.answer("alpha")
    trace = traces.traces[0]
    assert trace.answer_status == "uncited"
    assert trace.status == "ok"
    assert trace.truncated is False
    assert trace.dropped_history_messages == 0


def test_a_streamed_answer_with_no_context_still_reports_its_usage() -> None:
    settings = make_settings(rerank_fallback_count=0)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "models.txt", b"Kinds\nFoundation models"
    )
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=LowScoringReranker(),
        generator=SequencedGenerator([]),
        settings=settings,
    )
    done = [event for event in pipeline.answer_stream("anything") if event["type"] == "done"]
    # The key is there (None: the fake generator reports no tokens), as on an answer.
    assert "usage" in done[0]
    assert done[0]["answer_status"] == "no_context"


def test_a_left_out_passage_is_neither_a_source_nor_a_neighbour() -> None:
    """Asking again without a source: the passage isn't retrieved, and its text doesn't
    come back as another passage's neighbour context."""

    from api.answer_cache import AnswerCache
    from api.pipeline import AnswerOverrides
    from api.repository import PassageFilter

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(context_neighbor_radius=1, chunk_size_tokens=20)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
        answer_cache=AnswerCache(10, 600),
    )
    everything = pipeline.retrieve("alpha")
    left_out = everything.context_chunks[0]

    narrow = PassageFilter(exclude_chunk_ids=(left_out.chunk_id,))
    phase = pipeline.retrieve("alpha", narrow=narrow)

    assert left_out.chunk_id not in {chunk.chunk_id for chunk in phase.context_chunks}
    assert all(left_out.text not in (chunk.expanded_text or "") for chunk in phase.context_chunks)
    # Not answered from the unnarrowed question's cache entry.
    assert not pipeline.answer("alpha").cached
    assert not pipeline.answer("alpha", AnswerOverrides(narrow=narrow)).cached


def test_the_recency_boost_reorders_kept_passages_and_drops_none() -> None:
    from api.pipeline import RECENCY_HORIZON_SECONDS, recency_ordered
    from api.reranking import RerankedChunk

    def chunk(chunk_id: str, score: float, uploaded_at: float | None) -> RerankedChunk:
        return RerankedChunk(
            point_id=chunk_id,
            filename=f"{chunk_id}.md",
            page=1,
            section="",
            chunk_id=chunk_id,
            text="t",
            retrieval_score=0.1,
            rerank_score=score,
            uploaded_at=uploaded_at,
        )

    year = RECENCY_HORIZON_SECONDS
    old = chunk("old", 0.80, 0.0)
    new = chunk("new", 0.75, 2 * year)
    undated = chunk("undated", 0.78, None)

    def order(weight: float) -> list[str]:
        return [c.chunk_id for c in recency_ordered([old, undated, new], weight)]

    assert order(0.0) == ["old", "undated", "new"]
    assert order(0.1) == ["new", "old", "undated"]
    # Uploaded seconds apart (one folder indexed in one go): told apart by score alone.
    close = [chunk("a", 0.80, 1000.0), chunk("b", 0.79, 1005.0)]
    assert [c.chunk_id for c in recency_ordered(close, 0.5)] == ["a", "b"]


def test_a_question_about_the_past_gets_no_recency_boost() -> None:
    from api.pipeline import RECENCY_HORIZON_SECONDS, asks_about_the_past, select_passages
    from api.reranking import RerankedChunk

    year = RECENCY_HORIZON_SECONDS

    def chunk(chunk_id: str, score: float, uploaded_at: float) -> RerankedChunk:
        return RerankedChunk(
            point_id=chunk_id,
            filename=f"{chunk_id}.md",
            page=1,
            section="",
            chunk_id=chunk_id,
            text=f"text of {chunk_id}",
            retrieval_score=0.1,
            rerank_score=score,
            uploaded_at=uploaded_at,
        )

    scored = [chunk("old", 0.80, 0.0), chunk("new", 0.75, 2 * year)]
    settings = make_settings(recency_boost_weight=1.0, context_diversity_enabled=False)

    def first(question: str) -> str:
        return select_passages(scored, settings, question)[0][0].chunk_id

    assert first("How long is annual leave?") == "new"
    assert first("What did the 2019 policy say about leave?") == "old"
    assert first("How long was leave under the previous handbook?") == "old"
    assert asks_about_the_past("What was the original rule?")
    # Words that only sound like the past don't turn it off.
    assert not asks_about_the_past("What was decided about laptops?")
    assert not asks_about_the_past("Who did approve travel?")


def test_an_odd_history_cap_never_leaves_an_answer_first() -> None:
    settings = make_settings(conversation_max_history_messages=3)
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    history: list[ChatMessage] = [
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "reply 1"},
        {"role": "user", "content": "turn 2"},
        {"role": "assistant", "content": "reply 2"},
    ]
    trace_store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=SequencedGenerator(["condensed query", "Alpha is documented [1]."]),
        settings=settings,
        trace_store=trace_store,
    )

    pipeline.answer("alpha", history=history)

    prompt = trace_store.traces[0].prompt_messages
    assert prompt is not None
    # [system, user turn 2, assistant reply 2, user question]: "reply 1" went with turn 1.
    assert [message["role"] for message in prompt] == ["system", "user", "assistant", "user"]
    assert {"role": "assistant", "content": "reply 1"} not in prompt


def test_picked_passages_past_the_context_limit_are_reported_left_out() -> None:
    from api.pipeline import AnswerOverrides
    from api.repository import PassageFilter

    class OnePerText:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            return [make_embedding(1.0) for _ in texts]

    settings = make_settings(chunk_size_tokens=20, max_context_chunks=2, rerank_top_k=2)
    repository = VectorRepository(QdrantClient(":memory:"))
    text = " ".join(f"Sentence {i} talks about alpha topic {i}." for i in range(12)).encode()
    IngestService(repository, OnePerText(), settings).ingest("guide.txt", b"Intro\n" + text)
    picked = tuple(
        str(chunk["chunk_id"]) for chunk in repository.chunks_for_filename(settings, "guide.txt")
    )[:5]
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
    )
    overrides = AnswerOverrides(narrow=PassageFilter(chunk_ids=picked))

    answered = pipeline.answer("alpha", overrides)
    streamed = [
        event for event in pipeline.answer_stream("alpha", overrides) if event["type"] == "done"
    ]

    assert answered.passages_left_out == 3
    assert streamed[0]["passages_left_out"] == 3
    # Nothing picked: nothing reported.
    assert pipeline.answer("alpha").passages_left_out == 0


def test_leg_ranks_are_collected_only_for_a_traced_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    # RERANK_DENSE_BLEND reads them for every question (its documented extra query).
    settings = make_settings(rerank_dense_blend=0.0)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    asked: list[bool] = []
    real = repository.hybrid_search

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append("leg_ranks" in kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(repository, "hybrid_search", spy)
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=FakeGenerator("Alpha [1]."),
        settings=settings,
        trace_store=ListTraceStore(),
    )

    pipeline.retrieve("alpha")
    pipeline.retrieve("alpha", for_generation=False)
    assert asked == [False, False]
    pipeline.answer("alpha")
    assert asked[-1] is True

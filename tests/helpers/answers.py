"""Stand-in generators, one small document and ready chunks for tests of an answer."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.answer_cache import AnswerCache
from api.dependencies import clear_dependency_caches, get_generator
from api.generation import ChatMessage
from api.llm import GenerationError, note_fallback, reset_finish_reason
from api.pipeline import IngestService, RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankedChunk
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app
from tests.routes_http.support import make_settings as route_settings
from tests.test_pipeline import (
    FakeGenerator,
    FakeReranker,
    StaticEmbeddingProvider,
    make_embedding,
    make_settings,
)


def one_document_pipeline(generator: FakeGenerator, **overrides: object) -> RagPipeline:
    settings = make_settings(**{"followups_enabled": True, **overrides})
    repository = VectorRepository(QdrantClient(":memory:"))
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


def done_event(pipeline: RagPipeline, question: str) -> dict[str, object]:
    events = list(pipeline.answer_stream(question))
    return dict(next(event for event in events if event["type"] == "done"))


class CountingGenerator(FakeGenerator):
    def __init__(self, answer: str) -> None:
        super().__init__(answer)
        self.calls = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls += 1
        return super().complete(messages, settings)

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):  # type: ignore[no-untyped-def]
        self.calls += 1
        yield from super().stream(messages, settings)


def sse_events(text: str) -> list[dict[str, object]]:
    import json

    return [
        json.loads(line[len("data: ") :]) for line in text.splitlines() if line.startswith("data: ")
    ]


def retrieved_chunk(chunk_id: str, filename: str = "a.md") -> Any:
    from api.retrieval import RetrievedChunk

    return RetrievedChunk(f"p-{chunk_id}", filename, 1, "S", chunk_id, chunk_id, 0.5)


def scored_chunk(chunk_id: str, score: float, filename: str = "a.md") -> Any:
    from api.reranking import RerankedChunk

    return RerankedChunk(f"p-{chunk_id}", filename, 1, "S", chunk_id, chunk_id, 0.5, score)


def scored_file(filename: str, score: float) -> RerankedChunk:
    return RerankedChunk(
        point_id=filename,
        filename=filename,
        page=1,
        section="",
        chunk_id=f"{filename}-1",
        text="text",
        retrieval_score=0.5,
        rerank_score=score,
    )


class FailingGenerator:
    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        raise GenerationError("provider down")

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        raise GenerationError("provider down")


LEAVE_DOC = b"Leave\nStaff take annual leave of 28 days after asking their manager in writing."


class Says:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
        return self.text

    def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
        yield self.text


def answering_client(text: str, **overrides: Any) -> Any:
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(citation_retry_enabled=False, followups_enabled=False, **overrides),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: Says(text)
    return TestClient(app)


class CutOff:
    """An answer cut off at the token limit, then further replies, each with how it ended."""

    def __init__(self, first: str, *later: str | tuple[str, str]) -> None:
        replies = [said if isinstance(said, tuple) else (said, "stop") for said in later]
        self.says = [(first, "length"), *replies]
        self.calls = 0

    def complete(self, messages: Any, settings: Any) -> str:
        return "".join(self.stream(messages, settings))

    def stream(self, messages: Any, settings: Any) -> Iterator[str]:
        text, end = self.says[self.calls]
        self.calls += 1
        if self.calls > 1:
            note_fallback("the-other-model")
        yield text
        reset_finish_reason(end)


def policy_passage(text: str, number: int = 1, filename: str = "policy.md") -> RerankedChunk:
    return RerankedChunk(
        point_id=f"p{number}",
        filename=filename,
        page=1,
        section="S",
        chunk_id=f"c{number}",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


def passage_of(text: str, filename: str = "a.md") -> RerankedChunk:
    return RerankedChunk(
        point_id="1",
        filename=filename,
        page=1,
        section="S",
        chunk_id="c1",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


def bare_passage(text: str, chunk_id: str = "c1") -> RerankedChunk:
    return RerankedChunk(
        point_id=chunk_id,
        filename="a.txt",
        page=None,
        section=None,
        chunk_id=chunk_id,
        text=text,
        retrieval_score=0.0,
        rerank_score=0.0,
    )


def ranked_chunk(
    point_id: str, score: float, filename: str = "a.md", **extra: Any
) -> RerankedChunk:
    return RerankedChunk(
        point_id=point_id,
        filename=filename,
        page=1,
        section="S",
        chunk_id=point_id,
        text=point_id,
        retrieval_score=0.5,
        rerank_score=score,
        **extra,
    )

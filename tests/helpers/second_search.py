"""Two documents of which the second is found only by a second search."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from qdrant_client import QdrantClient, models

from api.embeddings import EmbeddedText
from api.ingest_service import IngestService
from api.llm import ChatMessage
from api.pipeline import RagPipeline
from api.repository import VectorRepository
from api.settings import AppSettings
from tests.factories import in_memory_qdrant, make_test_settings


class NameReranker:
    """Scores the reporting line high only once the query names who it is about."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        asked = set(query.casefold().split())
        return [-10.0 if "reports" in d and "alice" not in asked else 1.0 for d in documents]


class OneVectorEmbedder:
    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        return [
            EmbeddedText(
                dense=[1.0, 0.0, 0.0], sparse=models.SparseVector(indices=[1], values=[1.0])
            )
            for _ in texts
        ]


class ScriptedGenerator:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.calls = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls += 1
        return self.answers[min(self.calls - 1, len(self.answers) - 1)]

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        yield self.complete(messages, settings)


def two_document_pipeline(generator: ScriptedGenerator, **settings: Any) -> RagPipeline:
    config = make_test_settings(
        **in_memory_qdrant("second_hop"),
        chunk_size_tokens=40,
        chunk_overlap_tokens=0,
        rerank_fallback_count=0,
        **settings,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    ingest = IngestService(repository, OneVectorEmbedder(), config)
    ingest.ingest("budget.md", b"# Budget\nThe budget form is approved by Alice Smith.")
    ingest.ingest("people.md", b"# People\nAlice Smith reports to Bob Jones.")
    return RagPipeline(
        repository=repository,
        embedding_provider=OneVectorEmbedder(),
        reranker=NameReranker(),
        generator=generator,
        settings=config,
    )


DECLINE = "The provided documents do not contain enough information to answer this."

"""Hybrid retrieval: turns fused vector-store candidates into retrieval chunks."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from qdrant_client import models

from api.embeddings import EmbeddedText, EmbeddingError
from api.parsers.common import clean_text

logger = logging.getLogger(__name__)


class RetrievalError(RuntimeError):
    """Raised when candidate retrieval fails."""


class RetrievalPayloadError(RetrievalError):
    """Raised when a stored point is missing required citation metadata."""


class RetrievalConfigError(RetrievalError):
    """Raised when a per-request retrieval override is invalid against server config."""


class QueryEmbeddingProvider(Protocol):
    """Embedding provider surface used by retrieval."""

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]: ...


@dataclass(frozen=True)
class RetrievedChunk:
    """A fused retrieval candidate ready for reranking."""

    point_id: str
    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    score: float
    # None for points indexed before chunk_ordinal existed — neighbor expansion
    # skips those gracefully rather than treating a missing ordinal as an error.
    chunk_ordinal: int | None = None
    # The chunk's last page when it crosses a page break (DocumentChunk.page_end).
    page_end: int | None = None
    # When its document was uploaded (Unix seconds); None when not stamped.
    uploaded_at: float | None = None
    # The document's own date (``DocumentChunk.doc_date``).
    doc_date: float | None = None
    # An answer across workspaces: the one it was found in ("" the default).
    workspace: str | None = None
    # Its document's tags (an "archived" one orders it lower, ARCHIVED_DOCUMENT_PENALTY).
    tags: tuple[str, ...] = ()


def points_to_chunks(points: Sequence[models.ScoredPoint]) -> list[RetrievedChunk]:
    """Convert fused points to chunks, skipping any with malformed payloads.

    One legacy/malformed point (e.g. from an older schema) must not abort an entire
    answer when dozens of other candidates are fine — only raise if literally every
    candidate is unusable.
    """

    chunks: list[RetrievedChunk] = []
    for point in points:
        try:
            chunks.append(scored_point_to_chunk(point))
        except RetrievalPayloadError:
            logger.warning("Skipping retrieval candidate with malformed payload: %s", point.id)
    if points and not chunks:
        raise RetrievalPayloadError("All retrieved points are missing required payload fields.")
    return chunks


def embed_query(query: str, embedding_provider: QueryEmbeddingProvider) -> EmbeddedText:
    """Embed a single query with the configured local embedding provider.

    Prefers the provider's ``embed_query`` (query/document embedding symmetry: dense
    query instruction + BM25 query-side encoding) when available, falling back to
    ``embed_texts`` for providers/test fakes that only implement the batch path.
    """

    # Cleaned like the indexed text, so "ﬁnance" in a pasted question finds "finance".
    query = clean_text(query)
    query_embed = getattr(embedding_provider, "embed_query", None)
    if callable(query_embed):
        result = query_embed(query)
        if not isinstance(result, EmbeddedText):
            raise EmbeddingError("embed_query must return a single EmbeddedText.")
        return result

    embeddings = embedding_provider.embed_texts([query])
    if len(embeddings) != 1:
        raise EmbeddingError(f"Query embedding count mismatch: got {len(embeddings)}, expected 1.")
    return embeddings[0]


def scored_point_to_chunk(point: models.ScoredPoint) -> RetrievedChunk:
    """Convert a Qdrant scored point payload into a retrieval candidate."""

    payload = point.payload or {}
    return RetrievedChunk(
        point_id=str(point.id),
        filename=payload_string(payload, "filename"),
        page=payload_page(payload),
        section=payload_string(payload, "section"),
        chunk_id=payload_string(payload, "chunk_id"),
        text=payload_string(payload, "text"),
        score=float(point.score),
        chunk_ordinal=payload_optional_int(payload, "chunk_ordinal"),
        page_end=payload_optional_int(payload, "page_end"),
        uploaded_at=_payload_optional_float(payload, "uploaded_at"),
        doc_date=_payload_optional_float(payload, "doc_date"),
        tags=_payload_tags(payload),
    )


def _payload_tags(payload: dict[str, object]) -> tuple[str, ...]:
    """The point's tags; none for a point stored without them or with a malformed list
    (a tag never makes a candidate unusable)."""

    tags = payload.get("tags")
    if not isinstance(tags, list):
        return ()
    return tuple(tag for tag in tags if isinstance(tag, str))


def _payload_optional_float(payload: dict[str, object], key: str) -> float | None:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def payload_string(payload: dict[str, object], key: str) -> str:
    """Read a required string payload field."""

    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise RetrievalPayloadError(f"Retrieved point is missing payload field '{key}'.")
    return value


def payload_page(payload: dict[str, object]) -> int:
    """Read the required one-based page payload field."""

    value = payload.get("page")
    if not isinstance(value, int) or isinstance(value, bool):
        raise RetrievalPayloadError("Retrieved point is missing payload field 'page'.")
    return value


def payload_optional_int(payload: dict[str, object], key: str) -> int | None:
    """Read an optional integer payload field, absent on pre-upgrade points."""

    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value

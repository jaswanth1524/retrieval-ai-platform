"""How a document's chunks are sized and embedded in batches."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace

from qdrant_client import models

from api.documents import DocumentChunk
from api.embeddings import EmbeddedText
from api.ingestion import _contextual_embedding_text, _embed_all
from tests.factories import make_test_settings


class LengthEmbedder:
    """Embeds each text as [its length, 0, 0]; records each batch it was given."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        self.batches.append(list(texts))
        return [
            EmbeddedText(
                dense=[float(len(text)), 0.0, 0.0],
                sparse=models.SparseVector(indices=[len(text)], values=[1.0]),
            )
            for text in texts
        ]


def chunk(index: int, words: int) -> DocumentChunk:
    return DocumentChunk(
        filename="guide.md",
        page=1,
        section="Intro",
        chunk_id=f"c{index}",
        text=" ".join(["word"] * words),
    )


def test_ingest_embeds_shortest_first_and_keeps_each_chunks_own_vector() -> None:
    settings = make_test_settings(ingest_batch_size=2, qdrant_dense_vector_size=3)
    chunks = [chunk(0, 50), chunk(1, 3), chunk(2, 20), chunk(3, 1), chunk(4, 9)]
    embedder = LengthEmbedder()
    progress: list[tuple[int, int]] = []

    stored = _embed_all(
        chunks, settings, embedder, None, lambda done, total: progress.append((done, total))
    )

    sent = [text for batch in embedder.batches for text in batch]
    assert [len(text) for text in sent] == sorted(len(text) for text in sent)
    assert [len(batch) for batch in embedder.batches] == [2, 2, 1]
    # Each chunk's vector is the one computed from its own text, in input order.
    for position, item in enumerate(chunks):
        assert stored[position].dense[0] == len(_contextual_embedding_text(item))
    assert progress == [(2, 5), (4, 5), (5, 5)]


def test_ingest_sorting_leaves_reused_vectors_in_place() -> None:
    from api.ingestion import _StoredEmbedding

    settings = make_test_settings(ingest_batch_size=8, qdrant_dense_vector_size=3)
    chunks = [chunk(0, 40), chunk(1, 2), chunk(2, 10)]
    kept = _StoredEmbedding.of(
        EmbeddedText(dense=[-1.0, 0.0, 0.0], sparse=models.SparseVector(indices=[0], values=[1.0]))
    )
    embedder = LengthEmbedder()

    stored = _embed_all(chunks, settings, embedder, None, None, reused={1: kept})

    assert embedder.batches == [
        [_contextual_embedding_text(chunks[2]), _contextual_embedding_text(chunks[0])]
    ]
    assert stored[1].dense[0] == -1.0
    assert stored[0].dense[0] == len(_contextual_embedding_text(chunks[0]))


def test_the_ingest_service_says_how_it_sizes_chunks() -> None:
    from api.chunking import HeuristicTokenCounter
    from api.ingest_service import IngestService

    def service(counter: object) -> IngestService:
        return IngestService(None, None, make_test_settings(), counter)  # type: ignore[arg-type]

    assert service(HeuristicTokenCounter()).counter_mode == "heuristic"
    # Not loaded yet (no mode, or "unknown"): judged as if the tokenizer will load.
    assert service(SimpleNamespace(mode="unknown")).counter_mode == "hf"
    assert service(SimpleNamespace()).counter_mode == "hf"

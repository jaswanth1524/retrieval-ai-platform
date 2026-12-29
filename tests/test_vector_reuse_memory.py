"""Reading stored vectors back for reuse (ingestion._reusable_vectors): what it holds in
memory, on a long document whose vectors arrive page by page."""

from __future__ import annotations

import tracemalloc
from types import SimpleNamespace
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

from api.documents import DocumentChunk
from api.ingestion import _reusable_vectors, _StoredEmbedding, point_id_for_chunk
from api.repository import VectorRepository
from api.settings import AppSettings
from tests.factories import make_test_settings

PASSAGES = 2000
TERMS = 150


class Server(VectorRepository):
    """The repository over a server's replies: new lists of Python floats per page."""

    def __init__(self, ids: list[str], settings: AppSettings, fingerprint: str) -> None:
        super().__init__(QdrantClient(":memory:"))
        self._ids, self._size = ids, int(settings.qdrant_dense_vector_size)
        self._settings, self._fingerprint = settings, fingerprint

    def ensure_ready(self, settings: AppSettings, *, strict: bool = True) -> None:
        pass

    def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]:
        return self._ids

    def _call(self, settings: AppSettings, method: str, *args: Any, **kwargs: Any) -> Any:
        assert method == "retrieve"
        return [self.point(int(point_id[:8], 16), point_id) for point_id in kwargs["ids"]]

    def point(self, seed: int, point_id: str) -> Any:
        return SimpleNamespace(
            id=point_id,
            payload={"chunking_fingerprint": self._fingerprint},
            vector={
                self._settings.qdrant_dense_vector_name: [
                    (seed + n) % 997 / 4096 for n in range(self._size)
                ],
                self._settings.qdrant_sparse_vector_name: models.SparseVector(
                    indices=[seed + n * 7919 for n in range(TERMS)],
                    values=[(seed + n) % 89 / 7 for n in range(TERMS)],
                ),
            },
        )


def _document(fingerprint: str) -> list[DocumentChunk]:
    return [
        DocumentChunk("long.pdf", 1, "", f"c{n}", f"passage {n}", chunking_fingerprint=fingerprint)
        for n in range(PASSAGES)
    ]


def _measured(stored_as: str) -> tuple[dict[int, _StoredEmbedding], float, Server]:
    settings = make_test_settings()
    chunks = _document("now")
    server = Server([point_id_for_chunk(chunk) for chunk in chunks], settings, stored_as)
    tracemalloc.start()
    try:
        reused = _reusable_vectors(server, settings, chunks)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return reused, peak / PASSAGES / 1024, server


def test_a_long_documents_vectors_are_kept_small_as_they_arrive() -> None:
    reused, kilobytes, server = _measured("now")
    assert len(reused) == PASSAGES
    # The same values as the server sent, for the write.
    chunk = _document("now")[1234]
    point_id = point_id_for_chunk(chunk)
    sent = server.point(int(point_id[:8], 16), point_id).vector
    dense, sparse = sent.values()
    restored = reused[1234].restore()
    assert restored.dense == pytest.approx(dense, abs=1e-7)
    assert restored.sparse == sparse
    # ~26 KB a passage when every page's lists were kept until the last one was read.
    assert kilobytes < 10


def test_vectors_of_another_chunking_are_let_go_page_by_page() -> None:
    reused, kilobytes, _ = _measured("before")
    assert reused == {}
    assert kilobytes < 8

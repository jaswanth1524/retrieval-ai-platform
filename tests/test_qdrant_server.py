"""Tests that need a real Qdrant server, not the in-process ``:memory:`` client.

The in-process client is a Python reimplementation: it has no payload indexes, and its
hybrid query and sparse-vector scoring are not the server's. These run only when
``DOCRAG_TEST_QDRANT_URL`` points at a server (CI's ``qdrant`` job starts
``qdrant/qdrant:v1.20.3``, the version docker-compose pins); otherwise they skip.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator, Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

from api.corpus import bump_corpus_generation
from api.documents import DocumentChunk
from api.embeddings import EmbeddedText
from api.ingestion import ingest_chunks
from api.qdrant_schema import clear_readiness_cache
from api.repository import (
    PassageFilter,
    VectorRepository,
    _server_side_hybrid_unsupported,
    clear_hybrid_fallback_cache,
)
from api.settings import AppSettings
from tests.factories import make_test_settings

QDRANT_URL = os.environ.get("DOCRAG_TEST_QDRANT_URL", "")
# Compose runs the API with QDRANT_PREFER_GRPC=true, so every test runs over both
# transports: gRPC converts each request (the IDF modifier, set_payload's filter
# selector) through its own protobuf types.
QDRANT_GRPC_PORT = int(os.environ.get("DOCRAG_TEST_QDRANT_GRPC_PORT", "6334"))

pytestmark = pytest.mark.skipif(
    not QDRANT_URL, reason="set DOCRAG_TEST_QDRANT_URL to run against a Qdrant server"
)


class StaticEmbeddingProvider:
    def __init__(self, embeddings: list[EmbeddedText]) -> None:
        self.embeddings = embeddings

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        return self.embeddings[: len(texts)]


def embedding(dense: list[float], indices: list[int], values: list[float]) -> EmbeddedText:
    return EmbeddedText(dense=dense, sparse=models.SparseVector(indices=indices, values=values))


def chunk(chunk_id: str, text: str, filename: str = "guide.md", page: int = 1) -> DocumentChunk:
    return DocumentChunk(
        filename=filename, page=page, section="Setup", chunk_id=chunk_id, text=text
    )


@pytest.fixture(params=[False, True], ids=["rest", "grpc"])
def server(request: pytest.FixtureRequest) -> Generator[tuple[QdrantClient, AppSettings]]:
    clear_readiness_cache()
    clear_hybrid_fallback_cache()
    # A generous timeout: on a loaded machine (load average ~15) gRPC calls hit the
    # client's default deadline (DEADLINE_EXCEEDED) and passed on a re-run. The tests
    # check behaviour, not speed.
    client = QdrantClient(
        url=QDRANT_URL, prefer_grpc=request.param, grpc_port=QDRANT_GRPC_PORT, timeout=30
    )
    defaults: dict[str, Any] = {
        "qdrant_url": QDRANT_URL,
        # Unique per test: the server outlives the test and is shared by all of them.
        "qdrant_collection": f"docrag_test_{uuid.uuid4().hex}",
        "qdrant_dense_vector_size": 3,
        "embedding_model_tag": "test-embedding:v1",
        "dense_retrieval_limit": 3,
        "sparse_retrieval_limit": 3,
        "fused_top_n": 3,
    }
    settings = make_test_settings(**defaults)
    try:
        yield client, settings
    finally:
        client.delete_collection(settings.qdrant_collection)
        clear_readiness_cache()
        clear_hybrid_fallback_cache()


def seed(client: QdrantClient, settings: AppSettings) -> VectorRepository:
    repository = VectorRepository(client)
    ingest_chunks(
        repository,
        settings,
        [
            chunk("c1", "alpha exact", page=1),
            chunk("c2", "semantic only", page=2),
            chunk("c3", "alpha paraphrase", filename="notes.md", page=1),
        ],
        StaticEmbeddingProvider(
            [
                embedding([1.0, 0.0, 0.0], [10], [1.0]),
                embedding([0.0, 1.0, 0.0], [20], [1.0]),
                embedding([0.8, 0.1, 0.0], [10, 20], [0.8, 0.1]),
            ]
        ),
    )
    return repository


def test_the_server_runs_the_hybrid_query_itself(server: tuple[QdrantClient, AppSettings]) -> None:
    client, settings = server
    repository = seed(client, settings)

    points = repository.hybrid_search(settings, embedding([1.0, 0.0, 0.0], [10], [1.0]))

    # No fallback to application-side fusion was needed.
    assert client not in _server_side_hybrid_unsupported
    assert [point.payload["chunk_id"] for point in points if point.payload][:2] == ["c1", "c3"]


def test_filename_scope_and_metadata_use_the_servers_payload_index(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)

    scoped = repository.hybrid_search(
        settings, embedding([1.0, 0.0, 0.0], [10], [1.0]), filenames=["notes.md"]
    )
    metadata = repository.filename_metadata(settings)
    repository.delete_by_ids(settings, repository.point_ids_for_filename(settings, "guide.md"))

    assert {point.payload["filename"] for point in scoped if point.payload} == {"notes.md"}
    assert {name: meta.chunk_count for name, meta in metadata.items()} == {
        "guide.md": 2,
        "notes.md": 1,
    }
    # As DELETE /documents does: the listing is cached until the corpus changes, and
    # a change that names its document re-reads just that one (a MatchAny scroll).
    bump_corpus_generation(["guide.md"])
    assert sorted(repository.filename_metadata(settings)) == ["notes.md"]
    bump_corpus_generation()
    assert sorted(repository.filename_metadata(settings)) == ["notes.md"]


def test_bm25_ranks_a_rare_term_above_a_common_one_after_migration(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    """A collection from before the IDF modifier: term 1 ("the") is in every document,
    term 2 ("zebra") in one. Frequency alone ranks the document with the most "the"s
    first; with IDF, the one containing the rare query term wins."""

    client, settings = server
    client.create_collection(
        collection_name=settings.qdrant_collection,
        vectors_config={
            settings.qdrant_dense_vector_name: models.VectorParams(
                size=3, distance=models.Distance.COSINE
            )
        },
        sparse_vectors_config={settings.qdrant_sparse_vector_name: models.SparseVectorParams()},
        metadata={
            "embedding_model_tag": settings.embedding_model_tag,
            "sparse_embedding_model": settings.sparse_embedding_model,
        },
    )
    sparse_docs = {1: ([1], [3.0]), 2: ([1, 2], [1.0, 1.0]), 3: ([1], [2.0])}
    client.upsert(
        settings.qdrant_collection,
        [
            models.PointStruct(
                id=point_id,
                vector={
                    settings.qdrant_dense_vector_name: [1.0, 0.0, 0.0],
                    settings.qdrant_sparse_vector_name: models.SparseVector(
                        indices=indices, values=values
                    ),
                },
            )
            for point_id, (indices, values) in sparse_docs.items()
        ],
        wait=True,
    )
    query = models.SparseVector(indices=[1, 2], values=[1.0, 1.0])

    def sparse_ranking() -> list[int | str]:
        return [
            point.id
            for point in client.query_points(
                settings.qdrant_collection, query=query, using=settings.qdrant_sparse_vector_name
            ).points
        ]

    assert sparse_ranking()[0] == 1
    VectorRepository(client).ensure_ready(settings)
    assert sparse_ranking()[0] == 2
    # Read back as migrated on the next cold start, not re-migrated every time.
    sparse = client.get_collection(settings.qdrant_collection).config.params.sparse_vectors
    assert sparse is not None
    assert sparse[settings.qdrant_sparse_vector_name].modifier == models.Modifier.IDF
    clear_readiness_cache()
    VectorRepository(client).ensure_ready(settings)
    assert sparse_ranking()[0] == 2


def test_tags_are_set_in_place_and_scope_the_hybrid_query(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)

    repository.set_tags(settings, "notes.md", ["legal"])
    scoped = repository.hybrid_search(
        settings, embedding([1.0, 0.0, 0.0], [10], [1.0]), tags=["legal"]
    )

    assert {point.payload["filename"] for point in scoped if point.payload} == {"notes.md"}
    assert repository.carried_details(settings, "notes.md").tags == ("legal",)
    assert repository.filename_metadata(settings)["notes.md"].tags == ("legal",)
    assert "tags" in (client.get_collection(settings.qdrant_collection).payload_schema or {})


def test_a_collection_deleted_out_of_band_is_recreated(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)
    client.delete_collection(settings.qdrant_collection)

    assert repository.filename_metadata(settings) == {}
    client.delete_collection(settings.qdrant_collection)
    assert repository.hybrid_search(settings, embedding([1.0, 0.0, 0.0], [10], [1.0])) == []
    assert client.collection_exists(settings.qdrant_collection)


def test_a_document_is_paged_by_ordinal_range(server: tuple[QdrantClient, AppSettings]) -> None:
    client, settings = server
    repository = VectorRepository(client)
    ingest_chunks(
        repository,
        settings,
        [
            DocumentChunk(
                filename="long.md", page=1, section="S", chunk_id=f"k{i}", text=f"t{i}", ordinal=i
            )
            for i in range(1, 7)
        ],
        StaticEmbeddingProvider([embedding([1.0, 0.0, 0.0], [10], [1.0])] * 6),
    )

    assert repository.chunk_count_for_filename(settings, "long.md") == 6
    assert repository.chunk_ordinal_of(settings, "long.md", "k4") == 4
    assert repository.chunk_ordinal_of(settings, "long.md", "nope") is None
    page = repository.chunks_in_ordinal_range(settings, "long.md", 3, 5)
    assert [payload["chunk_id"] for payload in page] == ["k3", "k4", "k5"]


def test_stored_tags_come_from_the_tags_facet_on_the_server(
    server: tuple[QdrantClient, AppSettings], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The facet needs the server's keyword index; without it (or with values coming
    back as anything but strings) stored_tags would quietly fall back to the scan."""

    from api.repository import clear_metadata_cache

    client, settings = server
    repository = seed(client, settings)
    repository.set_tags(settings, "notes.md", ["Legal", "q3"])
    repository.set_tags(settings, "guide.md", ["legal"])
    clear_metadata_cache()

    def no_scan(settings: AppSettings) -> object:
        raise AssertionError("the facet answered; no scan expected")

    monkeypatch.setattr(repository, "_scan_filename_metadata", no_scan)
    assert repository.stored_tags(settings) == {"Legal", "legal", "q3"}
    clear_metadata_cache()


def test_the_manual_fusion_fallback_sends_both_legs_in_one_batch(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)

    points = repository._manual_hybrid_query(
        settings, embedding([1.0, 0.0, 0.0], [10], [1.0]), None
    )

    assert [point.payload["chunk_id"] for point in points if point.payload][:2] == ["c1", "c3"]
    assert all(
        set(point.payload or {})
        <= {"filename", "page", "section", "chunk_id", "text", "chunk_ordinal"}
        for point in points
    )
    assert {"filename", "page", "section", "chunk_id", "text"} <= set(points[0].payload or {})


def test_scalar_quantization_is_applied_in_place_and_searches_rescore(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)
    assert client.get_collection(settings.qdrant_collection).config.quantization_config is None

    quantized = settings.model_copy(update={"qdrant_quantization": "scalar"})
    clear_readiness_cache()
    repository.ensure_ready(quantized)
    config = client.get_collection(settings.qdrant_collection).config.quantization_config
    assert config is not None
    points = repository.hybrid_search(quantized, embedding([1.0, 0.0, 0.0], [10], [1.0]))
    assert [point.payload["chunk_id"] for point in points if point.payload][:2] == ["c1", "c3"]
    dense = repository.search_leg(quantized, embedding([1.0, 0.0, 0.0], [10], [1.0]), "dense")
    assert dense and dense[0].payload and dense[0].payload["chunk_id"] == "c1"

    clear_readiness_cache()
    repository.ensure_ready(settings)  # back to "none": removed in place
    assert client.get_collection(settings.qdrant_collection).config.quantization_config is None


def test_dense_vectors_move_to_disk_in_place_and_search_the_same(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    client, settings = server
    repository = seed(client, settings)
    query = embedding([1.0, 0.0, 0.0], [10], [1.0])
    before = [
        point.payload["chunk_id"]
        for point in repository.hybrid_search(settings, query)
        if point.payload
    ]

    def on_disk() -> bool | None:
        vectors = client.get_collection(settings.qdrant_collection).config.params.vectors
        assert isinstance(vectors, dict)
        return vectors[settings.qdrant_dense_vector_name].on_disk

    assert not on_disk()
    moved = settings.model_copy(update={"qdrant_vectors_on_disk": True})
    clear_readiness_cache()
    repository.ensure_ready(moved)
    assert on_disk() is True
    after = [
        point.payload["chunk_id"]
        for point in repository.hybrid_search(moved, query)
        if point.payload
    ]
    assert after == before

    clear_readiness_cache()
    repository.ensure_ready(settings)  # back in memory, in place
    assert not on_disk()


def test_a_reingest_reuses_the_original_vectors_even_from_a_quantized_collection(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    """Scalar quantization keeps an int8 copy for search; ``retrieve`` must still hand
    back the original float vectors, or a re-index would write the lossy ones."""

    client, settings = server
    quantized = settings.model_copy(update={"qdrant_quantization": "scalar"})
    repository = VectorRepository(client)
    chunks = [chunk("c1", "alpha exact", page=1), chunk("c2", "semantic only", page=2)]
    vectors = [
        embedding([0.6, 0.8, 0.0], [10, 30], [1.0, 0.25]),
        embedding([0.0, 0.6, 0.8], [20], [0.5]),
    ]
    ingest_chunks(repository, quantized, chunks, StaticEmbeddingProvider(vectors))

    class Refusing:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            raise AssertionError("nothing changed, so nothing is embedded")

    ingest_chunks(repository, quantized, chunks, Refusing())

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection, with_payload=True, with_vectors=True
    )
    stored = {record.payload["chunk_id"]: record.vector for record in records if record.payload}
    assert stored["c1"][settings.qdrant_dense_vector_name] == pytest.approx([0.6, 0.8, 0.0])
    sparse = stored["c1"][settings.qdrant_sparse_vector_name]
    assert list(sparse.indices) == [10, 30] and list(sparse.values) == pytest.approx([1.0, 0.25])


def test_pages_upload_dates_and_left_out_passages_filter_on_the_server(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    """The page_end and uploaded_at indexes exist, and the narrowing is a valid server
    filter on both transports (a nested should inside must)."""

    from dataclasses import replace

    from api.repository import PassageFilter

    client, settings = server
    repository = VectorRepository(client)
    chunks = [
        replace(chunk("c1", "alpha one", page=1), uploaded_at=100.0),
        replace(chunk("c2", "alpha two", page=2), page_end=3, uploaded_at=200.0),
        replace(chunk("c3", "alpha three", page=4), uploaded_at=300.0),
    ]
    ingest_chunks(
        repository,
        settings,
        chunks,
        StaticEmbeddingProvider([embedding([1.0, 0.0, 0.0], [10], [1.0])] * 3),
    )
    query = embedding([1.0, 0.0, 0.0], [10], [1.0])

    def found(narrow: PassageFilter) -> set[str]:
        points = repository.hybrid_search(settings, query, narrow=narrow)
        return {str(point.payload["chunk_id"]) for point in points if point.payload}

    assert found(PassageFilter(page_min=3, page_max=3)) == {"c2"}
    assert found(PassageFilter(uploaded_after=150.0, uploaded_before=250.0)) == {"c2"}
    assert found(PassageFilter(exclude_chunk_ids=("c1",))) == {"c2", "c3"}
    schema = client.get_collection(settings.qdrant_collection).payload_schema or {}
    assert {"page_end", "uploaded_at"} <= set(schema)


def test_a_passages_own_vectors_are_read_back_to_search_from(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    """``seed_passage`` reads both named vectors on both transports (a sparse vector
    comes back as a SparseVector over gRPC as well as REST)."""

    client, settings = server
    repository = VectorRepository(client)
    chunks = [chunk("c1", "alpha one"), chunk("c2", "alpha two")]
    ingest_chunks(
        repository,
        settings,
        chunks,
        StaticEmbeddingProvider(
            [embedding([1.0, 0.0, 0.0], [10], [1.0]), embedding([0.9, 0.1, 0.0], [10], [0.5])]
        ),
    )

    seed = repository.seed_passage(settings, "c1")

    assert seed is not None and seed.text == "alpha one"
    assert list(seed.embedding.sparse.indices) == [10]
    assert len(seed.embedding.dense) == 3
    points = repository.hybrid_search(settings, seed.embedding)
    assert {str(point.payload["chunk_id"]) for point in points if point.payload} == {"c1", "c2"}
    assert repository.seed_passage(settings, "missing") is None


def test_document_dates_filter_on_an_index_added_to_an_existing_collection(
    server: tuple[QdrantClient, AppSettings],
) -> None:
    from dataclasses import replace

    from api.repository import PassageFilter

    client, settings = server
    repository = VectorRepository(client)
    chunks = [
        replace(chunk("old", "alpha old", filename="old.pdf"), doc_date=1_000_000_000.0),
        replace(chunk("new", "alpha new", filename="new.pdf"), doc_date=1_700_000_000.0),
        chunk("none", "alpha undated", filename="notes.md"),
    ]
    ingest_chunks(
        repository,
        settings,
        chunks,
        StaticEmbeddingProvider([embedding([1.0, 0.0, 0.0], [10], [1.0])] * 3),
    )
    # As a collection from before the date was read: no index for it.
    client.delete_payload_index(settings.qdrant_collection, "doc_date", wait=True)
    assert "doc_date" not in client.get_collection(settings.qdrant_collection).payload_schema
    clear_readiness_cache()
    repository.ensure_ready(settings)
    assert "doc_date" in client.get_collection(settings.qdrant_collection).payload_schema

    def found(**narrow: float) -> set[str]:
        points = repository.hybrid_search(
            settings,
            embedding([1.0, 0.0, 0.0], [10], [1.0]),
            narrow=PassageFilter(**narrow),  # type: ignore[arg-type]
        )
        return {str(point.payload["chunk_id"]) for point in points if point.payload}

    assert found(doc_date_after=1_500_000_000.0) == {"new"}
    assert found(doc_date_before=1_500_000_000.0) == {"old"}

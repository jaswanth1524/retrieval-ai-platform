from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from qdrant_client import QdrantClient, models

from api.documents import DocumentChunk, EmptyDocumentError
from api.embeddings import EmbeddedText, EmbeddingError
from api.ingestion import (
    IngestionError,
    _filename_locks,
    filename_write_lock,
    ingest_chunks,
    point_id_for_chunk,
)
from api.qdrant_schema import CollectionSchemaError
from api.repository import VectorRepository
from api.settings import AppSettings
from tests.factories import in_memory_qdrant, make_test_settings


class FakeEmbeddingProvider:
    def __init__(self, embeddings: list[EmbeddedText]) -> None:
        self.embeddings = embeddings
        self.seen_texts: list[str] = []

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        self.seen_texts = list(texts)
        return self.embeddings


def make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        **in_memory_qdrant("ingest_documents"),
    }
    defaults.update(overrides)
    return make_test_settings(**defaults)


def make_chunk(
    *,
    filename: str = "guide.md",
    page: int = 1,
    section: str = "Intro",
    chunk_id: str = "chunk-a",
    text: str = "alpha beta",
) -> DocumentChunk:
    return DocumentChunk(
        filename=filename,
        page=page,
        section=section,
        chunk_id=chunk_id,
        text=text,
    )


def make_embedding(value: float = 0.1) -> EmbeddedText:
    return EmbeddedText(
        dense=[value, value + 0.1, value + 0.2],
        sparse=models.SparseVector(indices=[1, 3], values=[0.7, 0.2]),
    )


def test_point_id_for_chunk_is_stable_valid_uuid() -> None:
    chunk = make_chunk()

    point_id = point_id_for_chunk(chunk)

    assert point_id == point_id_for_chunk(chunk)
    assert str(UUID(point_id)) == point_id


def test_ingest_chunks_upserts_named_vectors_and_payload() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    chunk = make_chunk(page=3, section="Setup", text="run docker compose")
    provider = FakeEmbeddingProvider([make_embedding()])

    result = ingest_chunks(repository, settings, [chunk], provider)

    assert result.points_count == 1
    # Embedded text is filename/section-prefixed (contextual retrieval) even though
    # the stored payload keeps the raw chunk text (asserted below).
    assert provider.seen_texts == ["guide.md › Setup\nrun docker compose"]
    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=True,
    )
    assert len(records) == 1
    record = records[0]
    assert record.id == point_id_for_chunk(chunk)
    assert record.payload == {
        "filename": "guide.md",
        "page": 3,
        "section": "Setup",
        "chunk_id": "chunk-a",
        "text": "run docker compose",
        "chunk_ordinal": 1,
    }
    assert isinstance(record.vector, dict)
    assert set(record.vector) == {"dense", "sparse"}
    assert isinstance(record.vector["sparse"], models.SparseVector)


def test_ingest_chunks_replaces_prior_points_for_same_filename() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    original = make_chunk(chunk_id="old", text="original text")
    ingest_chunks(repository, settings, [original], FakeEmbeddingProvider([make_embedding()]))

    # An edited re-upload of the same file yields a new chunk_id (new point id) — the
    # old point must end up deleted as stale, not left behind alongside the new one.
    edited = make_chunk(chunk_id="new", text="edited text")
    ingest_chunks(repository, settings, [edited], FakeEmbeddingProvider([make_embedding(0.2)]))

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=False,
    )
    assert len(records) == 1
    assert records[0].payload is not None
    assert records[0].payload["chunk_id"] == "new"


def test_ingest_chunks_keeps_matching_point_when_chunk_is_unchanged() -> None:
    """A chunk whose id/text is unchanged across re-ingests must NOT be treated as
    stale and deleted — only ids absent from the new upsert should be removed."""

    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    unchanged = make_chunk(chunk_id="stable", text="same text")
    ingest_chunks(repository, settings, [unchanged], FakeEmbeddingProvider([make_embedding()]))

    new_chunk = make_chunk(chunk_id="added", text="new text")
    second = FakeEmbeddingProvider([make_embedding(0.2)])
    ingest_chunks(repository, settings, [unchanged, new_chunk], second)

    # Only the new chunk was embedded; the unchanged one kept its stored vectors.
    assert len(second.seen_texts) == 1 and "new text" in second.seen_texts[0]

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=False,
    )
    chunk_ids = {record.payload["chunk_id"] for record in records if record.payload}
    assert chunk_ids == {"stable", "added"}


def test_ingest_chunks_validates_before_embedding() -> None:
    class RefusingRepository:
        def ensure_ready(self, settings: AppSettings) -> None:
            raise CollectionSchemaError("refused")

        def upsert(self, settings: AppSettings, points: object) -> None:
            raise AssertionError("upsert must not run when ensure_ready refuses")

        def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]:
            raise AssertionError("lookup must not run when ensure_ready refuses")

        def delete_by_ids(self, settings: AppSettings, point_ids: object) -> None:
            raise AssertionError("delete must not run when ensure_ready refuses")

    class FailingEmbeddingProvider:
        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            raise AssertionError("embedding must not run when ensure_ready refuses")

    settings = make_settings()

    with pytest.raises(CollectionSchemaError, match="refused"):
        ingest_chunks(RefusingRepository(), settings, [make_chunk()], FailingEmbeddingProvider())


def test_ingest_chunks_rejects_empty_input() -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    provider = FakeEmbeddingProvider([])

    with pytest.raises(EmptyDocumentError):
        ingest_chunks(repository, settings, [], provider)


def test_ingest_chunks_rejects_embedding_count_mismatch() -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    provider = FakeEmbeddingProvider([])

    with pytest.raises(EmbeddingError, match="count mismatch"):
        ingest_chunks(repository, settings, [make_chunk()], provider)


def test_ingest_chunks_upsert_failure_leaves_previous_version_intact() -> None:
    """Points upsert first, stale cleanup happens after — so an upsert failure must
    leave whatever was previously indexed fully intact and queryable, not wipe it."""

    class FailsToUpsert:
        def __init__(self, inner: VectorRepository) -> None:
            self._inner = inner

        def ensure_ready(self, settings: AppSettings) -> None:
            self._inner.ensure_ready(settings)

        def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]:
            return self._inner.point_ids_for_filename(settings, filename)

        def upsert(self, settings: AppSettings, points: object) -> None:
            raise ConnectionError("connection refused")

        def delete_by_ids(self, settings: AppSettings, point_ids: object) -> None:
            raise AssertionError("delete must not run when upsert fails")

    settings = make_settings()
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    original = make_chunk(chunk_id="old", text="original text")
    ingest_chunks(inner, settings, [original], FakeEmbeddingProvider([make_embedding()]))

    failing_repository = FailsToUpsert(inner)
    provider = FakeEmbeddingProvider([make_embedding(0.2)])
    edited = make_chunk(chunk_id="new", text="edited text")

    with pytest.raises(IngestionError, match="previous version remains indexed"):
        ingest_chunks(failing_repository, settings, [edited], provider)

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=False,
    )
    assert len(records) == 1
    assert records[0].payload is not None
    assert records[0].payload["chunk_id"] == "old"


def test_ingest_chunks_wraps_stale_cleanup_failure_distinctly() -> None:
    """A failure deleting stale points is milder than an upsert failure — the new
    content is already indexed — so it gets its own distinct error message."""

    class FailsToDeleteStale:
        def __init__(self, inner: VectorRepository) -> None:
            self._inner = inner

        def ensure_ready(self, settings: AppSettings) -> None:
            self._inner.ensure_ready(settings)

        def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]:
            return self._inner.point_ids_for_filename(settings, filename)

        def upsert(self, settings: AppSettings, points: object) -> None:
            self._inner.upsert(settings, points)  # type: ignore[arg-type]

        def delete_by_ids(self, settings: AppSettings, point_ids: object) -> None:
            raise ConnectionError("connection refused")

    settings = make_settings()
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    original = make_chunk(chunk_id="old", text="original text")
    ingest_chunks(inner, settings, [original], FakeEmbeddingProvider([make_embedding()]))

    failing_repository = FailsToDeleteStale(inner)
    provider = FakeEmbeddingProvider([make_embedding(0.2)])
    edited = make_chunk(chunk_id="new", text="edited text")

    indexed_hook_calls: list[str] = []
    with pytest.raises(IngestionError, match="failed to remove"):
        ingest_chunks(
            failing_repository,
            settings,
            [edited],
            provider,
            on_indexed=lambda: indexed_hook_calls.append("indexed"),
        )
    # The new version is live, so its on_indexed hook (which stores the original bytes)
    # must still have run — skipping it kept /original serving the previous version.
    assert indexed_hook_calls == ["indexed"]

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=False,
    )
    chunk_ids = {record.payload["chunk_id"] for record in records if record.payload}
    # The new content IS indexed despite the error — only the stale "old" point
    # failed to clean up, proving this failure mode is milder than an upsert failure.
    assert chunk_ids == {"old", "new"}


def test_ingest_chunks_serializes_concurrent_ingests_of_the_same_filename() -> None:
    """Two concurrent re-ingests of the same filename must never race: without a
    per-filename lock, thread B's stale-point snapshot could run while thread A is
    mid-upsert (already having written its new points but not yet deleted the old
    ones) — B would then see A's freshly written points as part of the "old" state
    and delete them once B finishes, silently destroying A's version. The lock in
    ingest_chunks must force B to wait until A's entire snapshot-upsert-delete span
    completes before B's own snapshot runs.
    """

    settings = make_settings()
    client = QdrantClient(":memory:")
    inner = VectorRepository(client)
    baseline = make_chunk(chunk_id="v0", text="baseline text")
    ingest_chunks(inner, settings, [baseline], FakeEmbeddingProvider([make_embedding()]))

    timeline: list[tuple[str, float]] = []
    timeline_lock = threading.Lock()

    def record(event: str) -> None:
        with timeline_lock:
            timeline.append((event, time.monotonic()))

    class DelayingRepository:
        """Wraps the real repository. Thread A sleeps mid-upsert, still holding the
        filename lock — the exact window the (unfixed) race would exploit, since a
        concurrent thread's stale-point snapshot running in that window would see A's
        freshly written points as part of the "old" state and delete them once it
        finishes. Thread B has no artificial delay: it just tries to ingest normally,
        immediately, so its snapshot lands inside A's window unless the lock blocks it.
        """

        def __init__(self, inner: VectorRepository, *, is_a: bool) -> None:
            self._inner = inner
            self._is_a = is_a

        def ensure_ready(self, settings: AppSettings) -> None:
            self._inner.ensure_ready(settings)

        def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]:
            record("a_snapshot" if self._is_a else "b_snapshot")
            return self._inner.point_ids_for_filename(settings, filename)

        def upsert(self, settings: AppSettings, points: Sequence[models.PointStruct]) -> None:
            self._inner.upsert(settings, points)
            if self._is_a:
                record("a_upserted")
                a_holds_the_lock.set()
                time.sleep(0.2)

        def delete_by_ids(self, settings: AppSettings, point_ids: Sequence[str]) -> None:
            record("a_deleted" if self._is_a else "b_deleted")
            self._inner.delete_by_ids(settings, point_ids)

    a_holds_the_lock = threading.Event()
    repo_a = DelayingRepository(inner, is_a=True)
    repo_b = DelayingRepository(inner, is_a=False)

    chunk_a = make_chunk(chunk_id="a", text="version a")
    chunk_b = make_chunk(chunk_id="b", text="version b")

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(
            ingest_chunks, repo_a, settings, [chunk_a], FakeEmbeddingProvider([make_embedding(0.1)])
        )
        # Start B only once A is inside its post-upsert window (still holding the lock),
        # so B really contends for it — otherwise B could win the race for the lock
        # instead of A, which would still pass but wouldn't exercise the window.
        assert a_holds_the_lock.wait(timeout=5.0)
        future_b = pool.submit(
            ingest_chunks, repo_b, settings, [chunk_b], FakeEmbeddingProvider([make_embedding(0.2)])
        )
        future_a.result(timeout=5.0)
        future_b.result(timeout=5.0)

    # The lock forces B's snapshot to run only after A's delete has completed —
    # if it ran any earlier (inside A's sleep above), B's snapshot would have
    # observed A's chunk as "stale" (B's own upload doesn't know about it) and
    # deleted it out from under A once B finished.
    order = [event for event, _ in sorted(timeline, key=lambda item: item[1])]
    assert order.index("a_deleted") < order.index("b_snapshot")

    records, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        with_payload=True,
        with_vectors=False,
    )
    chunk_ids = {record.payload["chunk_id"] for record in records if record.payload}
    # Whichever ingest ran second (B, per the forced ordering above) fully replaces
    # the first — never both, never neither, and never the stale baseline.
    assert chunk_ids == {"b"}


def test_filename_write_lock_registry_evicts_idle_entries() -> None:
    """The lock registry must not accumulate one Lock per filename ever seen.

    Uploads and deletes are client-driven, so the set of filenames a long-running
    process touches is unbounded; a registry that only ever inserted would grow with it
    forever. Entries are reference-counted and dropped when the last holder releases, so
    the registry tracks in-flight work rather than history.
    """

    before = set(_filename_locks)

    with filename_write_lock("ephemeral.txt"):
        assert "ephemeral.txt" in _filename_locks
    assert "ephemeral.txt" not in _filename_locks

    # A second, concurrent holder must keep the entry alive: evicting on the first
    # release would hand the next arrival a different Lock than the one still held,
    # silently letting two threads into the same filename's critical section.
    entered = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with filename_write_lock("shared.txt"):
            entered.set()
            release.wait(timeout=10)

    worker = threading.Thread(target=hold, daemon=True)
    worker.start()
    assert entered.wait(timeout=10)
    held_entry = _filename_locks["shared.txt"]
    release.set()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert "shared.txt" not in _filename_locks
    assert held_entry.users == 0

    assert set(_filename_locks) == before


def test_a_dense_vector_size_other_than_the_setting_names_the_setting() -> None:
    """Qdrant rejected the upsert instead, reported as "retry the upload" — advice no
    retry could ever follow."""

    settings = make_settings(qdrant_dense_vector_size=4)
    repository = VectorRepository(QdrantClient(":memory:"))

    with pytest.raises(CollectionSchemaError, match="QDRANT_DENSE_VECTOR_SIZE=3"):
        ingest_chunks(
            repository, settings, [make_chunk()], FakeEmbeddingProvider([make_embedding()])
        )

    assert repository.point_ids_for_filename(settings, "guide.md") == []


def test_vectors_held_for_the_write_round_trip_exactly() -> None:
    """Held as float32 until the locked write; the model's float32 values survive."""

    import numpy as np

    settings = make_settings()
    client = QdrantClient(":memory:")
    dense = [float(np.float32(v)) for v in (0.1234567, -0.9876543, 0.5)]
    embedding = EmbeddedText(dense=dense, sparse=models.SparseVector(indices=[1], values=[0.5]))

    ingest_chunks(
        VectorRepository(client), settings, [make_chunk()], FakeEmbeddingProvider([embedding])
    )

    (point,) = client.retrieve(
        settings.qdrant_collection, [point_id_for_chunk(make_chunk())], with_vectors=True
    )
    assert isinstance(point.vector, dict)
    stored = point.vector[settings.qdrant_dense_vector_name]
    # Qdrant's in-memory cosine store normalizes; compare directions.
    expected = np.asarray(dense) / np.linalg.norm(dense)
    assert np.allclose(stored, expected, atol=1e-6)


def test_ingest_chunks_upserts_in_batches_independent_of_the_embedding_batch() -> None:
    """Embedding stays in small batches for progress; the write goes in bigger ones,
    so the filename lock is held through fewer Qdrant round trips."""

    settings = make_settings(ingest_batch_size=2, ingest_upsert_batch_size=5)
    repository = VectorRepository(QdrantClient(":memory:"))
    upserts: list[int] = []
    upsert = repository.upsert

    def counting_upsert(settings: AppSettings, points: Sequence[models.PointStruct]) -> None:
        upserts.append(len(points))
        upsert(settings, list(points))

    repository.upsert = counting_upsert  # type: ignore[method-assign]
    chunks = [make_chunk(chunk_id=f"c{index}", text=f"text {index}") for index in range(7)]

    class BatchEmbeddings:
        def __init__(self) -> None:
            self.calls: list[int] = []

        def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
            self.calls.append(len(texts))
            return [make_embedding() for _ in texts]

    embeddings = BatchEmbeddings()
    ingest_chunks(repository, settings, chunks, embeddings)

    assert embeddings.calls == [2, 2, 2, 1]
    assert upserts == [5, 2]
    assert len(repository.point_ids_for_filename(settings, "guide.md")) == 7


def test_ingest_chunks_records_embed_and_write_stage_times() -> None:
    from prometheus_client import REGISTRY

    def observations(stage: str) -> float:
        value = REGISTRY.get_sample_value("docrag_ingest_stage_seconds_count", {"stage": stage})
        return value or 0.0

    before = {stage: observations(stage) for stage in ("embed", "write")}
    ingest_chunks(
        VectorRepository(QdrantClient(":memory:")),
        make_settings(),
        [make_chunk()],
        FakeEmbeddingProvider([make_embedding()]),
    )

    assert {stage: observations(stage) - before[stage] for stage in before} == {
        "embed": 1,
        "write": 1,
    }


def test_held_vectors_round_trip_exactly() -> None:
    import numpy as np

    from api.ingestion import _StoredEmbedding

    original = EmbeddedText(
        dense=[0.1, -2.5, 3.0],
        sparse=models.SparseVector(
            indices=[7, 2**31 + 5, 3], values=[0.1, 1e-12, 2.718281828459045]
        ),
    )

    restored = _StoredEmbedding.of(original).restore()

    assert restored.sparse.indices == original.sparse.indices
    assert restored.sparse.values == original.sparse.values
    assert all(type(value) is float for value in restored.sparse.values)
    assert all(type(index) is int for index in restored.sparse.indices)
    # Dense: float32, as the model produced it.
    assert restored.dense == np.asarray(original.dense, dtype=np.float32).tolist()


class RecordingEmbeddingProvider:
    """Embeds every text it is given (one vector each), remembering them."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        self.texts.extend(texts)
        return [make_embedding(0.1 + 0.01 * len(self.texts)) for _ in texts]


def _stored_vectors(client: QdrantClient, settings: AppSettings) -> dict[str, Any]:
    records, _ = client.scroll(
        collection_name=settings.qdrant_collection, with_payload=True, with_vectors=True, limit=100
    )
    return {record.payload["chunk_id"]: record.vector for record in records if record.payload}


def _same_vectors(new: dict[str, Any], old: dict[str, Any]) -> bool:
    """To the last digit but one: the in-memory Qdrant normalizes a vector written back to
    it once more, which a server doesn't (the same bits after six rounds)."""

    return new.keys() == old.keys() and all(
        new[key]["dense"] == pytest.approx(old[key]["dense"], abs=1e-6)
        and new[key]["sparse"] == old[key]["sparse"]
        for key in new
    )


def test_a_reingest_embeds_only_the_chunks_that_changed() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    chunks = [
        make_chunk(chunk_id="a", text="first passage", page=1),
        make_chunk(chunk_id="b", text="second passage", page=2),
        make_chunk(chunk_id="c", text="third passage", page=3),
    ]
    ingest_chunks(repository, settings, chunks, RecordingEmbeddingProvider())
    before = _stored_vectors(client, settings)

    unchanged = RecordingEmbeddingProvider()
    progress: list[tuple[int, int]] = []
    ingest_chunks(
        repository, settings, chunks, unchanged, on_progress=lambda *p: progress.append(p)
    )
    assert unchanged.texts == []
    assert progress == [(3, 3)]
    assert _same_vectors(_stored_vectors(client, settings), before)

    edited = [
        chunks[0],
        make_chunk(chunk_id="b2", text="second passage, edited", page=2),
        chunks[2],
    ]
    changed = RecordingEmbeddingProvider()
    ingest_chunks(repository, settings, edited, changed, on_progress=lambda *p: progress.append(p))
    assert len(changed.texts) == 1 and "edited" in changed.texts[0]
    after = _stored_vectors(client, settings)
    assert set(after) == {"a", "b2", "c"}
    assert _same_vectors(
        {key: after[key] for key in ("a", "c")}, {key: before[key] for key in ("a", "c")}
    )
    assert progress[-1] == (3, 3)


def test_vectors_are_not_reused_across_a_chunking_change_or_when_turned_off() -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    chunk = replace(make_chunk(chunk_id="a", text="first passage"), chunking_fingerprint="old")
    ingest_chunks(repository, settings, [chunk], RecordingEmbeddingProvider())

    refingerprinted = RecordingEmbeddingProvider()
    ingest_chunks(
        repository, settings, [replace(chunk, chunking_fingerprint="new")], refingerprinted
    )
    assert len(refingerprinted.texts) == 1

    off = RecordingEmbeddingProvider()
    ingest_chunks(
        repository,
        make_settings(ingest_reuse_vectors=False),
        [replace(chunk, chunking_fingerprint="new")],
        off,
    )
    assert len(off.texts) == 1


def test_reused_vectors_keep_the_new_payload() -> None:
    """Only the embedding is skipped: every point is still written with this upload's
    payload (upload time, tags, hash)."""

    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    chunk = make_chunk(chunk_id="a", text="first passage")
    ingest_chunks(
        repository, settings, [replace(chunk, uploaded_at=1.0)], RecordingEmbeddingProvider()
    )

    ingest_chunks(
        repository,
        settings,
        [replace(chunk, uploaded_at=2.0, tags=("finance",), content_sha256="abc")],
        RecordingEmbeddingProvider(),
    )

    records, _ = client.scroll(collection_name=settings.qdrant_collection, with_payload=True)
    (payload,) = [record.payload for record in records]
    assert payload is not None
    assert payload["uploaded_at"] == 2.0
    assert payload["tags"] == ["finance"]
    assert payload["content_sha256"] == "abc"

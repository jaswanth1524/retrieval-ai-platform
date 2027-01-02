"""Chunk embedding and point construction for ingested documents."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from threading import Lock
from typing import Literal, Protocol, cast
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import numpy.typing as npt
from qdrant_client import models

from api.documents import CarriedDetails, DocumentChunk, EmptyDocumentError, contextual_text
from api.embeddings import EmbeddedText, EmbeddingError
from api.metrics import ingest_stage_seconds, ingest_vectors_reused_total
from api.qdrant_schema import check_dense_dimension
from api.settings import AppSettings
from api.workspaces import document_key

logger = logging.getLogger(__name__)


class IngestionError(RuntimeError):
    """Raised when indexing or stale-chunk cleanup fails during ingestion.

    Points use deterministic IDs derived from filename/page/section/chunk_id (see
    ``point_id_for_chunk``), so re-ingesting an edited chunk overwrites its prior
    version in place on upsert. ``ingest_chunks`` upserts the new points *first*, then
    deletes only the point IDs that are now stale (the filename's previously indexed
    IDs minus the new ones) — so an upsert failure leaves the previous version of the
    document fully intact and queryable, rather than leaving it un-indexed. A failure
    during the stale-cleanup step is milder still: the new content is already correctly
    indexed, only a few now-orphaned old chunks remain until the next re-ingest retries
    the cleanup.
    """


class IngestRefusedError(IngestionError):
    """Not a fault: the job was right not to write (a newer upload or a delete came
    first, the document changed while it was fetched). Still a failed job, but no
    one is notified of it (``ingest_failed``)."""


class EmbeddingProvider(Protocol):
    """Embedding provider surface used by ingestion."""

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]: ...


class WriteRepository(Protocol):
    """Vector-store surface ingestion needs: index chunks, clean up stale ones."""

    def ensure_ready(self, settings: AppSettings) -> None: ...

    def upsert(self, settings: AppSettings, points: Sequence[models.PointStruct]) -> None: ...

    def point_ids_for_filename(self, settings: AppSettings, filename: str) -> list[str]: ...

    def delete_by_ids(self, settings: AppSettings, point_ids: Sequence[str]) -> None: ...

    def carried_details(self, settings: AppSettings, filename: str) -> CarriedDetails: ...


class VectorLookup(Protocol):
    """Reads stored vectors back (``VectorRepository.stored_vectors``); a repository
    without it simply embeds every chunk."""

    def stored_vectors(
        self, settings: AppSettings, point_ids: Sequence[str]
    ) -> Iterable[tuple[str, list[float], models.SparseVector, str | None]]: ...


@dataclass(frozen=True)
class IngestResult:
    """Result returned after chunks are upserted."""

    collection_name: str
    points_count: int
    # Points whose stored vectors were kept (same text, same chunking), and points of
    # the previous version removed: what a re-upload or refresh actually changed.
    chunks_reused: int = 0
    chunks_removed: int = 0


# Serializes every read-modify-write of one filename's points. The ingest executor runs
# multiple workers (see get_ingest_executor), so two concurrent ingests of the same
# filename would otherwise each snapshot the same pre-ingest point IDs and each subtract
# only their own new IDs from the stale set — the loser's freshly written points get
# deleted by the winner's cleanup. DELETE /documents/{filename} has the same shape
# (snapshot ids, then delete them), so it takes this lock too; guarding only the ingest
# path would still let a delete landing mid-ingest remove points the ingest just wrote
# and then report success. One process-wide registry, coarse per filename, is enough:
# same-filename concurrency is rare and this only serializes that case.
@dataclass
class _LockEntry:
    """One filename's lock plus a count of threads currently using it."""

    lock: Lock
    users: int


_filename_locks_guard = Lock()
_filename_locks: dict[str, _LockEntry] = {}


# Passages embedded per second, smoothed over this process's ingests: what a preview's
# time estimate divides by. Small documents say little (fixed costs dominate).
_EMBED_RATE_MIN_CHUNKS = 8
_embed_rate: float | None = None
_embed_rate_lock = Lock()


def _note_embed_rate(chunks: int, seconds: float) -> None:
    global _embed_rate
    if chunks < _EMBED_RATE_MIN_CHUNKS or seconds <= 0:
        return
    rate = chunks / seconds
    with _embed_rate_lock:
        _embed_rate = rate if _embed_rate is None else 0.7 * _embed_rate + 0.3 * rate


def measured_embed_rate() -> float | None:
    with _embed_rate_lock:
        return _embed_rate


@contextmanager
def filename_write_lock(filename: str) -> Iterator[None]:
    """Hold the process-wide write lock for ``filename`` for the duration of the block.

    Entries are reference-counted and removed once the last user releases, so the
    registry stays proportional to *in-flight* work rather than growing by one Lock for
    every filename the process has ever seen (uploads and deletes are client-driven, so
    that set is unbounded). ``users`` is incremented under the guard *before* acquiring,
    which is what stops a concurrent releaser from evicting an entry someone is about to
    block on; the ``is entry`` identity check keeps a slow releaser from deleting a
    fresher entry that replaced its own.

    Not reentrant (a plain ``Lock``): never enter this for a filename from inside a span
    that already holds it for that same filename.
    """

    with _filename_locks_guard:
        entry = _filename_locks.get(filename)
        if entry is None:
            entry = _LockEntry(lock=Lock(), users=0)
            _filename_locks[filename] = entry
        entry.users += 1
    try:
        with entry.lock:
            yield
    finally:
        with _filename_locks_guard:
            entry.users -= 1
            if entry.users == 0 and _filename_locks.get(filename) is entry:
                del _filename_locks[filename]


class ClosedForWorkError(Exception):
    """An ingest or delete was asked for in a group (a workspace) being deleted."""

    def __init__(self, group: str) -> None:
        super().__init__(group)
        self.group = group


class IngestSequencer:
    """Stops an older ingest of a filename from overwriting a newer one.

    Ingests of one filename are serialized by ``filename_write_lock``, but in the order
    they *reach* the lock — after parsing and embedding — not the order they were
    admitted. So a large v1 upload finishing after a small v2, or a queued re-index of
    the old original finishing after a fresh re-upload, would put the older content
    back. Every ingest takes a sequence number at admission; one that reaches the lock
    after a newer ingest of the same filename has been applied is refused.

    "Applied" (not "admitted") is what counts, so a newer upload that then fails doesn't
    also block the older one. Entries are dropped once a filename has no ingest in
    flight, so the registry tracks in-flight work only.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._next = 0
        self._in_flight: dict[str, int] = {}
        # Those of them that are deletes.
        self._deletes: dict[str, int] = {}
        # Newest applied (sequence, was_a_delete) per filename.
        self._applied: dict[str, tuple[int, bool]] = {}
        # Groups of keys (a workspace being deleted) that admit nothing, by name.
        self._closed: dict[str, Callable[[str], bool]] = {}
        # What to call once an ingest still in flight has been superseded.
        self._told: dict[str, dict[int, Callable[[], None]]] = {}

    def admit(self, filename: str, *, delete: bool = False) -> int:
        """A sequence number for a new ingest or delete of ``filename``; raises
        ``ClosedForWorkError`` while ``close_if_idle`` has closed its group."""

        with self._lock:
            for group, belongs in self._closed.items():
                if belongs(filename):
                    raise ClosedForWorkError(group)
            self._next += 1
            self._in_flight[filename] = self._in_flight.get(filename, 0) + 1
            if delete:
                self._deletes[filename] = self._deletes.get(filename, 0) + 1
            return self._next

    def admit_if_idle(self, filename: str) -> int | None:
        """``admit``, in the same step as a check that nothing else of ``filename`` is in
        flight; None if something is (an upload that must not replace one: two sent at
        once both found the name free before either was admitted)."""

        with self._lock:
            if self._in_flight.get(filename):
                return None
            for group, belongs in self._closed.items():
                if belongs(filename):
                    raise ClosedForWorkError(group)
            self._next += 1
            self._in_flight[filename] = 1
            return self._next

    def superseded_by(self, filename: str, sequence: int) -> Literal["upload", "delete"] | None:
        """What newer operation on ``filename`` was applied after ``sequence`` was
        admitted, if any. Call under its lock."""

        with self._lock:
            applied, was_delete = self._applied.get(filename, (0, False))
        if applied <= sequence:
            return None
        return "delete" if was_delete else "upload"

    def check(self, filename: str, sequence: int) -> None:
        """Raise if a newer ingest (or delete) of ``filename`` was applied. Call under
        its lock."""

        superseded = self.superseded_by(filename, sequence)
        if superseded is None:
            return
        if superseded == "delete":
            raise IngestRefusedError(
                f"'{filename}' was deleted after this upload was queued; it was not indexed."
            )
        raise IngestRefusedError(
            f"A newer version of '{filename}' was indexed while this one was "
            "waiting; kept the newer version."
        )

    def mark_applied(self, filename: str, sequence: int, *, deleted: bool = False) -> None:
        """Record an applied ingest — or, with ``deleted``, a delete: an upload queued
        before a delete would otherwise index the document straight back."""

        with self._lock:
            if sequence > self._applied.get(filename, (0, False))[0]:
                self._applied[filename] = (sequence, deleted)
            told = self._told.get(filename, {})
            older = [told.pop(each) for each in sorted(told) if each < sequence]
            if not told:
                self._told.pop(filename, None)
        for superseded in older:
            superseded()

    def when_superseded(self, filename: str, sequence: int, call: Callable[[], None]) -> None:
        """Call ``call`` once something newer than the in-flight ``sequence`` is applied
        (now, if it was already). ``not_superseded`` takes it back."""

        with self._lock:
            if self._applied.get(filename, (0, False))[0] <= sequence:
                self._told.setdefault(filename, {})[sequence] = call
                return
        call()

    def not_superseded(self, filename: str, sequence: int) -> None:
        with self._lock:
            told = self._told.get(filename, {})
            told.pop(sequence, None)
            if not told:
                self._told.pop(filename, None)

    def ingest_in_flight(self, filename: str) -> bool:
        """Whether an upload or re-index of ``filename``, not only a delete, is admitted
        and not yet finished."""

        with self._lock:
            return self._in_flight.get(filename, 0) > self._deletes.get(filename, 0)

    def in_flight(self) -> list[str]:
        """Filenames with an admitted upload, re-index or delete not yet finished."""

        with self._lock:
            return list(self._in_flight)

    def close_if_idle(self, group: str, belongs: Callable[[str], bool]) -> bool:
        """Stop admitting keys ``belongs`` accepts, if none is in flight now.

        The check and the closing happen under one lock, so no ingest can be admitted
        between them: deleting a workspace's collection after a separate in-flight check
        could still race an upload admitted in between, whose job would then fail or
        recreate the collection. False (nothing closed) when one is in flight. Undo with
        ``reopen``, on every path.
        """

        with self._lock:
            if group in self._closed or any(belongs(key) for key in self._in_flight):
                return False
            self._closed[group] = belongs
            return True

    def reopen(self, group: str) -> None:
        with self._lock:
            self._closed.pop(group, None)

    def release(self, filename: str, *, delete: bool = False) -> None:
        with self._lock:
            if delete:
                self._deletes[filename] = self._deletes.get(filename, 0) - 1
                if self._deletes[filename] <= 0:
                    del self._deletes[filename]
            remaining = self._in_flight.get(filename, 0) - 1
            if remaining > 0:
                self._in_flight[filename] = remaining
                return
            self._in_flight.pop(filename, None)
            self._applied.pop(filename, None)


ingest_sequencer = IngestSequencer()


def ingest_chunks(
    repository: WriteRepository,
    settings: AppSettings,
    chunks: Sequence[DocumentChunk],
    embedding_provider: EmbeddingProvider,
    on_progress: Callable[[int, int], None] | None = None,
    on_indexed: Callable[[], None] | None = None,
    precondition: Callable[[], None] | None = None,
    carry_tags: bool = False,
    before_first_write: Callable[[], None] | None = None,
    tags: tuple[str, ...] | None = None,
    watched_from: str | None = None,
    carry_refresh: bool = False,
) -> IngestResult:
    """Embed chunks locally and index them, replacing any prior points for the file.

    Two phases. Embedding — the slow part, minutes for a large PDF — runs first and
    takes no lock, in batches of ``settings.ingest_batch_size`` that report progress via
    ``on_progress(done, total)``. Only the write takes ``filename_write_lock``: holding
    it through embedding kept a DELETE or a tag change of the same document waiting on
    a request thread for the whole ingest. Tags aren't part of the embedded text, so
    the vectors don't depend on anything the lock protects.

    The write is unchanged: every filename's currently indexed IDs are snapshotted
    *before* the first batch is written, and only IDs absent from the new version are
    deleted afterward — a failure partway through a multi-batch write still leaves the
    batches already written correctly indexed, never wiped.

    ``precondition`` aborts the ingest by raising. It runs before embedding and between
    embedding batches, so work that is already doomed (a cancelled job, a newer upload
    already indexed) stops early, and again first thing under the lock, where it
    decides — a re-index checks there that its document wasn't deleted while the job
    waited, since a DELETE in that window would otherwise be undone.

    ``on_indexed`` runs once the new version is fully written (before stale cleanup),
    still inside the filename lock — for side effects that must be atomic with the
    index (the stored original), so a concurrent DELETE can't interleave with them.

    ``carry_tags`` stamps each chunk with its document's current tags, read under the
    same lock ``PATCH /documents/{filename}/tags`` takes — read any earlier and a tag
    change landing while this ingest embedded or queued was overwritten by the old
    tags. ``tags``, when given, sets the tags outright instead (a restore from a backup).
    The watched folder a document came from (``DocumentChunk.watched_from``) is carried
    the same way, unless ``watched_from`` names it (the folder watcher's own ingests).

    ``carry_refresh`` does the same for the URL refresh interval when the document
    still comes from the chunks' URL (``DocumentSource.carry_refresh``): a refresh or
    re-index read it before fetching or queueing, and a PATCH of it meanwhile was
    overwritten by the old value.

    ``before_first_write`` runs once, right before the first batch is upserted, and
    aborts the ingest by raising — the last point where nothing has changed yet (job
    cancellation).
    """

    if not chunks:
        raise EmptyDocumentError("No document chunks were provided for ingestion.")

    # Validate before embedding: an embedding-tag mismatch should refuse the ingest
    # without paying for embedding work on chunks that can't be written anyway.
    repository.ensure_ready(settings)

    total = len(chunks)
    reuse_start = time.monotonic()
    reused = _reusable_vectors(repository, settings, chunks)
    if reused:
        ingest_stage_seconds.labels(stage="reuse").observe(time.monotonic() - reuse_start)
        ingest_vectors_reused_total.inc(len(reused))
        logger.info(
            "Reusing the stored vectors of %d of %d chunk(s); embedding the rest.",
            len(reused),
            total,
        )
    embed_start = time.monotonic()
    embeddings = _embed_all(chunks, settings, embedding_provider, precondition, on_progress, reused)
    embed_seconds = time.monotonic() - embed_start
    ingest_stage_seconds.labels(stage="embed").observe(embed_seconds)
    _note_embed_rate(total - len(reused), embed_seconds)

    # Filenames are locked in sorted order so two multi-file ingests that share more
    # than one filename can never deadlock on each other.
    filenames = sorted({chunk.filename for chunk in chunks})

    with ExitStack() as locks:
        for filename in filenames:
            locks.enter_context(filename_write_lock(document_key(settings, filename)))
        # Registered after the locks, so it runs first on exit: the time locks are held.
        write_start = time.monotonic()
        locks.callback(
            lambda: ingest_stage_seconds.labels(stage="write").observe(
                time.monotonic() - write_start
            )
        )

        if precondition is not None:
            precondition()

        carried = (
            {filename: repository.carried_details(settings, filename) for filename in filenames}
            if carry_tags or carry_refresh
            else {}
        )
        if tags is not None:
            chunks = [replace(chunk, tags=tags) for chunk in chunks]
        elif carry_tags:
            chunks = [replace(chunk, tags=carried[chunk.filename][0]) for chunk in chunks]
        if watched_from is not None:
            chunks = [replace(chunk, watched_from=watched_from) for chunk in chunks]
        elif carry_tags:
            chunks = [replace(chunk, watched_from=carried[chunk.filename][1]) for chunk in chunks]
        if carry_refresh:
            chunks = [_with_current_refresh(chunk, carried.get(chunk.filename)) for chunk in chunks]

        # Snapshot each filename's currently-indexed point IDs *before* upserting —
        # this is what "stale" gets computed against once the new points are written.
        # Holding each filename's lock for the whole snapshot-upsert-delete span is
        # what prevents a concurrent same-filename ingest from deleting these points.
        stale_candidate_ids: set[str] = set()
        for filename in filenames:
            stale_candidate_ids.update(repository.point_ids_for_filename(settings, filename))

        new_ids = _upsert_all(
            repository, settings, chunks, embeddings, filenames, before_first_write
        )

        # Every batch of the new version is live from here on, so its original bytes
        # belong to it now — before stale cleanup, whose failure still leaves the new
        # version indexed (and would otherwise keep serving the previous original).
        if on_indexed is not None:
            on_indexed()

        stale_ids = stale_candidate_ids - new_ids
        if stale_ids:
            try:
                repository.delete_by_ids(settings, list(stale_ids))
            except Exception as exc:
                raise IngestionError(
                    f"Indexed the new version of {', '.join(filenames)}, but failed to "
                    f"remove {len(stale_ids)} stale chunk(s) from the previous version. "
                    "Re-ingesting again will complete the cleanup."
                ) from exc

        return IngestResult(
            collection_name=settings.qdrant_collection,
            points_count=total,
            chunks_reused=len(reused),
            chunks_removed=len(stale_ids),
        )


def _with_current_refresh(chunk: DocumentChunk, carried: CarriedDetails | None) -> DocumentChunk:
    if carried is None or not chunk.source_url or carried.source_url != chunk.source_url:
        return chunk
    return replace(chunk, source_refresh_minutes=carried.source_refresh_minutes)


def _reusable_vectors(
    repository: WriteRepository, settings: AppSettings, chunks: Sequence[DocumentChunk]
) -> dict[int, _StoredEmbedding]:
    """The stored vectors of the chunks that didn't change, by position in ``chunks``.

    A point id hashes the filename, page, section and text — everything the embedded
    text (``contextual_text``) is made of — and the collection's checks (embedding tag,
    dense model, passage prefix, sparse language) refuse any write under another
    embedding setup, so a stored point with the same id holds the vectors this chunk
    would get. The chunking fingerprint must match too: it names the dense model and
    the chunker version, which is bumped whenever what gets embedded changes. Only ids
    already stored for these filenames are read back (a new document costs one scroll).
    """

    lookup = getattr(repository, "stored_vectors", None)
    if not settings.ingest_reuse_vectors or lookup is None:
        return {}
    stored_ids: set[str] = set()
    for filename in {chunk.filename for chunk in chunks}:
        stored_ids.update(repository.point_ids_for_filename(settings, filename))
    if not stored_ids:
        return {}
    wanted = {
        position: point_id
        for position, chunk in enumerate(chunks)
        if (point_id := point_id_for_chunk(chunk)) in stored_ids
    }
    if not wanted:
        return {}
    expected = {
        point_id: chunks[position].chunking_fingerprint for position, point_id in wanted.items()
    }
    dimension = int(settings.qdrant_dense_vector_size)
    # Made compact (or let go) one by one as they arrive: see ``stored_vectors``.
    stored = {
        point_id: _StoredEmbedding.of(EmbeddedText(dense=dense, sparse=sparse))
        for point_id, dense, sparse, fingerprint in cast(VectorLookup, repository).stored_vectors(
            settings, list(expected)
        )
        if fingerprint == expected[point_id] and len(dense) == dimension
    }
    return {
        position: stored[point_id] for position, point_id in wanted.items() if point_id in stored
    }


def _embed_all(
    chunks: Sequence[DocumentChunk],
    settings: AppSettings,
    embedding_provider: EmbeddingProvider,
    precondition: Callable[[], None] | None,
    on_progress: Callable[[int, int], None] | None,
    reused: dict[int, _StoredEmbedding] | None = None,
) -> list[_StoredEmbedding]:
    """Every chunk's vectors — ``reused`` ones as given, the others embedded in
    ``ingest_batch_size`` batches with no lock held; ``precondition`` checked before
    each batch, progress (reused chunks counted as done) reported after it."""

    reused = reused or {}
    batch_size = int(settings.ingest_batch_size)
    total = len(chunks)
    texts = {
        position: _contextual_embedding_text(chunks[position])
        for position in range(total)
        if position not in reused
    }
    # Embedded shortest first, like the reranker scores: the model pads each batch to its
    # longest text, so a batch mixing a short tail chunk with full ones paid for the full
    # length on every row. Measured on 537 chunks at CHUNK_SIZE_TOKENS=448: 18.9 s -> 16.0 s,
    # every vector the same (cosine >= 0.9999995, sparse identical).
    pending = sorted(texts, key=lambda position: len(texts[position]))
    embeddings: list[_StoredEmbedding | None] = [reused.get(position) for position in range(total)]
    if precondition is not None and not pending:
        precondition()
    for start in range(0, len(pending), batch_size):
        if precondition is not None:
            precondition()
        positions = pending[start : start + batch_size]
        embedded = embedding_provider.embed_texts([texts[position] for position in positions])
        if len(embedded) != len(positions):
            raise EmbeddingError(
                f"Embedding count mismatch: got {len(embedded)}, expected {len(positions)}."
            )
        if start == 0:
            check_dense_dimension(len(embedded[0].dense), settings)
        for position, embedding in zip(positions, embedded, strict=True):
            embeddings[position] = _StoredEmbedding.of(embedding)
        if on_progress is not None:
            on_progress(len(reused) + min(start + batch_size, len(pending)), total)
    if on_progress is not None and not pending:
        on_progress(total, total)
    return [embedding for embedding in embeddings if embedding is not None]


def _upsert_all(
    repository: WriteRepository,
    settings: AppSettings,
    chunks: Sequence[DocumentChunk],
    embeddings: Sequence[_StoredEmbedding],
    filenames: Sequence[str],
    before_first_write: Callable[[], None] | None,
) -> set[str]:
    """Write every chunk in ``ingest_upsert_batch_size`` batches (caller holds the
    filename locks); the ids written. A failure says whether the previous version is
    still whole (first batch) or now sits beside part of the new one."""

    upsert_batch_size = int(settings.ingest_upsert_batch_size)
    total = len(chunks)
    new_ids: set[str] = set()
    for start in range(0, total, upsert_batch_size):
        points = [
            build_point(chunk, embedding.restore(), settings)
            for chunk, embedding in zip(
                chunks[start : start + upsert_batch_size],
                embeddings[start : start + upsert_batch_size],
                strict=True,
            )
        ]
        if start == 0 and before_first_write is not None:
            before_first_write()
        try:
            repository.upsert(settings, points)
        except Exception as exc:
            if start == 0:
                raise IngestionError(
                    f"Indexing failed while updating {', '.join(filenames)}; the previous "
                    "version remains indexed. Please retry the upload."
                ) from exc
            raise IngestionError(
                f"Indexing failed partway through updating {', '.join(filenames)} "
                f"({start} of {total} chunks already indexed alongside the previous "
                "version). Please retry the upload."
            ) from exc
        new_ids.update(str(point.id) for point in points)
    return new_ids


@dataclass(frozen=True)
class _StoredEmbedding:
    """One chunk's vectors, held between embedding and the locked write.

    The dense vector as float32 rather than a list of Python floats (~8x the memory):
    a whole document's vectors now wait for the write instead of one batch's. The model
    produces float32, so the round trip is exact. The sparse (BM25) vector likewise as
    int64/float64 arrays: a list of Python ints and floats cost ~4x as much, and with a
    few hundred terms per chunk it outweighed the dense vector. Those dtypes hold every
    Python int index and float value as they were, so that round trip is exact too.
    """

    dense: npt.NDArray[np.float32]
    sparse_indices: npt.NDArray[np.int64]
    sparse_values: npt.NDArray[np.float64]

    @classmethod
    def of(cls, embedding: EmbeddedText) -> _StoredEmbedding:
        return cls(
            dense=np.asarray(embedding.dense, dtype=np.float32),
            sparse_indices=np.asarray(embedding.sparse.indices, dtype=np.int64),
            sparse_values=np.asarray(embedding.sparse.values, dtype=np.float64),
        )

    def restore(self) -> EmbeddedText:
        return EmbeddedText(
            dense=self.dense.tolist(),
            sparse=models.SparseVector(
                indices=self.sparse_indices.tolist(), values=self.sparse_values.tolist()
            ),
        )


def _contextual_embedding_text(chunk: DocumentChunk) -> str:
    """Prefix a chunk's embedded text with its filename/section (contextual retrieval).

    Only the *embedded* text changes — the stored payload keeps ``chunk.text`` raw
    (see ``build_point``), so citations and the generation prompt are unaffected.
    Giving both the dense and sparse (BM25) models the filename/section as context
    improves matches on queries that reference a document or heading by name, which a
    bare chunk of body text wouldn't otherwise surface.
    """

    return contextual_text(chunk.filename, chunk.section, chunk.text)


def build_point(
    chunk: DocumentChunk,
    embedding: EmbeddedText,
    settings: AppSettings,
) -> models.PointStruct:
    """Build a Qdrant point with named dense and sparse vectors."""

    return models.PointStruct(
        id=point_id_for_chunk(chunk),
        vector={
            settings.qdrant_dense_vector_name: embedding.dense,
            settings.qdrant_sparse_vector_name: embedding.sparse,
        },
        payload=chunk.to_payload(),
    )


def point_id_for_chunk(chunk: DocumentChunk) -> str:
    """Return a deterministic valid Qdrant UUID for a document chunk."""

    raw = f"docrag:{chunk.filename}:{chunk.page}:{chunk.section}:{chunk.chunk_id}"
    return str(uuid5(NAMESPACE_URL, raw))

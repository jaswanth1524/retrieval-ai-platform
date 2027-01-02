"""Background ingest jobs: enqueueing against the backlog, running, and recording outcomes."""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from qdrant_client.http.exceptions import UnexpectedResponse

from api import waiting_uploads
from api.documents import (
    DocumentError,
    DocumentSource,
)
from api.embeddings import EmbeddingError
from api.errors import VECTOR_STORE_UNAVAILABLE, is_vector_store_unavailable
from api.ingestion import (
    ClosedForWorkError,
    IngestionError,
    IngestRefusedError,
    filename_write_lock,
    ingest_sequencer,
)
from api.jobs import INTERRUPTED_JOB_ERROR, IngestBacklog, JobStore
from api.metrics import (
    NO_ERROR_TYPE,
    ingest_chunks_total,
    ingest_job_failures_total,
    ingest_job_seconds,
    ingest_jobs_total,
)
from api.notify import notify
from api.original_details import record_details
from api.parse_isolation import (
    ParseEnvironmentError,
    ParseInterruptedError,
    ParseMemoryError,
    ParseStoppedError,
)
from api.pipeline import IngestService
from api.qdrant_schema import CollectionSchemaError, VectorStoreUnavailableError
from api.raw_documents import RawDocumentStore
from api.schemas import (
    DocumentJobAcceptedResponse,
)
from api.settings import AppSettings
from api.workspaces import WorkspaceClosingError, document_key, workspace_of

logger = logging.getLogger(__name__)

# How often an ingest records its embedding progress, at most (the last always is).
PROGRESS_WRITE_SECONDS = 1.0


# Domain errors IngestService.ingest can actually raise (documents.py's DocumentError
# tree, ingestion.py, embeddings.py, qdrant_schema.py) — these carry a message that's
# safe and useful to return to a polling client. Anything else is an exception the
# ingest path wasn't built to anticipate, so its str() may carry internal detail
# (a path, a config value) that shouldn't leave the server; it gets a generic message
# instead, with the real detail already captured by the logger.warning below.
INGEST_USER_FACING_ERRORS: tuple[type[Exception], ...] = (
    DocumentError,
    IngestionError,
    EmbeddingError,
    CollectionSchemaError,
    VectorStoreUnavailableError,
)


SHUTTING_DOWN_ERROR = "The server is shutting down and could not start indexing. Retry the upload."

UNRECORDED_OUTCOME_ERROR = (
    "The server could not record how indexing ended; check the document list and "
    "re-upload if the document is missing."
)
JOB_CANCELLED_ERROR = "Cancelled before anything was indexed; the document is unchanged."


class IngestCancelledError(IngestionError):
    """The job was cancelled at one of its checkpoints, before anything was written."""


class JobHandle:
    """What cancelling a job needs to reach: its future (to drop it from the queue) and
    a flag its checkpoints read once it runs.

    Cancellation is only clean before the first batch is written: point ids are
    deterministic, so a new batch overwrites the previous version's points in place and
    there is no earlier state left to restore. ``begin_write`` closes that window
    atomically with the flag, so a cancel either lands before it or is refused.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.future: Future[None] | None = None
        self.cancel_requested = False
        self.writing = False
        # What the job failed with, for ``IngestRequest.on_end``.
        self.error: BaseException | None = None
        # The upload's own copy on disk, and whether the next start goes on with it.
        self.kept: waiting_uploads.KeptUpload | None = None
        self.resumes = False
        # Ends a job that waits for its turn without a future yet (a resumed upload).
        self.abandon: Callable[[], None] | None = None

    def check_cancelled(self) -> None:
        with self._lock:
            if self.cancel_requested:
                raise IngestCancelledError(JOB_CANCELLED_ERROR)

    def begin_write(self) -> None:
        with self._lock:
            if self.cancel_requested:
                raise IngestCancelledError(JOB_CANCELLED_ERROR)
            self.writing = True

    def request_cancel(self) -> bool:
        """False when the job has already started writing (too late to cancel)."""

        with self._lock:
            if self.writing:
                return False
            self.cancel_requested = True
            return True


# In-flight jobs of this process, by id; finished ones are dropped. A single worker
# process is assumed throughout (locks, sequencer, slots), and this is no different.
_handles: dict[str, JobHandle] = {}
_handles_lock = threading.Lock()


CancelOutcome = Literal["cancelled", "requested", "too_late", "not_running"]


def cancel_ingest_job(job_id: str) -> CancelOutcome:
    """Cancel a queued job outright, or flag a running one for its next checkpoint."""

    with _handles_lock:
        handle = _handles.get(job_id)
    if handle is None:
        return "not_running"
    if not handle.request_cancel():
        return "too_late"
    future = handle.future
    if future is None and handle.abandon is not None:
        handle.abandon()
        return "cancelled"
    # cancel() succeeds only for a job still waiting in the executor's queue; its done
    # callback (finish_ingest_future) records the cancellation on the job.
    if future is not None and future.cancel():
        return "cancelled"
    return "requested"


def job_error_message(exc: Exception) -> str:
    if isinstance(exc, INGEST_USER_FACING_ERRORS):
        return str(exc)
    # Qdrant lost part way arrives as the client's own error, not as ours.
    if is_vector_store_unavailable(exc):
        return VECTOR_STORE_UNAVAILABLE
    return "Ingestion failed due to an unexpected server error."


# The error types that are nothing to do with the document: Qdrant or the embedding model
# couldn't be used, and the same bytes index once it can.
OUTAGE_ERROR_TYPES = frozenset({"vector_store_unavailable", "embedding"})


def _qdrant_failed(exc: BaseException | None) -> bool:
    """Whether Qdrant couldn't be reached, or answered with an error of its own, looking
    through the ``IngestionError`` a failed write is reported as."""

    while exc is not None:
        if isinstance(exc, VectorStoreUnavailableError) or is_vector_store_unavailable(exc):
            return True
        if isinstance(exc, UnexpectedResponse) and (exc.status_code or 0) >= 500:
            return True
        exc = exc.__cause__
    return False


def ingest_outage(exc: BaseException) -> bool:
    """Whether ``exc`` is Qdrant or the embedding model being away (OUTAGE_ERROR_TYPES)."""

    return isinstance(exc, Exception) and ingest_error_type(exc) in OUTAGE_ERROR_TYPES


def ingest_error_type(exc: Exception) -> str:
    """Coarse error_type label for docrag_ingest_jobs_total{outcome="failed"}."""

    if isinstance(exc, ParseMemoryError):
        return "parse_memory"
    if isinstance(exc, ParseEnvironmentError):
        return "parse_failed"
    if isinstance(exc, ParseInterruptedError):
        return "parse_timeout"
    if isinstance(exc, DocumentError):
        return "document"
    if isinstance(exc, IngestionError):
        return "vector_store_unavailable" if _qdrant_failed(exc) else "ingestion"
    if isinstance(exc, EmbeddingError):
        return "embedding"
    if isinstance(exc, CollectionSchemaError):
        return "collection_schema"
    if _qdrant_failed(exc):
        return "vector_store_unavailable"
    return "unexpected"


# A failure while the server stops that the document may well not be behind.
_CUT_SHORT = OUTAGE_ERROR_TYPES | {"parse_failed", "parse_timeout", "unexpected"}


def _cut_short(handle: JobHandle | None, exc: Exception) -> bool:
    """Whether a stop is why a kept upload failed: the next start goes on with it."""

    if handle is None or handle.kept is None or not handle.kept.there:
        return False
    if isinstance(exc, ParseStoppedError):
        return True
    return waiting_uploads.stopping() and ingest_error_type(exc) in _CUT_SHORT


@dataclass(frozen=True)
class IngestRequest:
    """One document to index, as an upload, URL fetch, re-index, restore, import or the
    watcher hands it over.

    ``raw_store`` keeps the original once indexed (None: not kept, or not replaced — a
    re-index must not rewrite the only copy). ``precondition`` refuses the job by
    raising, before the parse and again under the filename lock. ``tags`` set the
    document's tags outright (None carries the stored ones over). ``dedupe`` leaves
    identical bytes alone. ``kind`` (``jobs.JOB_KINDS``) says what started it,
    recorded on the job with the source URL and tags, for a retry.
    """

    filename: str
    content: bytes
    raw_store: RawDocumentStore | None = None
    uploaded_at: float | None = None
    precondition: Callable[[], None] | None = None
    tags: tuple[str, ...] | None = None
    source: DocumentSource | None = None
    dedupe: bool = False
    kind: str = "upload"
    # The watched folder that owns the document (a restore carries it; None keeps the
    # stored one, or the ingest service's own when it is the watcher's).
    watched_from: str | None = None
    # Set (POST /documents if_absent): admitted only while nothing else of the name is in
    # flight, and refused (409) if this says the name is taken — checked once admitted,
    # so no other upload of it can land between the check and the job.
    absent: Callable[[], bool] | None = None
    # False: a failure is reported some other way (a URL refresh's own event).
    report_failure: bool = True
    # A re-index or a version restore: admitted only while nothing else of the name is
    # in flight (409 otherwise), in one step — two sent at once both passed the
    # "already being indexed" check before either was admitted.
    alone: bool = False
    # False for a re-index of the stored original: it never counts as the newest
    # version of the document, so an upload admitted before it but applied after isn't
    # refused as superseded (the re-index's own precondition refuses it instead, when
    # the original it read has been replaced meanwhile).
    ordered: bool = True
    # Run once it is indexed and its original stored (whether it was is the argument),
    # before the job is done: a rename's other half. Its warnings join the job's; raising
    # fails the job.
    then: Callable[[bool], list[str]] | None = None
    # Called with the job's own release: what else was held for it.
    on_release: Callable[[], None] | None = None
    # Told once how the job ended: None, or the error it failed with (an
    # ``IngestCancelledError`` for one that was cancelled or never ran). Who asks deals
    # with an outage too, so those aren't reported one by one.
    on_end: Callable[[BaseException | None], None] | None = None
    # A plain upload is kept here until its job ends, so a restart doesn't lose it
    # (IMPORT_SPOOL_DIR; None: not kept). Nothing above that is a callable survives one.
    keep_in: Path | None = None


# Their failures are reported under their own events (watch_gave_up after its retries,
# reindex_failed for the scheduled re-index), not once more here.
_REPORTED_ELSEWHERE = frozenset({"watch", "reindex"})


def _report_failure(request: IngestRequest, settings: AppSettings, error: str) -> None:
    """``ingest_failed`` to NOTIFY_URL: the operator hears of an upload, fetch, restore
    or import that failed without anyone watching its job (a sync, a script)."""

    if request.kind in _REPORTED_ELSEWHERE or not request.report_failure:
        return
    try:
        workspace = workspace_of(settings) or "default"
        notify(
            "ingest_failed",
            f"Indexing '{request.filename}' ({request.kind}, workspace '{workspace}') "
            f"failed: {error}",
        )
    except Exception:  # noqa: BLE001 - a notification never fails the job it reports
        logger.warning("Could not report the failed job for %r.", request.filename, exc_info=True)


def _report_unkept_original(request: IngestRequest, settings: AppSettings, reason: str) -> None:
    """``original_not_kept`` to NOTIFY_URL: indexed, but its bytes aren't stored."""

    try:
        notify(
            "original_not_kept",
            f"'{request.filename}' (workspace '{workspace_of(settings) or 'default'}') was "
            f"indexed, but its original file could not be kept ({reason}). Upload it again "
            "once that is fixed.",
        )
    except Exception:  # noqa: BLE001 - a notification never fails the job it reports
        logger.warning("Could not report the unkept original of %r.", request.filename)


def run_ingest_job(
    job_store: JobStore,
    job_id: str,
    ingest_service: IngestService,
    request: IngestRequest,
    sequence: int | None = None,
    handle: JobHandle | None = None,
    release: Callable[[], None] | None = None,
) -> None:
    """Background-executor entry point: parse/chunk/embed/index and update job status.

    Runs on ``get_ingest_executor()``'s worker threads, outside any request's
    lifetime — exceptions are caught and recorded on the job rather than raised,
    since there is no HTTP response left to attach them to. The original bytes (when
    ``raw_store`` is set) are saved only after indexing succeeds and under the same
    filename lock: saving them at upload time left orphans for uploads that then
    failed, and overwrote the original of a still-indexed older version.

    ``release`` gives back the job's name and backlog bytes. It is called before the
    final state is written: a client that re-indexed the moment it read "done" was told
    the document "is already being indexed".
    """

    def finish(**final: Any) -> None:
        if release is not None:
            release()
        job_store.update(job_id, **final)

    filename, content, raw_store = request.filename, request.content, request.raw_store

    # The sequencer's key: the filename, workspace-qualified outside the default one.
    key = document_key(ingest_service.settings, filename)

    progress_at = [float("-inf")]

    def on_progress(done: int, total: int) -> None:
        # At most about once a second (clients poll that often), and always the last:
        # with the sqlite job store each was a write of its own per 64 chunks. Progress
        # is advisory, so a failed write (the database locked, the disk full) is logged
        # and the document still indexed.
        now = time.monotonic()
        if done < total and now - progress_at[0] < PROGRESS_WRITE_SECONDS:
            return
        progress_at[0] = now
        try:
            job_store.update(job_id, state="embedding", chunks_done=done, chunks_total=total)
        except Exception:  # noqa: BLE001 - see above
            logger.warning("Couldn't record job %s's progress.", job_id, exc_info=True)

    def check_sequence() -> None:
        if handle is not None:
            handle.check_cancelled()
        # The re-index precondition first: its "deleted before its re-index ran" names
        # the cause more exactly than the sequencer's generic refusal.
        if request.precondition is not None:
            request.precondition()
        if sequence is not None:
            ingest_sequencer.check(key, sequence)

    # Why the original isn't stored, when it couldn't be: a warning on the job.
    unkept: list[str] = []

    def save_original() -> None:
        if sequence is not None and request.ordered:
            ingest_sequencer.mark_applied(key, sequence)
        if raw_store is None:
            return
        try:
            raw_store.save(filename, content)
        except OSError as exc:
            # The index is already updated; failing the job would report a document
            # as not indexed when it is. The original is an opt-in extra — but a
            # previous version's original must not outlive the index it described, or
            # /original would serve bytes that no longer match what is indexed. No
            # original (404) beats a wrong one: it joins its earlier versions, which are
            # still right, and a full disk shouldn't cost the document its history.
            logger.exception("Indexed %r but could not store its original bytes.", filename)
            reason = exc.strerror or type(exc).__name__
            unkept.append(
                f"Indexed, but its original file could not be kept ({reason}): it can't be "
                "downloaded or re-indexed until it is uploaded again."
            )
            _report_unkept_original(request, ingest_service.settings, reason)
            try:
                raw_store.set_aside_current(filename)
            except OSError:
                logger.exception("Could not remove the outdated original of %r either.", filename)

    started = time.monotonic()
    try:
        if handle is not None:
            handle.check_cancelled()
            if handle.kept is not None:
                handle.kept.begin()
        job_store.update(job_id, state="parsing")
        outcome = ingest_service.ingest(
            filename,
            content,
            on_progress,
            save_original,
            uploaded_at=request.uploaded_at,
            precondition=check_sequence,
            before_first_write=handle.begin_write if handle is not None else None,
            tags=request.tags,
            source=request.source,
            dedupe=request.dedupe,
            watched_from=request.watched_from,
        )
    except IngestCancelledError as exc:
        # Asked for, not a fault: one line, no traceback.
        logger.info("Ingest job %s for %r cancelled.", job_id, filename)
        if handle is not None:
            handle.error = exc
        ingest_job_seconds.labels(outcome="failed").observe(time.monotonic() - started)
        ingest_jobs_total.labels(outcome="failed", error_type="cancelled").inc()
        finish(state="failed", error=job_error_message(exc), error_type="cancelled")
        return
    except Exception as exc:  # noqa: BLE001 - a boundary: any failure here is handled, not raised
        if handle is not None and _cut_short(handle, exc):
            logger.info("Indexing %r was cut short by the stop; the next start goes on.", filename)
            handle.error, handle.resumes = exc, True
            finish(state="queued", chunks_done=0, chunks_total=0)
            return
        logger.warning("Ingest job %s for %r failed: %s", job_id, filename, exc, exc_info=True)
        ingest_job_seconds.labels(outcome="failed").observe(time.monotonic() - started)
        if handle is not None:
            handle.error = exc
        error_type = ingest_error_type(exc)
        ingest_jobs_total.labels(outcome="failed", error_type=error_type).inc()
        ingest_job_failures_total.labels(kind=request.kind).inc()
        finish(state="failed", error=job_error_message(exc), error_type=error_type)
        followed = request.on_end is not None and error_type in OUTAGE_ERROR_TYPES
        if not isinstance(exc, IngestRefusedError) and not followed:
            _report_failure(request, ingest_service.settings, job_error_message(exc))
        return

    if raw_store is not None:
        # What a rebuild from the originals needs and the file doesn't carry. Under the
        # lock a tag change takes, so neither overwrites the other's with older ones.
        with filename_write_lock(key):
            record_details(ingest_service.repository, ingest_service.settings, raw_store, filename)
    if request.then is not None:
        try:
            unkept = request.then(not unkept)
        except Exception as exc:  # noqa: BLE001 - as above
            logger.warning("Job %s for %r failed after indexing: %s", job_id, filename, exc)
            if handle is not None:
                handle.error = exc
            ingest_job_seconds.labels(outcome="failed").observe(time.monotonic() - started)
            ingest_jobs_total.labels(outcome="failed", error_type="unexpected").inc()
            ingest_job_failures_total.labels(kind=request.kind).inc()
            finish(state="failed", error=job_error_message(exc), error_type="unexpected")
            _report_failure(request, ingest_service.settings, job_error_message(exc))
            return
    ingest_job_seconds.labels(outcome="done").observe(time.monotonic() - started)
    ingest_jobs_total.labels(outcome="done", error_type=NO_ERROR_TYPE).inc()
    if not outcome.unchanged:  # nothing was indexed
        ingest_chunks_total.inc(outcome.chunks_ingested)
    finish(
        state="done",
        chunks_done=outcome.chunks_ingested,
        chunks_total=outcome.chunks_ingested,
        result={
            "filename": outcome.filename,
            "sections_parsed": outcome.sections_parsed,
            "chunks_ingested": outcome.chunks_ingested,
            "collection_name": outcome.collection_name,
            "unchanged": outcome.unchanged,
            "chunks_reused": outcome.chunks_reused,
            "chunks_removed": outcome.chunks_removed,
            "duplicate_of": outcome.duplicate_of,
            "warnings": [*outcome.warnings, *unkept],
        },
    )


BACKLOG_FULL_ERROR = (
    "Too many documents are already waiting to be indexed. Retry once some of them finish."
)


def backlog_full_error() -> HTTPException:
    """The 503 an upload gets while the ingest backlog has no room."""

    return HTTPException(status_code=503, detail=BACKLOG_FULL_ERROR, headers={"Retry-After": "15"})


_TAKEN = "'{}' is already indexed; nothing was changed."
_BUSY = "'{}' is already being indexed; wait for that job to finish."


def admit_or_refuse(key: str, *, delete: bool = False) -> int:
    """``ingest_sequencer.admit(key)``, or a 409 while its workspace is being deleted."""

    try:
        return ingest_sequencer.admit(key, delete=delete)
    except ClosedForWorkError as exc:
        raise WorkspaceClosingError(exc.group) from None


@dataclass(frozen=True)
class IngestQueue:
    """Where an upload, URL fetch, re-index, version restore or import is queued: the
    job store, the ingest executor, the backlog and the request's ingest service."""

    job_store: JobStore
    executor: ThreadPoolExecutor
    backlog: IngestBacklog
    ingest_service: IngestService

    def enqueue(
        self,
        *,
        filename: str,
        content: bytes,
        raw_store: RawDocumentStore | None,
        uploaded_at: float | None = None,
        precondition: Callable[[], None] | None = None,
        tags: tuple[str, ...] | None = None,
        source: DocumentSource | None = None,
        dedupe: bool = False,
        kind: str = "upload",
        watched_from: str | None = None,
        absent: Callable[[], bool] | None = None,
        keep_in: Path | None = None,
        report_failure: bool = True,
        alone: bool = False,
        then: Callable[[bool], list[str]] | None = None,
        on_release: Callable[[], None] | None = None,
        on_end: Callable[[BaseException | None], None] | None = None,
    ) -> DocumentJobAcceptedResponse:
        """``enqueue_ingest`` with this queue's collaborators (``IngestRequest``'s fields
        as keywords)."""

        return enqueue_ingest(
            job_store=self.job_store,
            executor=self.executor,
            backlog=self.backlog,
            ingest_service=self.ingest_service,
            request=IngestRequest(
                filename=filename,
                content=content,
                raw_store=raw_store,
                uploaded_at=uploaded_at,
                precondition=precondition,
                tags=tags,
                source=source,
                dedupe=dedupe,
                kind=kind,
                watched_from=watched_from,
                absent=absent,
                keep_in=keep_in,
                report_failure=report_failure,
                alone=alone,
                # A re-index puts back what is already stored: never the newest version.
                ordered=kind != "reindex",
                then=then,
                on_release=on_release,
                on_end=on_end,
            ),
        )


def enqueue_ingest(
    *,
    job_store: JobStore,
    executor: ThreadPoolExecutor,
    backlog: IngestBacklog,
    ingest_service: IngestService,
    request: IngestRequest,
) -> DocumentJobAcceptedResponse:
    """Admit ``request``'s content against the backlog, create its job, and start it.
    Blocking.

    Shared by every way a document is indexed, so all get the same backlog 503, the
    same shutting-down handling, and the same done-callback that frees the bytes.
    """

    filename = request.filename
    size = len(request.content)
    if not backlog.try_reserve(size):
        raise backlog_full_error()
    key = document_key(ingest_service.settings, filename)
    try:
        if request.absent is None and not request.alone:
            sequence = admit_or_refuse(key)
        else:
            try:
                admitted = ingest_sequencer.admit_if_idle(key)
            except ClosedForWorkError as exc:
                raise WorkspaceClosingError(exc.group) from None
            if admitted is None:
                busy = _BUSY if request.absent is None else _TAKEN
                raise HTTPException(status_code=409, detail=busy.format(filename))
            sequence = admitted
    except HTTPException:
        backlog.release(size)
        raise

    released = threading.Lock()

    def release() -> None:
        # Once, however many call it (the job as it ends, then its done-callback): a
        # second one would free the place of the next job of this name.
        if released.acquire(blocking=False):
            backlog.release(size)
            ingest_sequencer.release(key)
            if request.on_release is not None:
                request.on_release()

    if request.absent is not None:
        try:
            free = request.absent()
        except BaseException:
            release()
            raise
        if not free:
            release()
            raise HTTPException(status_code=409, detail=_TAKEN.format(filename))

    try:
        job = job_store.create(
            filename,
            workspace_of(ingest_service.settings),
            kind=request.kind,
            source_url=request.source.url if request.source is not None else None,
            tags=request.tags,
            refresh_minutes=(
                request.source.refresh_minutes if request.source is not None else None
            ),
        )
    except BaseException:
        release()
        raise
    handle = JobHandle()
    if request.keep_in is not None:
        handle.kept = waiting_uploads.keep(
            request.keep_in,
            job_id=job.id,
            filename=filename,
            workspace=job.workspace,
            tags=request.tags,
            created_at=job.created_at_wall,
            sequence=sequence,
            content=request.content,
        )
    try:
        start_ingest_job(
            job_store, executor, ingest_service, request, job.id, sequence, handle, release
        )
    except RuntimeError as exc:
        # The executor is shut down (the process is stopping). The job already exists,
        # so fail it rather than leave it "queued" forever for a poller.
        if handle.kept is not None:
            handle.kept.remove()
        job_store.update(job.id, state="failed", error=SHUTTING_DOWN_ERROR)
        raise HTTPException(
            status_code=503, detail=SHUTTING_DOWN_ERROR, headers={"Retry-After": "15"}
        ) from exc
    except BaseException:
        if handle.kept is not None:
            handle.kept.remove()
        job_store.update(job.id, state="failed", error="Could not start indexing.")
        raise
    return DocumentJobAcceptedResponse(job_id=job.id, filename=filename, state="queued")


def track_job(job_id: str, handle: JobHandle) -> None:
    """Let ``cancel_ingest_job`` reach it."""

    with _handles_lock:
        _handles[job_id] = handle


def untrack_job(job_id: str) -> None:
    with _handles_lock:
        _handles.pop(job_id, None)


def start_ingest_job(
    job_store: JobStore,
    executor: ThreadPoolExecutor,
    ingest_service: IngestService,
    request: IngestRequest,
    job_id: str,
    sequence: int,
    handle: JobHandle,
    release: Callable[[], None],
) -> Future[None]:
    """Hand an admitted job to the executor, and settle what was held for it when it
    ends. When it can't be (the executor is shut down) all of that is given back here,
    and its copy on disk is the caller's to remove."""

    key = document_key(ingest_service.settings, request.filename)
    kept = handle.kept
    if kept is not None:
        # The older of two uploads is refused once the newer one is applied. Its copy
        # goes then, or a restart before its turn would index it over the newer one.
        ingest_sequencer.when_superseded(key, sequence, kept.remove)

    def forget() -> None:
        untrack_job(job_id)
        ingest_sequencer.not_superseded(key, sequence)

    track_job(job_id, handle)
    try:
        # Ingestion runs on a dedicated executor (not FastAPI's request threadpool) so
        # it survives independently of this request/response cycle — the client can
        # disconnect and poll the job later without interrupting the work.
        # In the request's context: the job's log lines carry the upload's request id.
        future = executor.submit(
            contextvars.copy_context().run,
            run_ingest_job,
            job_store,
            job_id,
            ingest_service,
            request,
            sequence,
            handle,
            release,
        )
    except BaseException:
        release()
        forget()
        raise
    handle.future = future

    def finished(done: Future[None]) -> None:
        forget()
        if kept is not None:
            if done.cancelled() and kept.there and not handle.cancel_requested:
                handle.resumes = True  # dropped from the queue by the shutdown
            if handle.resumes:
                kept.leave()
            else:
                kept.remove()
        finish_ingest_future(
            done,
            release,
            job_store,
            job_id,
            cancelled=handle.cancel_requested,
            resumes=handle.resumes,
        )
        if request.on_end is not None:
            if done.cancelled():
                request.on_end(IngestCancelledError(JOB_CANCELLED_ERROR))
            else:
                request.on_end(done.exception() or handle.error)

    future.add_done_callback(finished)
    return future


def finish_ingest_future(
    future: Future[None],
    release: Callable[[], None],
    job_store: JobStore,
    job_id: str,
    *,
    cancelled: bool = False,
    resumes: bool = False,
) -> None:
    """Release the job's backlog slot (if the job didn't), and surface anything that
    escaped the job.

    ``run_ingest_job`` records failures on the job, but the job store itself can fail
    while doing so (sqlite disk full); nothing observed the future, so that left the
    job stuck in a non-terminal state with nothing in the log.

    A cancelled future is a job shutdown dropped from the queue before it started; it
    is failed here so a client still polling this process doesn't see "queued" forever.
    One that ``resumes`` stays queued: that is what the next start makes of it.
    """

    release()
    if resumes:
        return
    if future.cancelled():
        # Cancelled by DELETE /documents/jobs/{id}, or dropped by shutdown.
        error = JOB_CANCELLED_ERROR if cancelled else INTERRUPTED_JOB_ERROR
        try:
            if cancelled:
                # As a running job's cancel: the stale re-indexer reads error_type
                # "cancelled" as asked for, not as a failure to back off from.
                ingest_jobs_total.labels(outcome="failed", error_type="cancelled").inc()
                job_store.update(job_id, state="failed", error=error, error_type="cancelled")
            else:
                job_store.update(job_id, state="failed", error=error)
        except Exception:
            logger.exception("Could not mark cancelled ingest job %s as failed.", job_id)
        return
    exc = future.exception()
    if exc is not None:
        logger.error("Ingest job %s crashed outside its own error handling.", job_id, exc_info=exc)
        # Mostly the job store failing to record the outcome, so the indexing may have
        # succeeded; a terminal state the poller can act on still beats "parsing"
        # forever. The ingest metrics were already counted by run_ingest_job.
        try:
            job_store.update(job_id, state="failed", error=UNRECORDED_OUTCOME_ERROR)
        except Exception:
            logger.exception("Could not mark ingest job %s as failed.", job_id)

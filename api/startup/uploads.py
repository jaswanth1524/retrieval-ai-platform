"""The uploads a restart cut off, queued again under their job ids (IMPORT_SPOOL_DIR)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import wait as wait_for

from api import waiting_uploads
from api.chunking import TokenCounter
from api.dependencies import get_ingest_job_store, get_qdrant_client, get_token_counter
from api.imports import spool_directory
from api.ingest_jobs import (
    JOB_CANCELLED_ERROR,
    IngestRequest,
    JobHandle,
    job_error_message,
    start_ingest_job,
    track_job,
    untrack_job,
)
from api.ingestion import ingest_sequencer
from api.jobs import IngestJob, JobStore
from api.notify import notify
from api.repository import VectorRepository
from api.settings import AppSettings
from api.startup.targets import workspace_target
from api.waiting_uploads import KeptUpload
from api.workspaces import document_key, list_workspaces, settings_for

logger = logging.getLogger(__name__)

GIVEN_UP_ERROR = (
    "The server stopped unexpectedly each time it began to index this document, so it "
    "wasn't tried again. Check the file, or give the server more memory, then upload it again."
)
DAMAGED_ERROR = (
    "The server stopped before this document was indexed, and its copy is damaged. Upload it again."
)
WORKSPACE_GONE_ERROR = "Its workspace no longer exists; the document was not indexed."

# How long to wait before asking a Qdrant that doesn't answer again.
RETRY_SECONDS = 2.0


class HeldUpload:
    """One of them, from the moment it has its place until its job is the executor's.

    Its place among the uploads of its name is taken before the server answers anyone: an
    upload or a delete sent from then on is the newer one, however long Qdrant takes.
    """

    def __init__(self, settings: AppSettings, kept: KeptUpload, store: JobStore) -> None:
        record = kept.record
        self.kept = kept
        self.record = record
        self.settings = settings_for(settings, record.workspace)
        self.future: Future[None] | None = None
        self._store = store
        self._key = document_key(self.settings, record.filename)
        self._sequence = ingest_sequencer.admit(self._key)
        self._lock = threading.Lock()
        self._over = False  # started, ended, or let go
        self._handle = JobHandle()
        self._handle.kept = kept
        self._handle.abandon = self._cancelled
        store.put_back(queued_job(kept))
        ingest_sequencer.when_superseded(self._key, self._sequence, self._superseded)
        track_job(record.job_id, self._handle)

    def _take(self) -> bool:
        with self._lock:
            if self._over:
                return False
            self._over = True
            return True

    def _give_back(self) -> None:
        untrack_job(self.record.job_id)
        ingest_sequencer.not_superseded(self._key, self._sequence)
        ingest_sequencer.release(self._key)

    def _cancelled(self) -> None:
        self.end(JOB_CANCELLED_ERROR, "cancelled", report=False)

    def _superseded(self) -> None:
        self.end(
            f"A newer version of '{self.record.filename}' was uploaded, or it was deleted, "
            "while this one was waiting.",
            "ingestion",
            report=False,
        )

    def end(self, error: str, error_type: str = "unexpected", *, report: bool = True) -> None:
        """It won't be indexed: its job says why, and its copy goes."""

        if not self._take():
            return
        self.kept.remove()
        self._give_back()
        self._store.update(self.record.job_id, state="failed", error=error, error_type=error_type)
        if report:
            report_lost(self.record, error)

    def let_go(self) -> None:
        """The server stops before its turn came: the next start holds it again."""

        if self._take():
            self._give_back()

    def start(
        self, repository: VectorRepository, token_counter: TokenCounter, stop: threading.Event
    ) -> None:
        """Read it and hand it to the indexing queue, once that has room."""

        record = self.record
        target = workspace_target(self.settings, repository, token_counter)
        queue = target.queue
        assert queue is not None
        backlog = queue.backlog
        while True:
            releases = backlog.releases
            if backlog.try_reserve(record.size):
                break
            backlog.wait_for_release(releases, 1.0)
            if stop.is_set() or self._over:
                return
        content = self.kept.read()
        if content is None or not self._take():
            backlog.release(record.size)
            self.end(DAMAGED_ERROR)  # unless it was cancelled or superseded meanwhile
            return
        released = threading.Lock()

        def release() -> None:
            if released.acquire(blocking=False):
                backlog.release(record.size)
                ingest_sequencer.release(self._key)

        request = IngestRequest(
            filename=record.filename,
            content=content,
            raw_store=target.raw_store,
            tags=record.tags,
            # What it had indexed already stays; a document it left half written doesn't
            # count as unchanged, and is finished.
            dedupe=True,
        )
        try:
            self.future = start_ingest_job(
                queue.job_store,
                queue.executor,
                queue.ingest_service,
                request,
                record.job_id,
                self._sequence,
                self._handle,
                release,
            )
        except RuntimeError:
            logger.info("The server stops: %r waits for the next start.", record.filename)


def queued_job(kept: KeptUpload) -> IngestJob:
    record = kept.record
    return IngestJob(
        id=record.job_id,
        filename=record.filename,
        workspace=record.workspace,
        created_at_wall=record.created_at,
        tags=record.tags,
    )


def report_lost(record: waiting_uploads.UploadRecord, error: str) -> None:
    logger.warning("The upload %r wasn't indexed after a restart: %s", record.filename, error)
    try:
        notify(
            "ingest_failed",
            f"Indexing '{record.filename}' (upload, workspace "
            f"'{record.workspace or 'default'}') failed: {error}",
        )
    except Exception:  # noqa: BLE001 - a notification never fails what it reports
        logger.warning("Could not report the lost upload %r.", record.filename)


def hold_uploads(settings: AppSettings) -> list[HeldUpload]:
    """The uploads the last stop cut off, each queued again in the order they were sent.
    Before this server takes its first request (see ``HeldUpload``)."""

    directory = spool_directory(settings.import_spool_dir)
    if directory is None:
        return []
    store = get_ingest_job_store()
    held: list[HeldUpload] = []
    for kept in waiting_uploads.leftover(directory):
        record = kept.record
        before = store.get(record.job_id)
        if before is not None and before.state == "done":
            kept.remove()  # stopped between its end and this
        elif record.tries >= waiting_uploads.MAX_TRIES:
            kept.remove()
            job = queued_job(kept)
            job.state, job.error, job.error_type = "failed", GIVEN_UP_ERROR, "unexpected"
            store.put_back(job)
            report_lost(record, GIVEN_UP_ERROR)
        else:
            held.append(HeldUpload(settings, kept, store))
    if held:
        logger.info("%d upload(s) a restart had cut off wait to be indexed.", len(held))
    return held


def _once_it_answers[T](ask: Callable[[], T], stop: threading.Event) -> T | None:
    """``ask`` (Qdrant), however long it takes to come back; None when the server stops."""

    said = False
    while not stop.is_set():
        try:
            return ask()
        except Exception as exc:  # noqa: BLE001 - still starting, or away for a while
            if not said:
                logger.warning("Uploads cut off by a restart wait for Qdrant: %s", exc)
                said = True
            stop.wait(RETRY_SECONDS)
    return None


def resume_uploads(settings: AppSettings, held: list[HeldUpload], stop: threading.Event) -> None:
    """Index what ``hold_uploads`` holds. Blocking: on a thread of its own, for it waits
    for Qdrant and for room in the queue."""

    client = get_qdrant_client()
    started: list[HeldUpload] = []
    try:
        # Those that were being indexed when the server went down come last, one at a
        # time: if one of them takes it down again, no other is blamed for it.
        for item in sorted(held, key=lambda item: item.record.tries):
            if item.record.tries:
                _wait_for_all(started, stop)
            names = _once_it_answers(
                lambda: list_workspaces(client, settings.qdrant_collection), stop
            )
            if names is None or stop.is_set():
                return
            if item.record.workspace and item.record.workspace not in names:
                item.end(WORKSPACE_GONE_ERROR)
                continue
            try:
                item.start(VectorRepository(client), get_token_counter(), stop)
            except Exception as exc:  # noqa: BLE001 - one upload's failure; the rest go on
                item.end(job_error_message(exc))
                continue
            started.append(item)
    finally:
        for item in held:
            item.let_go()


def _wait_for_all(started: list[HeldUpload], stop: threading.Event) -> None:
    futures = [item.future for item in started if item.future is not None]
    while futures and not stop.is_set():
        futures = list(wait_for(futures, timeout=1.0).not_done)


def start_resuming_uploads(settings: AppSettings, stop: threading.Event) -> None:
    held = hold_uploads(settings)
    if held:
        threading.Thread(
            target=resume_uploads, args=(settings, held, stop), name="docrag-uploads", daemon=True
        ).start()

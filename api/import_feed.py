"""How a background import (a zip, a restore, a rebuild, a server bundle) feeds the indexing
queue: it waits for room, follows the jobs it queued to their end, and waits out Qdrant or
the embedding model being away instead of failing every document that comes up meanwhile.

One feed per import, used from the import thread alone; a job says how it ended through
``IngestRequest.on_end``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from queue import Empty, SimpleQueue

from fastapi import HTTPException

from api.imports import (
    ENQUEUE_ATTEMPTS,
    BackgroundImport,
    ImportPausedError,
    ProgressPart,
    wait_for_room,
)
from api.ingest_jobs import (
    IngestCancelledError,
    IngestQueue,
    ingest_outage,
    job_error_message,
)
from api.ingestion import IngestRefusedError
from api.schemas import DocumentJobAcceptedResponse
from api.workspaces import WorkspaceClosingError

logger = logging.getLogger(__name__)

# How long an import waits for Qdrant or the embedding model before it stops (kept for the
# next start when its file is).
OUTAGE_WAIT_SECONDS = 3600.0
# Between looks: the first, doubling to the longest.
FIRST_WAIT_SECONDS = 2.0
LONGEST_WAIT_SECONDS = 30.0
# Times a document is sent again although Qdrant and the model answered all along: it is
# something about that document after all.
RESENDS = 3

OnEnd = Callable[[BaseException | None], None]
# Queues one document, telling ``OnEnd`` how its job ended (None: queued as no job).
Submit = Callable[[OnEnd], DocumentJobAcceptedResponse | None]


@dataclass
class _Sent:
    name: str
    size: int
    submit: Submit
    # Its last job.
    job_id: str | None = None
    # Ends in an outage, since the service last failed to answer.
    failures: int = 0
    error: BaseException | None = None


class ImportFeed:
    def __init__(
        self,
        queue: IngestQueue,
        status: BackgroundImport,
        progress: ProgressPart | None = None,
        *,
        attempts: int | None = ENQUEUE_ATTEMPTS,
    ) -> None:
        self.status = status
        self._queue = queue
        self._progress = progress
        # Tries at queueing one document when uploads keep taking the room (None: no end).
        self._attempts = attempts
        self._ended: SimpleQueue[tuple[_Sent, BaseException | None]] = SimpleQueue()
        self._flight: set[int] = set()
        self._again: list[_Sent] = []
        for result, problem in (progress.results() if progress is not None else {}).values():
            self._count(result, problem)
            status.queued += 1

    def room(self, size: int) -> bool:
        """Wait until the queue has room for ``size`` bytes (and until an outage is over);
        False when the import was cancelled."""

        return wait_for_room(self._has_room, size, self.status)

    def _has_room(self, size: int) -> bool:
        self._settle()
        return self._queue.backlog.has_spare_room(size)

    def send(self, name: str, size: int, submit: Submit) -> DocumentJobAcceptedResponse | None:
        """Queue one document (after ``room``); None when the import was cancelled
        meanwhile. An HTTPException is the queue's refusal, or no room after all."""

        queued, accepted = self._submit(_Sent(name, size, submit))
        self.status.queued += queued
        return accepted

    def steady[T](self, call: Callable[[], T]) -> T:
        """``call()``, one the import makes itself (a listing), waiting out an outage."""

        while True:
            try:
                return call()
            except Exception as exc:
                if not ingest_outage(exc) or not self._wait_out([]):
                    raise

    def finish(self) -> None:
        """Wait for every job to end. A cancel ends it at once: what is queued goes on
        indexing, no longer counted."""

        while (self._flight or self._again or not self._ended.empty()) and self._settle():
            try:
                self._note_end(*self._ended.get(timeout=0.2))
            except Empty:
                continue
        if self.status.cancel.is_set() and not self.status.interrupted:
            for sent in self._again:
                self._fail(sent, "not indexed: the import was cancelled")
            self._again.clear()

    def _submit(self, sent: _Sent) -> tuple[bool, DocumentJobAcceptedResponse | None]:
        """Whether it was queued (not cancelled meanwhile), and its job."""

        def on_end(exc: BaseException | None) -> None:
            self._ended.put((sent, exc))

        attempt = 1
        while True:
            # Before: the job can end before ``submit`` returns.
            self._flight.add(id(sent))
            try:
                accepted = sent.submit(on_end)
            except HTTPException as exc:
                self._flight.discard(id(sent))
                # Room went to an upload between the check and the reservation: waited for
                # again. Anything else (the workspace is being deleted) is the caller's.
                full = exc.status_code == 503 and not isinstance(exc, WorkspaceClosingError)
                if not full or attempt == self._attempts:
                    raise
                attempt += 1
                has_room = self._queue.backlog.has_spare_room
                if not wait_for_room(has_room, sent.size, self.status):
                    return False, None
                continue
            except BaseException:
                self._flight.discard(id(sent))
                raise
            if accepted is None:  # not a job anything will report on
                self._flight.discard(id(sent))
            else:
                if sent.job_id is not None:
                    # The one the outage failed: listed on, it read as a document that
                    # still needs someone.
                    self._queue.job_store.discard(sent.job_id)
                sent.job_id = accepted.job_id
            return True, accepted

    def _settle(self) -> bool:
        """Count what has ended, and send again what an outage failed; False when the
        import was cancelled."""

        while True:
            while True:
                try:
                    self._note_end(*self._ended.get_nowait())
                except Empty:
                    break
            if self.status.cancel.is_set():
                return False
            if not self._again:
                return True
            if not self._wait_out(self._again):
                return False
            waiting, self._again = self._again, []
            for position, sent in enumerate(waiting):
                if sent.failures > RESENDS:
                    self._fail(sent, self._message(sent.error))
                    continue
                has_room = self._queue.backlog.has_spare_room
                try:
                    queued = (
                        wait_for_room(has_room, sent.size, self.status) and self._submit(sent)[0]
                    )
                except HTTPException as exc:
                    self._fail(sent, str(exc.detail))
                    continue
                if not queued:
                    self._again += waiting[position:]
                    return False

    def _note_end(self, sent: _Sent, exc: BaseException | None) -> None:
        self._flight.discard(id(sent))
        if self.status.interrupted and isinstance(exc, IngestCancelledError):
            return  # the shutdown's doing: sent again at the next start
        if exc is None:
            self._record(sent.name, "indexed")
        elif isinstance(exc, IngestRefusedError | IngestCancelledError):
            # Right not to be written (a newer upload, a delete), or stopped by someone.
            self._record(sent.name, "skipped")
        elif ingest_outage(exc):
            sent.failures += 1
            sent.error = exc
            self._again.append(sent)
        else:
            self._fail(sent, self._message(exc))

    @staticmethod
    def _message(exc: BaseException | None) -> str:
        return job_error_message(exc) if isinstance(exc, Exception) else "indexing failed"

    def _fail(self, sent: _Sent, reason: str) -> None:
        self._record(sent.name, "failed", f"{sent.name}: {reason}")

    def _record(self, name: str, result: str, problem: str | None = None) -> None:
        self._count(result, problem)
        if self._progress is not None:
            self._progress.ended(name, result, problem)

    def _count(self, result: str, problem: str | None) -> None:
        if result == "indexed":
            self.status.indexed += 1
        elif result == "skipped":
            self.status.skipped += 1
        else:
            self.status.failed += 1
        if problem:
            self.status.note(problem)

    def _wait_out(self, failed: list[_Sent]) -> bool:
        """Wait until Qdrant and the embedding model answer; False when the import was
        cancelled. ``ImportPausedError`` after OUTAGE_WAIT_SECONDS."""

        status = self.status
        deadline = time.monotonic() + OUTAGE_WAIT_SECONDS
        # A moment even when they answer: longer each time the same documents failed.
        tries = max((sent.failures for sent in failed), default=1)
        delay = min(FIRST_WAIT_SECONDS * 2 ** (tries - 1), LONGEST_WAIT_SECONDS)
        try:
            while True:
                if status.cancel.wait(delay):
                    return False
                away = self._queue.ingest_service.unavailable()
                if away is None:
                    return True
                for sent in failed:
                    sent.failures = 0  # nothing to do with the documents
                if status.waiting_for is None:
                    logger.warning("Import %r is waiting: %s.", status.name, away)
                status.waiting_for = f"{away}: waiting for it, then the import goes on by itself"
                if time.monotonic() >= deadline:
                    raise ImportPausedError(away)
                delay = min(delay * 2, LONGEST_WAIT_SECONDS)
        finally:
            status.waiting_for = None

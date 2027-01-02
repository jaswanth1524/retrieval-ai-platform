"""Keeps the registers (api/registers.py) up with their documents: a pass a minute reads
the new and changed ones, at most REGISTER_DOCUMENTS_PER_PASS of them, since each costs
model calls nobody is waiting for.

A document is read once for what it holds. One that can't be read is tried a few times;
when nothing can be read (the model or Qdrant is down) no try counts, and the passes
wait, longer each time. Runs take question slots as background batches do, so a person
asking comes first.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from litellm.exceptions import Timeout as LiteLLMTimeout

from api.admission import Release
from api.background import BackgroundLoop
from api.backoff import doubled_wait
from api.batch_jobs import BATCH_YIELD_SECONDS
from api.embeddings import EmbeddingError
from api.errors import is_vector_store_unavailable, public_error_message
from api.extraction_types import ExtractionField, ExtractionRow
from api.generation import GenerationConfigError, GenerationError
from api.qdrant_schema import CollectionSchemaError, VectorStoreUnavailableError
from api.registers import Register, RegisterRow, RegisterStore, rows_now, to_read
from api.repository import DocumentMetadata
from api.reranking import RerankingError
from api.retrieval import RetrievalError, RetrievalPayloadError
from api.run_coordination import QuestionAbandoned, wait_for_slot

logger = logging.getLogger(__name__)

# How often the loop looks for documents to read.
CHECK_INTERVAL_SECONDS = 60.0
# After an outage, doubled while it lasts.
PAUSE_SECONDS = 60.0
MAX_PAUSE_SECONDS = 3600.0
# Documents failing one after the other are taken for an outage too.
FAILURES_IN_A_ROW = 2


@dataclass(frozen=True)
class RegisterWorkspace:
    """A workspace as a pass reads it: what it lists, and how one of its documents is
    read (its name, the fields, and whether to stop)."""

    documents: Callable[[], Mapping[str, DocumentMetadata]]
    read: Callable[[str, Sequence[ExtractionField], Callable[[], bool]], ExtractionRow]


@dataclass(frozen=True)
class _Task:
    register: Register
    workspace: RegisterWorkspace
    row: RegisterRow


def is_outage(exc: BaseException) -> bool:
    """Whether no other document could have been read either: not a document the model
    refused, or ran out of time on."""

    if isinstance(exc, GenerationError) and not isinstance(exc, GenerationConfigError):
        cause = exc.__cause__
        if isinstance(cause, LiteLLMTimeout):
            return False
        return getattr(cause, "status_code", None) not in (400, 413, 422)
    if isinstance(exc, RetrievalPayloadError):
        return False
    return is_vector_store_unavailable(exc) or isinstance(
        exc,
        (
            GenerationConfigError,
            EmbeddingError,
            RetrievalError,
            RerankingError,
            VectorStoreUnavailableError,
            CollectionSchemaError,
        ),
    )


class RegisterUpdates(BackgroundLoop):
    """``run_once`` is one pass (tests call it directly). ``workspace_for`` gives a
    workspace, or None when it is gone."""

    def __init__(
        self,
        store: RegisterStore,
        workspace_for: Callable[[str], RegisterWorkspace | None],
        take_slot: Callable[[], Release | None],
        *,
        per_pass: int,
        interval: float = CHECK_INTERVAL_SECONDS,
        yield_seconds: float = BATCH_YIELD_SECONDS,
    ) -> None:
        super().__init__("docrag-registers", interval, "Updating the registers failed.", logger)
        self._store = store
        self._workspace_for = workspace_for
        self._take_slot = take_slot
        self._per_pass = per_pass
        self._yield_seconds = yield_seconds
        self._outages = 0
        self._paused_until = 0.0
        # Which register's turn it is.
        self._turn = 0

    def run_pass(self) -> int:
        return self.run_once()

    def resume(self) -> None:
        """Look now, whatever pause an outage had set."""

        self._paused_until = 0.0
        self.wake()

    def run_once(self) -> int:
        """Read what is due; how many documents were read."""

        if self._store.now() < self._paused_until:
            return 0
        read = failed_in_a_row = 0
        tasks = self._due()
        for number, task in enumerate(tasks[: self._per_pass]):
            if number:
                # For a batch, or a person's next question, to take the slot.
                self._stop.wait(self._yield_seconds)
            if self._stop.is_set():
                break
            try:
                self._read(task)
            except QuestionAbandoned:
                break
            except Exception as exc:  # noqa: BLE001 - one document's failure is its own
                if self._stop.is_set():
                    # The server closing under the call is no failure of the document's.
                    break
                failed_in_a_row += 1
                if self._failed(task, exc) or failed_in_a_row >= FAILURES_IN_A_ROW:
                    self._pause()
                    break
                continue
            read += 1
            failed_in_a_row = self._outages = 0
        self._turn += 1
        if read:
            logger.info("Registers: %d documents read, %d left.", read, len(tasks) - read)
        return read

    def _due(self) -> list[_Task]:
        """The documents to read, one of each register in turn, so a large one doesn't
        keep the others waiting."""

        now = self._store.now()
        queues: list[list[_Task]] = []
        found: dict[str, tuple[RegisterWorkspace, Mapping[str, DocumentMetadata]] | None] = {}
        for register in self._store.all():
            if register.workspace not in found:
                found[register.workspace] = self._listed(register.workspace)
            here = found[register.workspace]
            if here is None:
                continue
            workspace, listing = here
            rows = rows_now(register, self._store.rows(register.id, values=False), listing)
            due = [_Task(register, workspace, row) for row in rows if to_read(row, now)]
            # One that failed before goes after those never tried.
            queues.append(sorted(due, key=lambda task: task.row.stored.retry_at))
        if not queues:
            return []
        first = self._turn % len(queues)
        turns = itertools.zip_longest(*queues[first:], *queues[:first])
        return [task for turn in turns for task in turn if task is not None]

    def _listed(self, name: str) -> tuple[RegisterWorkspace, Mapping[str, DocumentMetadata]] | None:
        try:
            workspace = self._workspace_for(name)
            return None if workspace is None else (workspace, workspace.documents())
        except Exception as exc:  # noqa: BLE001 - another workspace may well be readable
            logger.warning(
                "Registers: workspace %r can't be listed: %s",
                name or "default",
                public_error_message(exc),
            )
            return None

    def _read(self, task: _Task) -> None:
        filename, listed = task.row.filename, task.row.content or ""
        release = wait_for_slot(self._take_slot, self._stop)
        try:
            row = task.workspace.read(filename, task.register.fields, self._stop.is_set)
        finally:
            release()
        if not row.values:
            # Deleted before it was its turn.
            return
        self._store.save_read(task.register.id, row, listed)
        # Deleted while it was read: its row was removed before this one was written.
        if filename not in task.workspace.documents():
            self._store.forget_row(task.register.id, filename)

    def _failed(self, task: _Task, exc: Exception) -> bool:
        """Note why; whether it is an outage."""

        outage = is_outage(exc)
        why = public_error_message(exc)
        self._store.save_failure(
            task.register.id, task.row.filename, task.row.content or "", why, counts=not outage
        )
        logger.warning(
            "Register %s: '%s' couldn't be read: %s", task.register.id, task.row.filename, why
        )
        return outage

    def _pause(self) -> None:
        wait = doubled_wait(PAUSE_SECONDS, self._outages, MAX_PAUSE_SECONDS)
        self._outages += 1
        self._paused_until = self._store.now() + wait
        logger.warning("Registers: documents can't be read; trying again in %.0f s.", wait)

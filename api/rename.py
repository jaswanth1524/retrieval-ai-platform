"""Give an indexed document another name.

A name is part of every passage (it is embedded with its text, and citations and ids are
made from it), so a rename indexes the stored original again under the new name and
deletes the old document last. A stop part way leaves both, never neither.

What belongs to the document comes along: its tags, upload time, source URL and refresh
interval, earlier versions, and its place in scheduled questions and registers. What
only refers to it doesn't: old answers keep the old name in their citations, which no
longer open.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from collections.abc import Callable
from pathlib import PurePosixPath
from threading import Lock

from fastapi import HTTPException

from api.audit import audit
from api.corpus import bump_corpus_generation
from api.document_names import FilenameConflictError, refuse_near_duplicate_name
from api.document_ops import (
    admit_from_store,
    original_is_outdated,
    original_still_stored,
    require_raw_store,
    source_of,
)
from api.documents import DocumentNotFoundError, UnsupportedDocumentError, validate_document_name
from api.ingest_jobs import IngestQueue
from api.ingestion import (
    ClosedForWorkError,
    IngestionError,
    filename_write_lock,
    ingest_sequencer,
)
from api.original_details import record_details
from api.raw_documents import RawDocumentStore
from api.registers import RegisterStore
from api.repository import DocumentMetadata, VectorRepository
from api.scheduled_questions import ScheduleStore
from api.schemas import DocumentJobAcceptedResponse
from api.settings import AppSettings
from api.url_refresh_state import RefreshStateStore
from api.workspaces import WorkspaceClosingError, document_key, workspace_of

logger = logging.getLogger(__name__)


def rename_document(
    name: str,
    wanted: str,
    repository: VectorRepository,
    settings: AppSettings,
    queue: IngestQueue,
    raw_store: RawDocumentStore | None,
    *,
    refresh_state: RefreshStateStore | None = None,
    schedules: ScheduleStore | None = None,
    registers: RegisterStore | None = None,
) -> DocumentJobAcceptedResponse:
    """Start the job that makes the stored document ``name`` into ``wanted``.
    ``POST /documents/{f}/rename``."""

    store = require_raw_store(raw_store, "Renaming")
    new = validate_document_name(wanted.strip())
    if new == name:
        raise HTTPException(status_code=409, detail=f"'{name}' already has that name.")
    _refuse_another_type(name, new)
    meta = repository.document_metadata(settings, name)
    if meta is None:
        raise DocumentNotFoundError(f"No indexed document named '{name}'.")
    if meta.watched_from is not None:
        raise HTTPException(
            status_code=409,
            detail=f"'{name}' comes from a watched folder, which would add it again under its "
            "old name. Rename the file there: the new name is indexed at the next scan.",
        )
    taken = (set(repository.filename_metadata(settings)) | store.stored_names()) - {name}
    if new in taken:
        raise HTTPException(
            status_code=409, detail=f"There is already a document named '{new}'; nothing changed."
        )
    # The document itself too: "report.md" and "Report.md" may be one file on this disk.
    try:
        refuse_near_duplicate_name(new, [name, *taken])
    except FilenameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    identity = store.identity(name)  # before the read: what the bytes are
    content = admit_from_store(
        repository,
        settings,
        queue,
        name,
        store.size(name),
        lambda: store.read(name),
        f"No stored original of '{name}' to index under another name. Upload the file "
        "with the name it should have.",
    )
    if original_is_outdated(repository, settings, store, name, meta):
        raise HTTPException(
            status_code=409,
            detail=f"The stored original of '{name}' is not the version that is indexed: "
            "renaming it would bring the old text back. Upload the current file with the "
            "name it should have.",
        )

    move = _Move(repository, settings, store, name, new, refresh_state, schedules, registers)
    move.admit()
    source = source_of(meta)
    try:
        accepted = queue.enqueue(
            filename=new,
            content=content,
            raw_store=store,
            uploaded_at=meta.uploaded_at,
            precondition=original_still_stored(store, name, identity),
            tags=meta.tags,
            # Set outright: the new name has no interval stored to carry over.
            source=dataclasses.replace(source, carry_refresh=False) if source else None,
            kind="rename",
            absent=lambda: (
                repository.content_identity(settings, new) is None and store.path(new) is None
            ),
            then=move.finish(hashlib.sha256(content).hexdigest()),
            on_release=move.release,
        )
    except BaseException:
        move.release()
        raise
    audit(
        "document.rename",
        workspace=workspace_of(settings),
        filename=name,
        renamed_to=new,
        job_id=accepted.job_id,
    )
    return accepted


def _refuse_another_type(name: str, new: str) -> None:
    old_type, new_type = (PurePosixPath(each).suffix.lower() for each in (name, new))
    if old_type != new_type:
        raise UnsupportedDocumentError(
            f"The new name must end in '{old_type}' too: how a file is read depends on it."
        )


class _Move:
    """The second half of a rename: once ``new`` is indexed, ``name`` goes. ``name`` is
    held (no re-index, refresh or second rename of it starts) until the job ends."""

    def __init__(
        self,
        repository: VectorRepository,
        settings: AppSettings,
        store: RawDocumentStore,
        name: str,
        new: str,
        refresh_state: RefreshStateStore | None,
        schedules: ScheduleStore | None,
        registers: RegisterStore | None,
    ) -> None:
        self._repository, self._settings, self._store = repository, settings, store
        self._name, self._new = name, new
        self._refresh_state = refresh_state
        self._referring = [store for store in (schedules, registers) if store is not None]
        self._key = document_key(settings, name)
        self._new_key = document_key(settings, new)
        self._sequence = 0
        self._held = Lock()

    def admit(self) -> None:
        try:
            sequence = ingest_sequencer.admit_if_idle(self._key)
        except ClosedForWorkError as exc:
            raise WorkspaceClosingError(exc.group) from None
        if sequence is None:
            raise HTTPException(
                status_code=409,
                detail=f"'{self._name}' is already being indexed; wait for that job to finish.",
            )
        self._sequence = sequence
        self._held.acquire()

    def release(self) -> None:
        # Once, however many call it (the job, its queue, a refused request).
        try:
            self._held.release()
        except RuntimeError:
            return
        ingest_sequencer.release(self._key)

    def finish(self, digest: str) -> Callable[[bool], list[str]]:
        """What the job runs once the new name is indexed; its warnings. ``kept``: the
        new name's original is stored."""

        def then(kept: bool) -> list[str]:
            if not kept:
                self._take_back()
            try:
                return self._replace_old(digest)
            except Exception as exc:
                logger.exception("Could not finish renaming %r to %r.", self._name, self._new)
                raise IngestionError(
                    f"'{self._new}' is indexed, but '{self._name}' could not be removed: both "
                    "are there. Delete the one you don't want."
                ) from exc

        return then

    def _take_back(self) -> None:
        """No room for the original under its new name: the only stored copy stays with
        the old one, and so does the document."""

        with filename_write_lock(self._new_key):
            self._repository.delete_filename(self._settings, self._new)
        self._changed(self._new)
        raise IngestionError(
            f"The original couldn't be stored under the new name (is the disk full?): "
            f"'{self._name}' keeps its name."
        )

    def _changed(self, *names: str) -> None:
        bump_corpus_generation(list(names), collection=self._settings.qdrant_collection)

    def _replace_old(self, digest: str) -> list[str]:
        name, new = self._name, self._new
        # Both locks at once, always old then new: neither name can be part of another
        # rename until this job ends, so no second one waits the other way round.
        with filename_write_lock(self._key):
            now = self._repository.document_metadata(self._settings, name)
            replaced = ingest_sequencer.superseded_by(self._key, self._sequence) == "upload"
            if replaced or (now is not None and now.content_sha256 not in (None, digest)):
                return [
                    f"'{name}' was uploaded again while it was being renamed. Both are kept: "
                    f"the new upload as '{name}', the version before it as '{new}'."
                ]
            with filename_write_lock(self._new_key):
                if now is not None:
                    self._bring_changes(now)
                self._store.move_versions(name, new)
                record_details(self._repository, self._settings, self._store, new)
            self._repository.delete_filename(self._settings, name)
            ingest_sequencer.mark_applied(self._key, self._sequence, deleted=True)
            self._changed(name, new)
            try:
                self._store.delete(name)
            except OSError:
                # The document is gone; the consistency check lists what is left of it.
                logger.exception("Could not remove the stored original of %r.", name)
        self._follow()
        return []

    def _bring_changes(self, now: DocumentMetadata) -> None:
        """Tags and a refresh interval set on the old name while the new was indexed."""

        copied = self._repository.document_metadata(self._settings, self._new)
        if copied is None:
            return
        if set(copied.tags) != set(now.tags):
            self._repository.set_tags(self._settings, self._new, now.tags)
        if now.source_url and copied.source_refresh_minutes != now.source_refresh_minutes:
            self._repository.set_source_details(
                self._settings,
                self._new,
                now.source_etag,
                now.source_last_modified,
                now.source_refresh_minutes,
            )

    def _follow(self) -> None:
        """What is kept elsewhere about the document, under its new name. Best effort:
        the rename has happened."""

        collection = self._settings.qdrant_collection
        try:
            if self._refresh_state is not None:
                state = self._refresh_state.get_all(collection).get(self._name)
                if state is not None:
                    self._refresh_state.record(collection, self._new, state)
                    self._refresh_state.forget(collection, [self._name])
            for store in self._referring:
                store.rename_document(workspace_of(self._settings), self._name, self._new)
        except Exception:  # noqa: BLE001 - see above
            logger.warning(
                "Renamed %r to %r, but not everywhere it is referred to.",
                self._name,
                self._new,
                exc_info=True,
            )

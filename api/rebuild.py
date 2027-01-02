"""Index every stored original that has no document (``POST /admin/rebuild``,
``docrag rebuild``): the way back from a lost index — a wiped Qdrant volume, a
collection rebuilt for another embedding setup, a data directory moved to a new machine.

Runs as a background import (``api/imports.py``): one at a time, fed to the indexing
queue as room frees, followed and cancelled through ``/documents/imports``. Each
document comes back with the tags, upload time, source and watched folder kept beside
its original (``api/original_details.py``); an original from before those were kept is
indexed as a plain upload. One a restart cut off goes on at the next start: a marker beside
the originals says it hasn't been through all of them (``RawDocumentStore.begin_rebuild``).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable

from fastapi import HTTPException

from api.document_names import indexing_now
from api.documents import DocumentError, normalize_tags
from api.import_feed import ImportFeed, OnEnd
from api.imports import BackgroundImport
from api.imports import start as start_import
from api.ingest_jobs import IngestQueue
from api.ingestion import IngestRefusedError
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.restore import _source, _uploaded_at, _watched_from
from api.schemas import DocumentJobAcceptedResponse
from api.settings import AppSettings
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)


def originals_to_rebuild(
    repository: VectorRepository, settings: AppSettings, raw_store: RawDocumentStore
) -> list[str]:
    """Stored originals with no document, indexed or on its way (read from the index
    now, not the cached listing)."""

    repository.forget_listing(settings)
    indexed = set(repository.filename_metadata(settings))
    return sorted(raw_store.stored_names() - indexed - indexing_now(settings))


def _tags(details: dict[str, object]) -> tuple[str, ...] | None:
    """The tags recorded beside the original; None when none were (an original from
    before details were kept): its front matter's then apply, as at its upload."""

    if "tags" not in details:
        return None
    raw = details["tags"]
    if not isinstance(raw, list):
        return ()
    try:
        return normalize_tags([tag for tag in raw if isinstance(tag, str)])
    except DocumentError:
        return ()


def _queue_one(
    queue: IngestQueue,
    name: str,
    content: bytes,
    details: dict[str, object],
    still_absent: Callable[[str], None],
    on_end: OnEnd,
) -> DocumentJobAcceptedResponse:
    return queue.enqueue(
        filename=name,
        content=content,
        # Already stored, byte-identical: a re-save that failed would delete it.
        raw_store=None,
        uploaded_at=_uploaded_at(details.get("uploaded_at")),
        precondition=lambda: still_absent(name),
        tags=_tags(details),
        source=_source(details),
        watched_from=_watched_from(details, name),
        kind="rebuild",
        on_end=on_end,
    )


def rebuild(
    names: list[str],
    repository: VectorRepository,
    settings: AppSettings,
    raw_store: RawDocumentStore,
    queue: IngestQueue,
    status: BackgroundImport,
) -> bool:
    """Queue each of ``names`` from its original, waiting for room in the queue, and see
    their jobs end; False when it stopped before the last."""

    def still_absent(name: str) -> None:
        if repository.content_identity(settings, name) is not None:
            raise IngestRefusedError(f"'{name}' was indexed while the rebuild ran; left as it is.")

    feed = ImportFeed(queue, status)
    stopped = False
    for name in names:
        size = raw_store.size(name)
        if size is None:  # deleted since the list was read
            status.skipped += 1
            continue
        if not feed.room(size):
            break
        content = raw_store.read(name)
        if content is None:
            status.skipped += 1
            continue
        try:
            feed.send(
                name,
                len(content),
                functools.partial(
                    _queue_one, queue, name, content, raw_store.details(name), still_absent
                ),
            )
        except HTTPException as exc:
            status.failed += 1
            status.note(f"{name}: {exc.detail}")
            # Still no room after a few tries: on to the next. Anything else (the workspace
            # is being deleted) ends the rebuild.
            if exc.status_code != 503:
                stopped = True
                break
    feed.finish()
    return not stopped and not status.cancel.is_set()


def start_rebuild(
    names: list[str],
    repository: VectorRepository,
    settings: AppSettings,
    raw_store: RawDocumentStore,
    queue: IngestQueue,
    *,
    resumed: bool = False,
) -> BackgroundImport:
    """``rebuild`` as a background import, remembered beside the originals until it has
    been through all of them (or someone cancels it)."""

    raw_store.begin_rebuild()
    unfinished = False

    def run(status: BackgroundImport) -> None:
        nonlocal unfinished
        unfinished = True  # an error, or a refusal, leaves the rest without a document
        whole = rebuild(names, repository, settings, raw_store, queue, status)
        unfinished = not whole and not status.cancel.is_set()

    def cleanup() -> None:
        if not unfinished:
            raw_store.end_rebuild()

    return start_import(
        "rebuild",
        f"{len(names)} originals",
        workspace_of(settings),
        str(settings.qdrant_collection),
        run,
        cleanup=cleanup,
        resumable=True,
        resumed=resumed,
    )

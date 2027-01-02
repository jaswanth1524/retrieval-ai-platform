"""What a restart picks up again (jobs, imports, rebuilds), and lost indexes."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from api import lost_index
from api.audit import audit
from api.dependencies import (
    get_audit_log,
    get_chat_history_store,
    get_embedding_provider,
    get_feedback_store,
    get_ingest_backlog,
    get_ingest_executor,
    get_ingest_job_store,
    get_qdrant_client,
    get_share_store,
    get_token_counter,
    get_workspace_settings_store,
    raw_store_for,
)
from api.document_ops import (
    enqueue_refetched,
    refuse_if_replaced,
    reindex_from_original,
    retry_refusal,
)
from api.documents import normalize_tags
from api.embeddings import EmbeddingError
from api.imports import forget as forget_import
from api.imports import leftover, spool_directory
from api.notify import notify
from api.rebuild import originals_to_rebuild, start_rebuild
from api.repository import VectorRepository
from api.routes import backup as backup_routes
from api.routes import documents_write as documents_write_routes
from api.routes import migrate as migrate_routes
from api.settings import AppSettings
from api.startup.targets import workspace_target
from api.url_fetch import fetch_document, fetch_slots
from api.workspaces import (
    list_workspaces,
    settings_for,
    workspace_of,
)

logger = logging.getLogger(__name__)


def requeue_interrupted_jobs(
    settings: AppSettings, stop: threading.Event | None = None
) -> list[str]:
    """Start again, once, each re-index and URL fetch the last restart cut off
    (REQUEUE_INTERRUPTED_JOBS; the sqlite job store remembers which they were): the new
    jobs' ids. Uploads are resumed by ``api.startup.uploads`` and imports by
    ``resume_imports``; version restores can't be (their bytes weren't kept). A job that
    can't be queued now is logged and left failed, for its Retry."""

    interrupted = getattr(get_ingest_job_store(), "interrupted_at_open", ())
    if not interrupted:
        return []
    if not _qdrant_answers(stop):
        logger.warning(
            "Qdrant is unreachable: %d interrupted job(s) left failed, for their Retry.",
            len(interrupted),
        )
        return []
    store = get_ingest_job_store()
    repository = VectorRepository(get_qdrant_client())
    token_counter = get_token_counter()
    started: list[str] = []
    for job_id in interrupted:
        job = store.get(job_id)
        if job is None or job.kind not in ("reindex", "url") or retry_refusal(job) is not None:
            continue
        try:
            workspace_settings = (
                settings_for(settings, job.workspace) if job.workspace else settings
            )
            target = workspace_target(workspace_settings, repository, token_counter)
            queue = target.queue
            if queue is None:  # pragma: no cover - workspace_target always builds one
                continue
            if job.kind == "reindex":
                accepted = reindex_from_original(
                    job.filename, repository, workspace_settings, queue, target.raw_store
                )
            else:
                if not settings.url_ingest_enabled or job.source_url is None:
                    continue
                meta = repository.document_metadata(workspace_settings, job.filename)
                refuse_if_replaced(job, meta)
                with fetch_slots:
                    fetched = fetch_document(
                        job.source_url,
                        workspace_settings,
                        # Without its folders, as a refresh (documents_url.py).
                        filename=job.filename.rpartition("/")[2],
                        has_room=queue.backlog.has_room,
                    )
                accepted = enqueue_refetched(
                    job,
                    repository,
                    workspace_settings,
                    queue,
                    target.raw_store,
                    fetched,
                    meta,
                )
        except Exception as exc:  # noqa: BLE001 - one job's failure must not stop the rest
            logger.warning(
                "Could not start the interrupted %s of %r again: %s", job.kind, job.filename, exc
            )
            continue
        audit(
            "job.retry",
            workspace=job.workspace,
            job_id=job.id,
            filename=job.filename,
            new_job_id=accepted.job_id,
            scheduled=True,
        )
        started.append(accepted.job_id)
    if started:
        logger.info("Started %d job(s) a restart had cut off again.", len(started))
    return started


# How long cut-off imports and jobs wait for a Qdrant still starting (a host reboot starts both at
# once). Under RESUME_WAIT_SECONDS, which the lost-index check waits for them.
QDRANT_WAIT_SECONDS = 240.0


def _qdrant_answers(stop: threading.Event | None) -> bool:
    """Whether Qdrant answers within QDRANT_WAIT_SECONDS."""

    stop = stop or threading.Event()
    deadline = time.monotonic() + QDRANT_WAIT_SECONDS
    while not stop.is_set():
        try:
            get_qdrant_client().get_collections()
        except Exception:  # noqa: BLE001 - still starting
            if time.monotonic() >= deadline:
                return False
            stop.wait(2.0)
        else:
            return True
    return False


def resume_imports(settings: AppSettings, stop: threading.Event | None = None) -> list[str]:
    """Run again each background import a restart cut off (IMPORT_SPOOL_DIR keeps its
    file and a record of what it was; a rebuild leaves a mark beside the originals): the
    new imports' ids. One whose workspace is gone, or whose file is bad, is dropped with
    its file and logged; while Qdrant doesn't answer they are all kept for the next
    start."""

    directory = spool_directory(settings.import_spool_dir)
    return [
        *(_resume_spooled(settings, directory, stop) if directory is not None else []),
        *_resume_rebuilds(settings, stop),
    ]


def _resume_rebuilds(settings: AppSettings, stop: threading.Event | None) -> list[str]:
    """The rebuilds a restart cut off, started again for what still has no document."""

    if not settings.raw_document_dir:
        return []
    default = raw_store_for(settings)
    unfinished = default is not None and default.rebuild_unfinished()
    if not (unfinished or settings.workspaces_enabled) or not _qdrant_answers(stop):
        return []
    started: list[str] = []
    repository = VectorRepository(get_qdrant_client())
    candidates = [settings]
    if settings.workspaces_enabled:
        candidates += [
            settings_for(settings, name)
            for name in list_workspaces(get_qdrant_client(), settings.qdrant_collection)
        ]
    for each in candidates:
        label = workspace_of(each) or "default"
        try:
            store = raw_store_for(each)
            if store is None or not store.rebuild_unfinished():
                continue
            names = originals_to_rebuild(repository, each, store)
            if not names:
                store.end_rebuild()
                continue
            repository.ensure_writable(each)
            target = workspace_target(each, repository, get_token_counter())
            assert target.queue is not None
            started.append(
                start_rebuild(names, repository, each, store, target.queue, resumed=True).id
            )
        except Exception:  # noqa: BLE001 - its mark stays: tried again at the next start
            logger.warning("Could not resume the rebuild of workspace %r.", label, exc_info=True)
            continue
        logger.info("Resumed the rebuild of workspace %r after a restart.", label)
    return started


def _resume_spooled(
    settings: AppSettings, directory: Path, stop: threading.Event | None
) -> list[str]:
    started: list[str] = []
    leftovers = leftover(directory)
    if not leftovers:
        return started
    # Before any of them starts: every failure below removes the import's file.
    if not _qdrant_answers(stop):
        logger.warning(
            "Qdrant is unreachable: %d interrupted import(s) kept for the next start.",
            len(leftovers),
        )
        return started
    repository = VectorRepository(get_qdrant_client())
    token_counter = get_token_counter()
    for record_path, record, spool in leftovers:
        kind, name = str(record.get("kind")), str(record.get("name") or "import")
        workspace = str(record.get("workspace") or "")

        def drop(record_path: Path = record_path, spool: Path | None = spool) -> None:
            forget_import(record_path)
            if spool is not None:
                spool.unlink(missing_ok=True)

        try:
            target_settings = settings_for(settings, workspace) if workspace else settings
            target = workspace_target(target_settings, repository, token_counter)
            assert target.queue is not None
            if kind == "archive" and spool is not None:
                raw_tags = record.get("tags")
                tags = (
                    normalize_tags([tag for tag in raw_tags if isinstance(tag, str)])
                    if isinstance(raw_tags, list)
                    else None
                )
                status_id = documents_write_routes.start_archive_import(
                    spool,
                    name,
                    repository,
                    target_settings,
                    target.queue,
                    target.raw_store,
                    tags,
                    record=record_path,
                    resumed=True,
                    keep_paths=record.get("keep_paths") is True,
                ).id
            elif kind == "restore":
                stored = record.get("stored")
                path = (
                    backup_routes._stored_backup(target_settings, str(stored)) if stored else spool
                )
                if path is None:
                    raise ValueError("its record names no file")
                status_id = (
                    backup_routes._restore_in_background(
                        path,
                        name,
                        repository,
                        target_settings,
                        target.queue,
                        target.raw_store,
                        get_feedback_store(),
                        cleanup=drop,
                        source=str(stored) if stored else None,
                        record=record_path,
                        resumed=True,
                        # A restore of chosen documents resumes as one.
                        only=_only(record.get("only")),
                    ).import_id
                    or ""
                )
            elif kind == "migrate" and spool is not None:
                status_id = migrate_routes.start_migrate_import(
                    spool,
                    name,
                    migrate_routes.get_server(
                        settings,
                        get_qdrant_client(),
                        repository,
                        get_embedding_provider(),
                        token_counter,
                        get_ingest_job_store(),
                        get_ingest_executor(),
                        get_ingest_backlog(),
                    ),
                    get_feedback_store(),
                    get_workspace_settings_store(),
                    get_share_store(settings),
                    get_audit_log(),
                    get_chat_history_store(settings),
                    record=record_path,
                    resumed=True,
                )[0].id
            else:
                raise ValueError(f"unknown kind {kind!r}")
        except EmbeddingError as exc:
            # The model can't be loaded now: nothing wrong with the import, whose file is
            # the server's only copy.
            logger.warning(
                "Could not resume the %s import %r; kept for the next start: %s", kind, name, exc
            )
            continue
        except Exception as exc:  # noqa: BLE001 - one bad leftover must not stop the rest
            logger.warning("Could not resume the %s import %r: %s", kind, name, exc)
            drop()
            continue
        logger.info("Resumed the %s import %r after a restart.", kind, name)
        started.append(status_id)
    return started


def _only(value: object) -> frozenset[str] | None:
    """A resumed restore's chosen documents (its record's ``only``), if any."""

    return frozenset(str(n) for n in value) if isinstance(value, list) and value else None


def check_for_lost_index(settings: AppSettings, reported: set[str] | None = None) -> list[str]:
    """``find_lost_indexes``, never raising: it runs on its own thread."""

    try:
        return find_lost_indexes(settings, reported)
    except Exception:  # noqa: BLE001 - advice only; readiness reports what is down
        logger.warning("Could not check the indexes against their originals.", exc_info=True)
        return []


# How often the lost-index check runs again after startup: an index wiped while the
# server runs (or a Qdrant not up yet at boot) used to go unnoticed until a restart.
LOST_INDEX_CHECK_SECONDS = 15 * 60


# How long the first lost-index check waits for cut-off imports to resume.
RESUME_WAIT_SECONDS = 300.0


def watch_for_lost_index(
    settings: AppSettings, stop: threading.Event, resumed: threading.Event | None = None
) -> None:
    """``check_for_lost_index`` at startup, then every LOST_INDEX_CHECK_SECONDS until
    ``stop``; each loss is reported (and rebuilt) once, until the index is back.
    ``resumed`` is set once the imports a restart cut off are running again: a restore
    resumed is filling the index, and a rebuild started beside it raced it."""

    if resumed is not None:
        # In steps, so a shutdown during startup ends this before it can start a rebuild.
        deadline = time.monotonic() + RESUME_WAIT_SECONDS
        while not resumed.wait(min(1.0, max(0.0, deadline - time.monotonic()))):
            if stop.is_set() or time.monotonic() >= deadline:
                break
    if stop.is_set():
        return
    reported: set[str] = set()
    check_for_lost_index(settings, reported)
    while not stop.wait(LOST_INDEX_CHECK_SECONDS):
        check_for_lost_index(settings, reported)


def find_lost_indexes(settings: AppSettings, reported: set[str] | None = None) -> list[str]:
    """Each workspace whose index holds no document while its originals are kept (a
    wiped Qdrant volume, a collection rebuilt by hand) is reported (``index_lost``),
    and with AUTO_REBUILD_LOST_INDEX rebuilt from those originals in the background.
    The workspaces found. Only the listing and the originals store are read: the
    embedding model and an indexing queue are built for a rebuild alone.

    ``reported`` (the periodic check's memory): a workspace already reported isn't
    reported or rebuilt again until its index is seen holding documents; one with an
    import (a rebuild, a restore) still running is left to it."""

    client = get_qdrant_client()
    repository = VectorRepository(client)
    candidates = [settings]
    missing: list[str] = []
    if settings.workspaces_enabled:
        missing = lost_index.lost_workspaces(client, settings)
        names = list_workspaces(client, settings.qdrant_collection)
        candidates += [settings_for(settings, name) for name in sorted({*names, *missing})]
    lost: list[str] = []
    for workspace_settings in candidates:
        label = workspace_of(workspace_settings) or "default"
        # The whole check and any rebuild per workspace: one's error (a store that
        # can't be read, a collection that can't be written) leaves the rest checked.
        try:
            found: lost_index.LostIndex | None
            if label in missing:
                names = lost_index.missing_originals(settings, label)
                found = lost_index.LostIndex(workspace_settings, names, missing=True)
            else:
                store = raw_store_for(workspace_settings)
                found = lost_index.emptied_index(repository, workspace_settings, store)
                told = {label, f"{label}\x1fnotified"} & (reported or set())
                if told and found is None and repository.filename_metadata(workspace_settings):
                    assert reported is not None
                    reported -= told  # it is back: a second loss is told again
            if found is not None:
                lost.append(label)
                _report_lost_index(found, repository, reported)
        except Exception:  # noqa: BLE001 - one workspace's check; the rest go on
            logger.warning("Could not check workspace %r for a lost index.", label, exc_info=True)
    lost_index.remember(client, lost)
    return lost


def _report_lost_index(
    found: lost_index.LostIndex, repository: VectorRepository, reported: set[str] | None
) -> None:
    label, names, workspace_settings = found.label, found.originals, found.settings
    notified = f"{label}\x1fnotified"
    # Reported once (``notified``), but done with (``label``) only once its rebuild has
    # started: one that failed to start (Qdrant away for a moment) used to be marked
    # done first, and was never tried again until a restart.
    if reported is not None and label in reported:
        return
    quiet = reported is not None and notified in reported
    if not quiet:
        logger.warning(
            "Workspace %r has %d stored originals and no indexed document: its index looks lost.",
            label,
            len(names),
        )
    rebuilding = bool(workspace_settings.auto_rebuild_lost_index)
    action = (
        "it is being rebuilt from them now (AUTO_REBUILD_LOST_INDEX)"
        if rebuilding
        else f"rebuild it with `docrag rebuild{f' {label}' if found.missing else ''}` or "
        "POST /admin/rebuild"
    )
    # Told first: a rebuild that fails to start must not keep the loss quiet.
    if not quiet:
        notify(
            "index_lost",
            f"Workspace '{label}' has {len(names)} stored originals and no indexed "
            f"document: its index looks lost; {action}.",
        )
        if reported is not None:
            reported.add(notified)
    if rebuilding:
        try:
            target = workspace_target(workspace_settings, repository, get_token_counter())
            queue, store = target.queue, target.raw_store
            assert queue is not None and store is not None
            if found.missing:
                repository.bring_back(workspace_settings)
            else:
                repository.ensure_writable(workspace_settings)
            start_rebuild(names, repository, workspace_settings, store, queue)
        except Exception:  # noqa: BLE001 - tried again at the next check
            logger.warning(
                "Could not start rebuilding workspace %r; trying again at the next check.",
                label,
                exc_info=True,
            )
            return
    if reported is not None:
        reported.add(label)

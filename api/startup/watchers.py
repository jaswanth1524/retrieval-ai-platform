"""The watched folders, the bucket and the mailbox."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

from api.audit import audit
from api.dependencies import (
    get_embedding_provider,
    get_ingest_backlog,
    get_ingest_executor,
    get_ingest_job_store,
    get_qdrant_client,
    get_token_counter,
    raw_store_for,
)
from api.document_names import (
    indexing_now,
    known_filenames,
    refuse_near_duplicate_name,
)
from api.document_ops import (
    delete_indexed_document,
)
from api.ingest_jobs import (
    JOB_CANCELLED_ERROR,
    OUTAGE_ERROR_TYPES,
    IngestQueue,
)
from api.ingest_service import IngestService
from api.repository import VectorRepository
from api.settings import AppSettings
from api.storage import require_free_space
from api.watch import (
    FolderWatcher,
    WatchedJob,
    WatchSource,
)
from api.workspaces import (
    WorkspaceError,
    settings_for,
    validate_name,
    workspace_exists,
    workspace_of,
)

logger = logging.getLogger(__name__)


def watch_target(settings: AppSettings, setting: str = "WATCH_WORKSPACE") -> AppSettings:
    """The settings of the workspace WATCH_DIR indexes into (WATCH_WORKSPACE; the app's
    own for the default). A bad name, or a workspace with workspaces off, stops startup
    with the ``setting`` it came from named — rather than a watcher quietly indexing
    somewhere else."""

    name = settings.watch_workspace.strip()
    if not name:
        return settings
    if not settings.workspaces_enabled:
        raise RuntimeError(f"{setting} needs WORKSPACES_ENABLED=true.")
    try:
        # Reserved names too: "default" here would make a workspace called "default",
        # not use the default one (leave the setting empty for that).
        validate_name(name, new=True)
    except WorkspaceError as exc:
        raise RuntimeError(f"{setting}: {exc}") from exc
    return settings_for(settings, name)


def start_s3_watcher(settings: AppSettings) -> FolderWatcher:
    """Start indexing S3_BUCKET into S3_WORKSPACE (api/s3_source.py): a watcher whose
    source is the bucket, with S3_*'s settings in place of WATCH_*'s."""

    from api.s3_source import S3Source

    bucket = settings.model_copy(
        update={
            "watch_workspace": settings.s3_workspace,
            "watch_include": settings.s3_include,
            "watch_exclude": settings.s3_exclude,
            "watch_interval_seconds": settings.s3_interval_seconds,
            "watch_delete_missing": settings.s3_delete_missing,
            "watch_keep_paths": settings.s3_keep_paths,
        }
    )
    source = S3Source(bucket)
    return start_folder_watcher(bucket, source=source, workspace_setting="S3_WORKSPACE")


def start_imap_watcher(settings: AppSettings) -> FolderWatcher:
    """Start indexing IMAP_FOLDER into IMAP_WORKSPACE (api/imap_source.py): a watcher whose
    source is the mailbox, with IMAP_*'s settings in place of WATCH_*'s."""

    from api.imap_source import ImapSource

    mailbox = settings.model_copy(
        update={
            "watch_workspace": settings.imap_workspace,
            # A folder's patterns (*.pdf) would leave out every message.
            "watch_include": "",
            "watch_exclude": "",
            "watch_interval_seconds": settings.imap_interval_seconds,
            "watch_delete_missing": settings.imap_delete_missing,
            "watch_keep_paths": False,
        }
    )
    return start_folder_watcher(
        mailbox, source=ImapSource(mailbox), workspace_setting="IMAP_WORKSPACE"
    )


def start_folder_watcher(
    settings: AppSettings,
    source: WatchSource | None = None,
    workspace_setting: str = "WATCH_WORKSPACE",
) -> FolderWatcher:
    """Start indexing WATCH_DIR into WATCH_WORKSPACE (api/watch.py), or ``source`` (a
    bucket or a mailbox) into it."""

    target = watch_target(settings, workspace_setting)
    repository = VectorRepository(get_qdrant_client())
    if target is not settings:
        # Named in the configuration, so made here if it doesn't exist yet (a request
        # never creates a workspace by naming it).
        name = workspace_of(target)
        if not workspace_exists(get_qdrant_client(), settings.qdrant_collection, name):
            logger.info("Creating workspace %r for %s.", name, workspace_setting)
        repository.ensure_writable(target, create_workspace=True)
    # The same store requests use for that workspace (one per process, not a second).
    raw_store = raw_store_for(target)
    settings = target
    # What its documents are marked as indexed from: only those are its to delete.
    folder = source.owner if source is not None else str(Path(settings.watch_dir).resolve())

    @functools.cache
    def service() -> IngestService:
        # Made for the first file, on the watcher's thread: it needs the embedding models,
        # and loading them here kept the whole server from answering meanwhile.
        return IngestService(
            repository,
            get_embedding_provider(),
            settings,
            get_token_counter(),
            watched_from=folder,
        )

    def list_indexed() -> dict[str, float | None]:
        metadata = repository.filename_metadata(settings)
        # A write cut off part way left the new time on the passages it did write: read as
        # current, the rest of the file was never indexed. (One being written now isn't.)
        busy = indexing_now(settings)
        return {
            name: None if meta.incomplete and name not in busy else meta.uploaded_at
            for name, meta in metadata.items()
        }

    def list_owned() -> set[str]:
        # Indexed from this folder in an earlier run: still the watcher's to delete
        # when the file is gone, though this run hasn't seen it (deleted while the
        # API was down).
        metadata = repository.filename_metadata(settings)
        return {name for name, meta in metadata.items() if meta.watched_from == folder}

    def enqueue(filename: str, content: bytes, mtime: float) -> str:
        # As an upload is: nothing more kept on a nearly full disk (a 507, which the
        # watcher waits out like a full backlog).
        require_free_space(settings, settings.raw_document_dir)
        if raw_store is not None:
            # As an upload is: with originals stored, Report.pdf and report.pdf would
            # overwrite each other's original on a case-insensitive disk. The
            # FilenameConflictError is logged by the watcher and the file skipped.
            refuse_near_duplicate_name(filename, known_filenames(repository, settings))
        queue = IngestQueue(
            get_ingest_job_store(), get_ingest_executor(), get_ingest_backlog(), service()
        )
        accepted = queue.enqueue(
            filename=filename,
            content=content,
            raw_store=raw_store,
            # The file's mtime, not the time the job runs: it is how the watcher tells
            # an indexed document is this exact version of the file (api/watch.py).
            uploaded_at=mtime,
            # A file only touched (or copied over with the same bytes) isn't re-embedded:
            # its document just takes the new mtime.
            dedupe=True,
            kind="watch",
        )
        audit(
            "document.upload",
            workspace=workspace_of(settings),
            filename=filename,
            size=len(content),
            job_id=accepted.job_id,
            source="watch",
        )
        return accepted.job_id

    def job_lookup(job_id: str) -> WatchedJob | None:
        job = get_ingest_job_store().get(job_id)
        if job is None:
            return None
        return WatchedJob(
            job.state,
            job.error,
            job.error == JOB_CANCELLED_ERROR,
            # The file itself is the problem: retrying the same bytes can't help.
            permanent=job.error_type == "document",
            outage=job.error_type in OUTAGE_ERROR_TYPES,
        )

    def delete(filename: str) -> None:
        delete_indexed_document(repository, settings, raw_store, filename)

    watcher = FolderWatcher(
        settings,
        list_indexed,
        enqueue,
        delete,
        job_lookup,
        list_owned=list_owned,
        source=source,
    )
    watcher.start()
    return watcher

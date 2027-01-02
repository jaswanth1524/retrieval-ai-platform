"""Document write routes: upload, preview, add from URL, refresh, re-index, version restore,
delete, tags and refresh settings."""

from __future__ import annotations

import functools
import hashlib
import logging
import lzma
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import IO, Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from api import waiting_uploads
from api.audit import audit
from api.corpus import bump_corpus_generation
from api.dependencies import (
    get_register_store,
    get_schedule_store,
    get_url_refresh_state_store,
    require_full_key,
)
from api.document_names import (
    FilenameConflictError,
    indexing_now,
    known_filenames,
    refuse_near_duplicate_name,
    stored_filename,
)
from api.document_ops import (
    admit_from_store,
    delete_indexed_document,
    reindex_from_original,
    reindex_stale,
    require_raw_store,
    source_of,
)
from api.documents import (
    SUPPORTED_EXTENSIONS,
    DocumentError,
    DocumentNotFoundError,
    chunk_sections,
    normalize_tags,
    validate_document_name,
    validate_upload_filename,
)
from api.import_feed import ImportFeed
from api.imports import (
    BackgroundImport,
    ImportProgress,
    ProgressPart,
    forget,
    remember,
    spool_directory,
    spool_upload,
)
from api.imports import start as start_import
from api.ingest_jobs import IngestQueue, backlog_full_error
from api.ingestion import IngestRefusedError, filename_write_lock, measured_embed_rate
from api.original_details import record_details
from api.parse_isolation import parse_with_limit
from api.raw_documents import RawDocumentStore
from api.registers import RegisterStore
from api.rename import rename_document
from api.repository import VectorRepository
from api.routes.deps import (
    IngestQueueDep,
    RawDocumentStoreDep,
    SettingsDep,
    TokenCounterDep,
    VectorRepositoryDep,
)
from api.routes.documents_common import _preview_slots
from api.scheduled_questions import ScheduleStore
from api.schemas import (
    REQUEST_FILENAME_MAX_CHARS,
    ArchiveSkipResponse,
    ArchiveUploadResponse,
    DocumentDeleteResponse,
    DocumentJobAcceptedResponse,
    DocumentPreviewResponse,
    DocumentRefreshSettingsRequest,
    DocumentRefreshSettingsResponse,
    DocumentReindexAllResponse,
    DocumentRenameRequest,
    DocumentTagsRequest,
    DocumentTagsResponse,
    PreviewChunkResponse,
)
from api.settings import AppSettings
from api.storage import require_free_space, require_import_room
from api.upload import read_upload_within_limit
from api.url_refresh_state import RefreshStateStore
from api.workspaces import document_key, workspace_of
from api.zip_safety import member_name, open_zip, too_many_entries

logger = logging.getLogger("api.routes.documents")

router = APIRouter()


@router.post(
    "/documents",
    response_model=DocumentJobAcceptedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "With stored originals, the name differs from an existing "
            "document's only by letter case or accents; with if_absent, a document of "
            "that name is indexed already; or the collection was built for another "
            "embedding setup and still holds documents."
        }
    },
)
async def upload_document(
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
    file: Annotated[UploadFile, File()],
    tags: Annotated[
        list[str] | None,
        Form(
            description="Tags to give the document (replacing any it has). Giving tags "
            "re-indexes the same bytes rather than leaving them as indexed.",
        ),
    ] = None,
    name: Annotated[
        str | None,
        Form(
            max_length=REQUEST_FILENAME_MAX_CHARS,
            description="The name to store the document under, when it isn't the "
            "file's own: it may carry folders (reports/2024/q1.pdf). Without it the "
            "file's base name is used, as always.",
        ),
    ] = None,
    if_absent: Annotated[
        bool,
        Form(
            description="Refuse (409) instead of replacing when a document of this name "
            "is indexed already: checking first and then uploading left a window in "
            "which another upload of the name was replaced.",
        ),
    ] = False,
) -> DocumentJobAcceptedResponse:
    # Rejected here, not in the background job: an unusable name or type used to
    # be accepted with a 202 and only fail once the client polled the job.
    filename = (
        validate_document_name(name) if name else validate_upload_filename(file.filename or "")
    )
    given_tags = normalize_tags(tags) if tags else None
    # 409 now, as /reindex and /import do, rather than a 202 for a job that can
    # only fail on a collection built for another embedding setup.
    await run_in_threadpool(repository.ensure_writable, settings)
    require_free_space(settings, settings.raw_document_dir)
    if raw_store is not None or if_absent:
        known = await run_in_threadpool(known_filenames, repository, settings)
        if if_absent and filename in known:
            raise HTTPException(
                status_code=409,
                detail=f"'{filename}' is already indexed; nothing was changed.",
            )
        if raw_store is not None:
            try:
                refuse_near_duplicate_name(filename, known)
            except FilenameConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    # The multipart parser has already spooled the part and knows its size: a full
    # backlog refuses it before it is read into memory, not after (enqueue_ingest
    # still makes the real reservation).
    if file.size is not None and not queue.backlog.has_room(file.size):
        raise backlog_full_error()
    content = await read_upload_within_limit(file, int(settings.max_upload_bytes))
    # job_store.create is a sqlite INSERT under JOB_STORE_BACKEND=sqlite; off the
    # event loop so it can't stall other in-flight requests.
    accepted = await run_in_threadpool(
        queue.enqueue,
        filename=filename,
        content=content,
        raw_store=raw_store,
        tags=given_tags,
        # The same bytes again (a re-upload, a file sent twice): left as indexed —
        # unless tags were given, which the ingest has to write.
        dedupe=True,
        # if_absent: checked again where the job is admitted (the check above came
        # before the body was read, and another upload of the name could land between).
        absent=(
            (lambda: filename not in repository.filename_metadata(settings)) if if_absent else None
        ),
        keep_in=waiting_uploads.directory_for(settings),
    )
    await run_in_threadpool(
        audit,
        "document.upload",
        workspace=workspace_of(settings),
        filename=filename,
        size=len(content),
        job_id=accepted.job_id,
        **({"tags": list(given_tags)} if given_tags else {}),
    )
    return accepted


# A zip of documents, each indexed as its own (as if uploaded one by one, with the same
# tags): the folder a team keeps, in one request. Members are named by their base name;
# a name met twice, an unsupported type, a hidden file or one over MAX_UPLOAD_BYTES is
# skipped and said so. Nothing in the zip is ever extracted to disk.
@router.post(
    "/documents/archive",
    response_model=ArchiveUploadResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={400: {"description": "Not a zip, or one past MAX_ARCHIVE_MEMBERS."}},
)
def upload_archive(
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
    file: Annotated[UploadFile, File()],
    tags: Annotated[list[str] | None, Form(description="Tags for every document.")] = None,
    background: Annotated[
        bool,
        Form(
            description="Import in the background: every document is queued as room "
            "frees (none deferred); follow it with GET /documents/imports/{import_id}."
        ),
    ] = False,
    keep_paths: Annotated[
        bool,
        Form(
            description="Name each document by its path in the zip (reports/2024/q1.pdf) "
            "instead of its base name, so same-named files in different folders all "
            "come in."
        ),
    ] = False,
) -> ArchiveUploadResponse:
    given_tags = normalize_tags(tags) if tags else None
    repository.ensure_writable(settings)
    require_free_space(settings, settings.raw_document_dir)
    # Before the zip's directory is read into memory: a few hundred documents, with
    # room for the entries skipped silently (folders, __MACOSX, dotfiles).
    if too_many_entries(file.file, int(settings.max_archive_members) * _ENTRIES_PER_DOCUMENT):
        raise HTTPException(
            status_code=400,
            detail=f"The zip lists far more entries than {settings.max_archive_members} "
            "documents could need (MAX_ARCHIVE_MEMBERS); split it.",
        )
    if background:
        return _archive_in_background(
            repository, settings, queue, raw_store, file, given_tags, keep_paths
        )
    try:
        archive = open_zip(file.file)
    except (zipfile.BadZipFile, OSError) as exc:
        raise HTTPException(status_code=400, detail="That file isn't a zip archive.") from exc
    with archive:
        members = _archive_members(archive, settings)
        jobs, skipped, deferred = _queue_archive_members(
            archive,
            members,
            repository,
            settings,
            queue,
            raw_store,
            given_tags,
            keep_paths=keep_paths,
        )
    _audit_archive(
        settings, file.filename or "", given_tags, len(jobs), len(skipped), len(deferred)
    )
    return ArchiveUploadResponse(jobs=jobs, skipped=skipped, deferred=deferred)


def _audit_archive(
    settings: AppSettings,
    name: str,
    tags: tuple[str, ...] | None,
    queued: int,
    skipped: int,
    deferred: int,
    **extra: object,
) -> None:
    audit(
        "document.upload",
        workspace=workspace_of(settings),
        source="archive",
        archive=name,
        queued=queued,
        skipped=skipped,
        deferred=deferred,
        **({"tags": list(tags)} if tags else {}),
        **extra,
    )


# Zip entries allowed per document of MAX_ARCHIVE_MEMBERS (a Finder zip has two per
# file, plus folders).
_ENTRIES_PER_DOCUMENT = 20


def _archive_members(archive: zipfile.ZipFile, settings: AppSettings) -> list[zipfile.ZipInfo]:
    """The zip's file members; 400 past MAX_ARCHIVE_MEMBERS."""

    members = [info for info in archive.infolist() if not info.is_dir()]
    # Counted without what is skipped silently (a Finder zip carries a __MACOSX entry
    # for every file): the cap is on documents.
    counted = [info for info in members if not _silently_skipped(info)]
    if len(counted) > int(settings.max_archive_members):
        raise HTTPException(
            status_code=400,
            detail=f"The zip has more than {settings.max_archive_members} files "
            "(MAX_ARCHIVE_MEMBERS); split it.",
        )
    return members


def _queue_archive_members(
    archive: zipfile.ZipFile,
    members: list[zipfile.ZipInfo],
    repository: VectorRepository,
    settings: AppSettings,
    queue: IngestQueue,
    raw_store: RawDocumentStore | None,
    given_tags: tuple[str, ...] | None,
    status: BackgroundImport | None = None,
    *,
    keep_paths: bool = False,
    progress: ProgressPart | None = None,
) -> tuple[list[DocumentJobAcceptedResponse], list[ArchiveSkipResponse], list[str]]:
    """Queue ``members``: (jobs, skipped, deferred). With ``status`` (a background
    import) a full queue is waited out instead of deferring the rest, the import's
    counts follow along to the end of its jobs, and a cancel stops it between
    documents. ``progress`` is what an earlier run of it had done."""

    limit = int(settings.max_upload_bytes)
    budget = int(settings.max_import_bytes)
    jobs: list[DocumentJobAcceptedResponse] = []
    skipped: list[ArchiveSkipResponse] = []
    deferred: list[str] = []

    def skip(name: str, reason: str) -> None:
        skipped.append(ArchiveSkipResponse(name=name, reason=reason))
        if status is not None:
            status.skipped += 1
            status.note(f"{name}: {reason}")

    # No end to the tries at queueing a document: a zip waits for as long as it takes.
    feed = ImportFeed(queue, status, progress, attempts=None) if status is not None else None

    def listed() -> set[str]:
        return set(known_filenames(repository, settings)) if raw_store is not None else set()

    known = feed.steady(listed) if feed is not None else listed()
    done = progress.results() if progress is not None else {}
    # Only after a restart: hours may lie between, and what was uploaded or deleted in
    # them is newer than the zip.
    before = progress.began() if progress is not None else None
    if feed is not None and progress is not None and before is None:
        names = {_member_base(info, keep_paths)[1] for info in members}
        progress.begin(feed.steady(lambda: _indexed_hashes(names, repository, settings)))
    seen: set[str] = set()
    for info in members:
        if status is not None and status.cancel.is_set():
            break
        shown, base = _member_base(info, keep_paths)
        reason = _archive_skip_reason(info, base, seen, limit)
        if reason is None:
            try:
                name = (
                    validate_document_name(base) if keep_paths else validate_upload_filename(base)
                )
            except DocumentError as exc:
                reason = str(exc)
            else:
                if name in done:
                    seen.add(base.casefold())
                    continue
                try:
                    if raw_store is not None:
                        refuse_near_duplicate_name(name, known)
                except FilenameConflictError as exc:
                    reason = str(exc)
        if reason is not None:
            if reason:  # hidden files and folders' metadata are skipped silently
                skip(shown, reason)
            continue
        seen.add(base.casefold())
        if feed is not None:
            if not feed.room(info.file_size):
                break
        elif deferred or not queue.backlog.has_room(info.file_size):
            deferred.append(name)
            continue
        try:
            with archive.open(info) as handle:
                content = handle.read(limit + 1)
        except (
            zipfile.BadZipFile,
            zlib.error,
            lzma.LZMAError,
            EOFError,
            OSError,  # a damaged bzip2 member
            RuntimeError,
            NotImplementedError,
        ):
            skip(shown, "It is damaged.")
            continue
        # The header's size isn't trusted: what it expands to is counted — only for
        # a member that is kept (one past the limit is skipped, not budgeted).
        if len(content) <= limit:
            budget -= len(content)
        if len(content) > limit or budget < 0:
            skip(shown, "Too large (MAX_UPLOAD_BYTES, or the zip past MAX_IMPORT_BYTES).")
            continue
        send = functools.partial(
            queue.enqueue,
            filename=name,
            content=content,
            raw_store=raw_store,
            tags=given_tags,
            dedupe=True,
        )
        try:
            if feed is None:
                accepted = send()
            else:
                if before is not None and name in before:
                    send.keywords["precondition"] = functools.partial(
                        _refuse_if_changed, repository, settings, name, before[name], content
                    )
                sent = feed.send(name, len(content), lambda on_end, send=send: send(on_end=on_end))  # type: ignore[misc]
                if sent is None:  # cancelled
                    break
                accepted = sent
        except HTTPException as exc:
            if exc.status_code == 503:
                deferred.append(name)
            else:
                skip(shown, str(exc.detail))
            continue
        known.add(name)
        jobs.append(accepted)
    if feed is not None:
        feed.finish()
    return jobs, skipped, deferred


def _member_base(info: zipfile.ZipInfo, keep_paths: bool) -> tuple[str, str]:
    """A member's name as shown, and what its document would be named: its base name, or
    with ``keep_paths`` its whole path in the zip."""

    shown = member_name(info)
    path = shown.replace("\\", "/").lstrip("/")
    return shown, path if keep_paths else PurePosixPath(path).name


def _indexed_hashes(
    names: set[str], repository: VectorRepository, settings: AppSettings
) -> dict[str, str | None]:
    """The content hash each of ``names`` is indexed with (None: not indexed). Left out:
    one being indexed now, and one whose passages don't agree on a hash."""

    busy = indexing_now(settings)
    indexed = repository.filename_metadata(settings)
    return {
        name: indexed[name].content_sha256 if name in indexed else None
        for name in names - busy
        if name not in indexed or indexed[name].content_sha256 is not None
    }


def _refuse_if_changed(
    repository: VectorRepository,
    settings: AppSettings,
    name: str,
    before: str | None,
    content: bytes,
) -> None:
    """Checked under the document's lock, for an import that goes on after a restart: a
    document uploaded or deleted since the import began stays as it is now."""

    found = repository.content_identity(settings, name)
    now = found[0] if found is not None else None
    if now == before or now == hashlib.sha256(content).hexdigest():
        return
    raise IngestRefusedError(
        f"'{name}' was changed since the import of the zip began; left as it is."
    )


def _archive_in_background(
    repository: VectorRepository,
    settings: AppSettings,
    queue: IngestQueue,
    raw_store: RawDocumentStore | None,
    file: UploadFile,
    given_tags: tuple[str, ...] | None,
    keep_paths: bool = False,
) -> ArchiveUploadResponse:
    """Spool the zip, check it, and queue its documents on the import thread."""

    directory = spool_directory(settings.import_spool_dir)
    require_import_room(settings)
    require_free_space(settings, directory or tempfile.gettempdir())
    return spool_and_start(
        file.file,
        file.filename or "archive.zip",
        directory,
        repository,
        settings,
        queue,
        raw_store,
        given_tags,
        keep_paths,
    )


def spool_and_start(
    source: IO[bytes],
    name: str,
    directory: Path | None,
    repository: VectorRepository,
    settings: AppSettings,
    queue: IngestQueue,
    raw_store: RawDocumentStore | None,
    given_tags: tuple[str, ...] | None,
    keep_paths: bool,
) -> ArchiveUploadResponse:
    """Copy a zip (uploaded, or fetched from a URL) into ``directory``, record it there
    so a restart can resume it (IMPORT_SPOOL_DIR), and start its background import."""

    spool = spool_upload(source, "docrag-import-", directory)
    record = None
    if directory is not None:
        try:
            record = remember(
                directory,
                {
                    "kind": "archive",
                    "name": name,
                    "workspace": workspace_of(settings),
                    "tags": list(given_tags) if given_tags is not None else None,
                    "keep_paths": keep_paths,
                },
                spool,
            )
        except BaseException:
            # A record that can't be written (a full disk) left the spooled zip behind,
            # with nothing to resume or remove it, as /import already handled.
            spool.unlink(missing_ok=True)
            raise
    started = start_archive_import(
        spool,
        name,
        repository,
        settings,
        queue,
        raw_store,
        given_tags,
        record=record,
        keep_paths=keep_paths,
    )
    return ArchiveUploadResponse(jobs=[], skipped=[], deferred=[], import_id=started.id)


def start_archive_import(
    spool: Path,
    name: str,
    repository: VectorRepository,
    settings: AppSettings,
    queue: IngestQueue,
    raw_store: RawDocumentStore | None,
    given_tags: tuple[str, ...] | None,
    *,
    record: Path | None = None,
    resumed: bool = False,
    keep_paths: bool = False,
) -> BackgroundImport:
    """Queue a spooled zip's documents on the import thread (a request's, or one a
    restart cut off: ``record`` is what lets the next start run it again). A file that
    isn't a zip is a 400, with the spool removed."""

    def cleanup() -> None:
        spool.unlink(missing_ok=True)
        forget(record)

    try:
        with open_zip(spool) as archive:
            _archive_members(archive, settings)
    except (zipfile.BadZipFile, OSError) as exc:
        cleanup()
        raise HTTPException(status_code=400, detail="That file isn't a zip archive.") from exc
    except HTTPException:
        cleanup()
        raise

    def run(status: BackgroundImport) -> None:
        with zipfile.ZipFile(spool) as archive:
            members = _archive_members(archive, settings)
            jobs, skipped, _ = _queue_archive_members(
                archive,
                members,
                repository,
                settings,
                queue,
                raw_store,
                given_tags,
                status,
                keep_paths=keep_paths,
                progress=ImportProgress.beside(record).of(""),
            )
        _audit_archive(settings, name, given_tags, len(jobs), len(skipped), 0, import_id=status.id)

    return start_import(
        "archive",
        name,
        workspace_of(settings),
        str(settings.qdrant_collection),
        run,
        cleanup=cleanup,
        resumable=record is not None,
        resumed=resumed,
    )


def _silently_skipped(info: zipfile.ZipInfo) -> bool:
    """Hidden files, files in hidden folders (.git, .obsidian: a watched folder leaves
    them out too) and macOS folder metadata: not documents, skipped without a word."""

    parts = PurePosixPath(info.filename.replace("\\", "/")).parts
    hidden = any(part.startswith(".") and part != ".." for part in parts)
    return not parts or hidden or "__MACOSX" in parts


def _archive_skip_reason(
    info: zipfile.ZipInfo, base: str, seen: set[str], limit: int
) -> str | None:
    """Why a zip member isn't indexed ("" for one skipped without a word: hidden files,
    macOS folder metadata), or None to index it."""

    if _silently_skipped(info):
        return ""
    if PurePosixPath(base).suffix.lower() not in SUPPORTED_EXTENSIONS:
        return "Not a supported document type."
    if base.casefold() in seen:
        return "Another file in the zip has the same name."
    if info.file_size > limit:
        return "Larger than MAX_UPLOAD_BYTES."
    return None


PREVIEW_FIRST_CHUNKS = 20


PREVIEW_SECTION_LABELS = 100


# How a file would be indexed — its sections, passages and the first of them — without
# indexing anything: to check a parser's take on a scanned PDF or a spreadsheet before
# uploading. The parse runs as an upload's does (in a child process, PARSE_TIMEOUT_
# SECONDS); nothing is embedded, stored or queued.
@router.post(
    "/documents/preview",
    response_model=DocumentPreviewResponse,
    dependencies=[Depends(require_full_key)],
    responses={
        400: {"description": "An unsupported, unreadable or empty file."},
        429: {"description": "Too many previews are running; try again in a moment."},
    },
)
async def preview_document(
    settings: SettingsDep,
    token_counter: TokenCounterDep,
    file: Annotated[UploadFile, File()],
) -> DocumentPreviewResponse:
    filename = validate_upload_filename(file.filename or "")
    if not _preview_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Too many previews are running. Try again in a moment.",
            headers={"Retry-After": "5"},
        )
    try:
        content = await read_upload_within_limit(file, int(settings.max_upload_bytes))
        sections = await run_in_threadpool(parse_with_limit, filename, content, settings)
        chunks = await run_in_threadpool(chunk_sections, sections, settings, token_counter)
    finally:
        _preview_slots.release()
    labels = list(dict.fromkeys(section.section for section in sections))
    rate = measured_embed_rate()
    limit = int(settings.max_chunks_per_document)
    return DocumentPreviewResponse(
        filename=filename,
        section_count=len(sections),
        chunk_count=len(chunks),
        estimated_seconds=round(len(chunks) / rate, 1) if rate else None,
        over_chunk_limit=bool(limit) and len(chunks) > limit,
        page_count=max((chunk.page_end or chunk.page for chunk in chunks), default=1),
        section_labels=labels[:PREVIEW_SECTION_LABELS],
        first_chunks=[
            PreviewChunkResponse(
                ordinal=chunk.ordinal,
                page=chunk.page,
                page_end=chunk.page_end,
                section=chunk.section,
                text=chunk.text,
            )
            for chunk in chunks[:PREVIEW_FIRST_CHUNKS]
        ],
    )


# Puts an earlier version back: it is indexed as an upload of those bytes would be,
# and the version replaced is kept in its turn.
@router.post(
    "/documents/{filename:path}/versions/{version}/restore",
    response_model=DocumentJobAcceptedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "The document is already being indexed, originals aren't "
            "kept (RAW_DOCUMENT_DIR), or the index was built for another embedding setup."
        }
    },
)
def restore_document_version(
    filename: str,
    version: str,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentJobAcceptedResponse:
    store = require_raw_store(raw_store)
    name = stored_filename(filename)
    # The restored version is saved as the current original once indexed.
    require_free_space(settings, settings.raw_document_dir)
    # The same admission as a re-index: never alongside a job for the same document,
    # and sized against the backlog before the bytes are read.
    content = admit_from_store(
        repository,
        settings,
        queue,
        name,
        store.version_size(name, version),
        lambda: store.read_version(name, version),
        f"No version '{version}' of '{name}'.",
    )
    meta = repository.document_metadata(settings, name)
    accepted = queue.enqueue(
        filename=name,
        content=content,
        raw_store=store,
        # An earlier version of a fetched document still came from that URL; a refresh
        # brings the current one back — a full fetch, since the stored validators
        # describe the version being replaced.
        source=source_of(meta, validators=False) if meta is not None else None,
        kind="restore",
        alone=True,
    )
    audit(
        "document.version_restore",
        workspace=workspace_of(settings),
        filename=name,
        version=version,
        job_id=accepted.job_id,
    )
    return accepted


# Re-chunks and re-embeds a document from its stored original (RAW_DOCUMENT_DIR),
# so a chunking/embedding change applies without the user re-uploading. Same job
# flow as an upload: 202 + a job id to poll.
@router.post(
    "/documents/reindex",
    response_model=DocumentReindexAllResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
)
def reindex_stale_documents(
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
    token_counter: TokenCounterDep,
) -> DocumentReindexAllResponse:
    store = require_raw_store(raw_store)
    outcome = reindex_stale(repository, settings, queue, store, token_counter)
    audit(
        "document.reindex_stale",
        workspace=workspace_of(settings),
        queued=len(outcome.jobs),
        deferred=len(outcome.deferred),
        in_progress=len(outcome.in_progress),
        failed=len(outcome.failed),
        no_original=len(outcome.no_original),
        originals_outdated=len(outcome.originals_outdated),
    )
    return DocumentReindexAllResponse(
        jobs=outcome.jobs,
        deferred=outcome.deferred,
        in_progress=outcome.in_progress,
        failed=outcome.failed,
        no_original=outcome.no_original,
        originals_outdated=outcome.originals_outdated,
    )


@router.post(
    "/documents/{filename:path}/reindex",
    response_model=DocumentJobAcceptedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "The document is already being indexed, originals aren't "
            "kept (RAW_DOCUMENT_DIR), the stored original is older than what is indexed, "
            "or the index was built for another embedding setup."
        }
    },
)
def reindex_document(
    filename: str,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentJobAcceptedResponse:
    return reindex_from_original(stored_filename(filename), repository, settings, queue, raw_store)


# Indexed again under the new name, the old one deleted last (api/rename.py): the job's
# result names the new document.
@router.post(
    "/documents/{filename:path}/rename",
    response_model=DocumentJobAcceptedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "The new name is taken, or differs from another only by letter "
            "case; the document is being indexed, or comes from a watched folder; originals "
            "aren't kept (RAW_DOCUMENT_DIR), or the stored one is older than what is indexed."
        }
    },
)
def rename(
    filename: str,
    request: DocumentRenameRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
    refresh_state: Annotated[RefreshStateStore, Depends(get_url_refresh_state_store)],
    schedules: Annotated[ScheduleStore | None, Depends(get_schedule_store)],
    registers: Annotated[RegisterStore | None, Depends(get_register_store)],
) -> DocumentJobAcceptedResponse:
    return rename_document(
        stored_filename(filename),
        request.new_name,
        repository,
        settings,
        queue,
        raw_store,
        refresh_state=refresh_state,
        schedules=schedules,
        registers=registers,
    )


@router.delete(
    "/documents/{filename:path}",
    response_model=DocumentDeleteResponse,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "A newer upload of the document was indexed after this "
            "delete was requested; it was kept."
        }
    },
)
def delete_document(
    filename: str,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentDeleteResponse:
    # A stored name may carry folders (reports/2024/q1.pdf: ``{filename:path}``);
    # stored_filename 404s any name normalize_document_name would change.
    #
    # Same lock the ingest path takes: snapshot-then-delete is a read-modify-write,
    # so without it a delete landing between a concurrent ingest's upsert and its
    # stale-cleanup would remove the points that ingest just wrote, and the ingest
    # would still report success. The raw copy (when stored) is removed under the
    # same lock, or a deleted document's original bytes would accumulate forever.
    filename = stored_filename(filename)
    deleted = delete_indexed_document(repository, settings, raw_store, filename)
    return DocumentDeleteResponse(filename=filename, points_deleted=deleted)


# Payload-only: no re-embedding, so it is instant even for a large document.
@router.patch(
    "/documents/{filename:path}/tags",
    response_model=DocumentTagsResponse,
    dependencies=[Depends(require_full_key)],
)
def set_document_tags(
    filename: str,
    request: DocumentTagsRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentTagsResponse:
    filename = stored_filename(filename)
    tags = normalize_tags(request.tags)
    # Under the filename lock ingest also reads tags under (ingest_chunks'
    # carry_tags), so a re-upload in flight either sees this change or runs after
    # it and carries it over — it never writes the tags from before it.
    with filename_write_lock(document_key(settings, filename)):
        # A count, not a scroll of every point id just to see whether there is one.
        if repository.chunk_count_for_filename(settings, filename) == 0:
            raise DocumentNotFoundError(f"No indexed document named '{filename}'.")
        repository.set_tags(settings, filename, tags)
        record_details(repository, settings, raw_store, filename)
    bump_corpus_generation([filename], collection=settings.qdrant_collection)
    audit("document.tags", workspace=workspace_of(settings), filename=filename, tags=list(tags))
    return DocumentTagsResponse(filename=filename, tags=list(tags))


# A fetched document's own refresh interval; payload-only, like tags.
@router.patch(
    "/documents/{filename:path}/refresh-settings",
    response_model=DocumentRefreshSettingsResponse,
    dependencies=[Depends(require_full_key)],
    responses={404: {"description": "No such document, or it wasn't fetched from a URL."}},
)
def set_document_refresh_settings(
    filename: str,
    request: DocumentRefreshSettingsRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentRefreshSettingsResponse:
    filename = stored_filename(filename)
    # Under the filename lock: a refresh or re-upload in flight writes the setting it
    # read under the same lock, so it can't put back the one from before this.
    with filename_write_lock(document_key(settings, filename)):
        meta = repository.document_metadata(settings, filename)
        if meta is None:
            raise DocumentNotFoundError(f"No indexed document named '{filename}'.")
        if not meta.source_url:
            raise HTTPException(
                status_code=404, detail=f"'{filename}' was uploaded, not fetched from a URL."
            )
        repository.set_source_details(
            settings,
            filename,
            meta.source_etag,
            meta.source_last_modified,
            request.refresh_minutes,
        )
        # Only the listing shows it: no answer depends on the refresh interval.
        repository.refresh_listed(settings, [filename])
        record_details(repository, settings, raw_store, filename)
    audit(
        "document.refresh_settings",
        workspace=workspace_of(settings),
        filename=filename,
        refresh_minutes=request.refresh_minutes,
    )
    return DocumentRefreshSettingsResponse(
        filename=filename, refresh_minutes=request.refresh_minutes
    )

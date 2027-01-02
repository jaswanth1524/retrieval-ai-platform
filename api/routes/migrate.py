"""The whole server as one bundle, and back (api/migrate.py). Full key; every workspace,
whatever ``X-Workspace`` says."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from qdrant_client import QdrantClient
from starlette.background import BackgroundTask
from starlette.types import Receive, Scope, Send

from api.audit import audit
from api.audit_log import AuditLog
from api.chat_history import ChatHistoryStore
from api.chunking import TokenCounter
from api.corpus import bump_corpus_generation
from api.dependencies import (
    get_app_settings,
    get_audit_log,
    get_chat_history_store,
    get_embedding_provider,
    get_register_store,
    get_share_store,
    get_workspace_settings_store,
    raw_store_for,
    require_all_workspaces,
    require_full_key,
)
from api.embeddings import LocalEmbeddingProvider
from api.feedback import FeedbackStore
from api.glossary import glossary_store
from api.imports import (
    BackgroundImport,
    ImportPausedError,
    ImportProgress,
    adopt_upload,
    forget,
    remember,
    spool_directory,
    spool_upload,
)
from api.imports import start as start_import
from api.ingest_jobs import IngestQueue
from api.ingestion import ingest_sequencer
from api.migrate import (
    AUDIT_MEMBER,
    CHATS_MEMBER,
    SHARES_MEMBER,
    MigrateError,
    PackCancelled,
    QdrantSnapshots,
    backup_of,
    can_use_snapshot,
    extra_lines,
    pack,
    read_manifest,
    recover_workspace,
    store_originals,
)
from api.pipeline import IngestService
from api.repository import VectorRepository
from api.routes import backup as backup_routes
from api.routes.deps import (
    FeedbackStoreDep,
    IngestBacklogDep,
    IngestExecutorDep,
    IngestJobStoreDep,
    QdrantClientDep,
    TokenCounterDep,
    VectorRepositoryDep,
)
from api.schemas import (
    MigrateExportStartedResponse,
    MigrateImportResponse,
)
from api.settings import AppSettings
from api.shares import ShareStore
from api.storage import require_free_space, require_import_room
from api.workspace_extras import put_back
from api.workspace_settings import WorkspaceSettingsStore
from api.workspace_target import WorkspaceTarget
from api.workspaces import (
    MAX_WORKSPACES,
    WorkspaceError,
    document_key,
    filename_of,
    list_workspaces,
    settings_for,
    validate_name,
    workspace_of,
)
from api.zip_safety import open_zip, too_many_entries

logger = logging.getLogger("api.routes.documents")

router = APIRouter()

BaseSettingsDep = Annotated[AppSettings, Depends(get_app_settings)]
EmbeddingProviderDep = Annotated[LocalEmbeddingProvider, Depends(get_embedding_provider)]
WorkspaceSettingsStoreDep = Annotated[WorkspaceSettingsStore, Depends(get_workspace_settings_store)]
ShareStoreDep = Annotated[ShareStore | None, Depends(get_share_store)]
AuditLogDep = Annotated[AuditLog | None, Depends(get_audit_log)]
IncludeShares = Annotated[
    bool, Query(description="Also every shared answer (SHARES_ENABLED), links and all.")
]
ChatHistoryStoreDep = Annotated[ChatHistoryStore | None, Depends(get_chat_history_store)]
IncludeChats = Annotated[
    bool, Query(description="Also everyone's saved conversations (CHAT_HISTORY_ENABLED).")
]
IncludeAudit = Annotated[bool, Query(description="Also the audit log (AUDIT_LOG_PATH).")]


def _extras(
    shares: ShareStore | None,
    audit_log: AuditLog | None,
    chats: ChatHistoryStore | None,
    wanted: tuple[bool, bool, bool],
) -> dict[str, Iterator[str]]:
    """The opt-in members asked for; a 400 for one whose store is off here."""

    extras: dict[str, Iterator[str]] = {}
    if wanted[0]:
        if shares is None:
            raise HTTPException(status_code=400, detail="Sharing is off (SHARES_ENABLED).")
        extras[SHARES_MEMBER] = shares.export_lines()
    if wanted[1]:
        if audit_log is None:
            raise HTTPException(status_code=400, detail="The audit log is off (AUDIT_LOG_PATH).")
        extras[AUDIT_MEMBER] = audit_log.export_lines()
    if wanted[2]:
        if chats is None:
            raise HTTPException(
                status_code=400,
                detail="Chat history on the server is off (CHAT_HISTORY_ENABLED).",
            )
        extras[CHATS_MEMBER] = chats.export_lines()
    return extras


def _import_extras(
    bundle: zipfile.ZipFile,
    server: _Server,
    shares: ShareStore | None,
    audit_log: AuditLog | None,
    chats: ChatHistoryStore | None,
    status: BackgroundImport,
) -> None:
    """The bundle's shares and audit events, into the stores this server has on."""

    members = set(bundle.namelist())
    if SHARES_MEMBER in members:
        if shares is None:
            status.note("shared answers left out: sharing is off here (SHARES_ENABLED)")
        else:
            # Only of workspaces this server has now: a share of one left out would
            # open for whoever makes a workspace of that name later.
            here = {"default", *(workspace_of(t.settings) for t in server.targets())}
            taken = sum(
                shares.import_row(row)
                for row in extra_lines(bundle, SHARES_MEMBER)
                if row.get("workspace") in here
            )
            status.note(f"shared answers: {taken} added")
    if CHATS_MEMBER in members:
        if chats is None:
            status.note("chat history left out: it is off here (CHAT_HISTORY_ENABLED)")
        else:
            here = {workspace_of(target.settings) for target in server.targets()}
            taken = sum(
                chats.import_row(row)
                for row in extra_lines(bundle, CHATS_MEMBER)
                if row.get("workspace") in here
            )
            status.note(f"chat history: {taken} conversations added")
    if AUDIT_MEMBER in members:
        if audit_log is None:
            status.note("audit log left out: it is off here (AUDIT_LOG_PATH)")
        else:
            taken = audit_log.import_entries(extra_lines(bundle, AUDIT_MEMBER))
            status.note(f"audit log: {taken} events added")


class _Server:
    """What packing or unpacking needs to reach any workspace of this server."""

    def __init__(
        self,
        settings: AppSettings,
        client: QdrantClient,
        repository: VectorRepository,
        embedding: LocalEmbeddingProvider,
        token_counter: TokenCounter,
        job_store: IngestJobStoreDep,
        executor: IngestExecutorDep,
        backlog: IngestBacklogDep,
    ) -> None:
        self.settings = settings
        self.client = client
        self.repository = repository
        self._embedding = embedding
        self._token_counter = token_counter
        self._queue_parts = (job_store, executor, backlog)

    def target(self, name: str) -> WorkspaceTarget:
        """``name``'s workspace ("" or "default": the default one)."""

        settings = (
            settings_for(self.settings, name) if name and name != "default" else self.settings
        )
        service = IngestService(self.repository, self._embedding, settings, self._token_counter)
        return WorkspaceTarget(
            settings, raw_store_for(settings), IngestQueue(*self._queue_parts, service)
        )

    def targets(self) -> list[WorkspaceTarget]:
        names = [""]
        if self.settings.workspaces_enabled:
            names += list_workspaces(self.client, self.settings.qdrant_collection)
        return [self.target(name) for name in names]

    def snapshots(self) -> QdrantSnapshots:
        return QdrantSnapshots(self.client, self.settings)


def get_server(
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    repository: VectorRepositoryDep,
    embedding: EmbeddingProviderDep,
    token_counter: TokenCounterDep,
    job_store: IngestJobStoreDep,
    executor: IngestExecutorDep,
    backlog: IngestBacklogDep,
) -> _Server:
    return _Server(
        settings, client, repository, embedding, token_counter, job_store, executor, backlog
    )


ServerDep = Annotated[_Server, Depends(get_server)]


def _scratch(settings: AppSettings) -> Path | None:
    """Where the bundle is assembled and read: IMPORT_SPOOL_DIR when set (in Docker
    /tmp is memory), else the system's temp directory (None)."""

    return spool_directory(settings.import_spool_dir)


# Every workspace's documents, versions, tags, sources, ratings and settings, with a
# Qdrant snapshot of each index: one file to move the server with. Written to disk
# first (a snapshot's size isn't known before it is made), then sent.
@router.get(
    "/admin/migrate/export",
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
    responses={409: {"description": "Another export or backup is being written."}},
)
def migrate_export(
    server: ServerDep,
    feedback_store: FeedbackStoreDep,
    own_settings: WorkspaceSettingsStoreDep,
    shares: ShareStoreDep,
    audit_log: AuditLogDep,
    chats: ChatHistoryStoreDep,
    include_shares: IncludeShares = False,
    include_audit: IncludeAudit = False,
    include_chats: IncludeChats = False,
) -> FileResponse:
    settings = server.settings
    extras = _extras(shares, audit_log, chats, (include_shares, include_audit, include_chats))
    directory = _scratch(settings)
    require_free_space(settings, directory or tempfile.gettempdir())
    if not backup_routes._export_running.acquire(blocking=False):
        raise HTTPException(
            status_code=409, detail="Another export or backup is being written; try again."
        )
    try:
        # Inside the try: a scratch folder that can't be written (or a full disk) left
        # the lock held, and every export and backup after it refused until a restart.
        path = _scratch_file(directory)
    except BaseException:
        backup_routes._export_running.release()
        raise
    try:
        manifest = pack(
            settings,
            server.repository,
            server.targets(),
            feedback_store,
            own_settings.get,
            server.snapshots(),
            path,
            extras,
            glossary=glossary_store(settings).get,
        )
    except MigrateError as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        backup_routes._export_running.release()
    audit(
        "admin.migrate_export",
        workspace="",
        workspaces=[entry["name"] for entry in manifest["workspaces"]],
        snapshots=sum(1 for entry in manifest["workspaces"] if entry["snapshot"]),
    )
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return _RemovedAfterSending(
        path,
        media_type="application/zip",
        filename=f"docrag-migrate-{stamp}.zip",
    )


class _RemovedAfterSending(FileResponse):
    """A file sent once, then removed — however the response ends. A background task
    never ran when the client left mid-download, and the bundle (gigabytes) stayed in
    the temp directory."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            Path(self.path).unlink(missing_ok=True)


# Bundles written in the background (POST /admin/migrate/export), by import id: kept
# until the client confirms it has it (DELETE /admin/migrate/export/{id}), or for
# BACKGROUND_EXPORT_KEEP_SECONDS. A download alone removes nothing: the server can't
# know one arrived (a cut connection still "sends" to the end, a buffering proxy reads
# the whole file before its client has any of it). Only the newest is
# kept: each is the whole server, so an older one is never the one wanted, and in the
# stock compose file they sit in a RAM-backed /tmp.
_background_exports: dict[str, tuple[Path, float, str | None]] = {}
_background_lock = threading.Lock()
BACKGROUND_EXPORT_KEEP_SECONDS = 24 * 3600


def _scratch_file(directory: Path | None) -> Path:
    """A new, empty file for a bundle being written."""

    handle = tempfile.NamedTemporaryFile(
        prefix="docrag-migrate-", suffix=".zip", delete=False, dir=directory
    )
    handle.close()
    return Path(handle.name)


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


_NO_BUNDLE = (
    "No finished bundle with that id (still being written, already removed, "
    "replaced by a newer one, or older than a day)."
)


def _forget_export(import_id: str) -> bool:
    with _background_lock:
        found = _background_exports.pop(import_id, None)
    if found is None:
        return False
    found[0].unlink(missing_ok=True)
    return True


def _forget_old_exports(now: float) -> None:
    with _background_lock:
        old = [
            key
            for key, (_, at, _sha) in _background_exports.items()
            if now - at > BACKGROUND_EXPORT_KEEP_SECONDS
        ]
    for key in old:
        _forget_export(key)


def forget_all_exports() -> None:
    """At shutdown: which bundle is which is only remembered here, so after a restart one
    couldn't be downloaded any more, only take up its space (the whole server's data)."""

    with _background_lock:
        kept = list(_background_exports)
    for key in kept:
        _forget_export(key)


def _keep_export(import_id: str, path: Path, sha256: str | None = None) -> None:
    """``path`` as the one bundle kept, removed after BACKGROUND_EXPORT_KEEP_SECONDS
    even when no request comes to notice (a timer, not the next export)."""

    with _background_lock:
        older = list(_background_exports)
        _background_exports[import_id] = (path, time.time(), sha256)
    for key in older:
        _forget_export(key)
    timer = threading.Timer(BACKGROUND_EXPORT_KEEP_SECONDS, _forget_export, args=(import_id,))
    timer.daemon = True
    timer.start()


# The same bundle as GET /admin/migrate/export, written in the background: for a big
# server the GET held the request (and its proxy's timeout) for the whole pack. Follow
# it with GET /documents/imports/{import_id}; once it is done, GET
# /admin/migrate/export/{import_id} downloads it, as often as it takes, and DELETE
# there removes it once it arrived whole.
@router.post(
    "/admin/migrate/export",
    response_model=MigrateExportStartedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
)
def migrate_export_in_background(
    server: ServerDep,
    feedback_store: FeedbackStoreDep,
    own_settings: WorkspaceSettingsStoreDep,
    shares: ShareStoreDep,
    audit_log: AuditLogDep,
    chats: ChatHistoryStoreDep,
    include_shares: IncludeShares = False,
    include_audit: IncludeAudit = False,
    include_chats: IncludeChats = False,
) -> MigrateExportStartedResponse:
    settings = server.settings
    extras = _extras(shares, audit_log, chats, (include_shares, include_audit, include_chats))
    directory = _scratch(settings)
    require_import_room(settings)
    require_free_space(settings, directory or tempfile.gettempdir())
    _forget_old_exports(time.time())

    def run(status: BackgroundImport) -> None:
        if not backup_routes._export_running.acquire(blocking=False):
            status.errored = True
            status.note("Another export or backup was being written; start it again.")
            return
        try:
            path = _scratch_file(directory)
        except BaseException:
            backup_routes._export_running.release()
            raise
        try:
            manifest = pack(
                settings,
                server.repository,
                server.targets(),
                feedback_store,
                own_settings.get,
                server.snapshots(),
                path,
                extras,
                cancel=status.cancel,
                glossary=glossary_store(settings).get,
            )
        except PackCancelled:
            path.unlink(missing_ok=True)
            return
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            backup_routes._export_running.release()
        if status.cancel.is_set():
            path.unlink(missing_ok=True)
            return
        status.note(
            f"ready to download: {path.stat().st_size} bytes, "
            f"{len(manifest['workspaces'])} workspace(s)"
        )
        try:
            sha256 = _sha256_of(path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        _keep_export(status.id, path, sha256)
        audit(
            "admin.migrate_export",
            workspace="",
            workspaces=[entry["name"] for entry in manifest["workspaces"]],
            background=True,
        )

    started = start_import("migrate-export", "server bundle", "", "", run)
    return MigrateExportStartedResponse(import_id=started.id)


@router.get(
    "/admin/migrate/export/{import_id}",
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
    responses={404: {"description": "No finished background export with that id."}},
)
def migrate_export_download(import_id: str) -> FileResponse:
    _forget_old_exports(time.time())
    with _background_lock:
        found = _background_exports.get(import_id)
    if found is None or not found[0].exists():
        raise HTTPException(
            status_code=404,
            detail=_NO_BUNDLE,
        )
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(found[1]))
    # Sent from a link of its own, removed once sent: FileResponse opens the path only
    # when it sends, so a DELETE, the day-old sweep or a newer export removing the
    # bundle in between turned this into a 500. Ranges (resumed downloads) still work.
    sent = _held_copy(found[0])
    if sent is None:
        raise HTTPException(status_code=404, detail=_NO_BUNDLE)
    # The whole server in one file: recorded, as a backup or original download is.
    audit("admin.migrate_download", workspace="", import_id=import_id)
    # X-Content-SHA256 lets the client check what it put together from Range requests.
    return FileResponse(
        sent,
        media_type="application/zip",
        filename=f"docrag-migrate-{stamp}.zip",
        headers={"X-Content-SHA256": found[2]} if found[2] else None,
        background=BackgroundTask(sent.unlink, missing_ok=True) if sent != found[0] else None,
    )


# How long a link a download is sent from is kept before the next download sweeps it.
_HELD_LINK_SECONDS = 60.0


def _held_copy(bundle: Path) -> Path | None:
    """A hard link to ``bundle`` that outlives its removal, or ``bundle`` itself where
    links can't be made; None when it is gone already."""

    # A download the client left mid-way never runs its clean-up: links older than a
    # minute are long since open in their response (an open file outlives its unlink).
    # Aged by the time in its name: a hard link shares the bundle's own times.
    now = time.time()
    for stale in bundle.parent.glob("docrag-sending-*.zip"):
        made = stale.name.split("-")[2] if stale.name.count("-") >= 3 else ""
        try:
            if made.isdigit() and now - int(made) > _HELD_LINK_SECONDS:
                stale.unlink()
        except OSError:
            continue
    # Named like a spooled file: one a crash left is swept with them at startup.
    held = bundle.with_name(f"docrag-sending-{int(now)}-{uuid.uuid4().hex}.zip")
    try:
        os.link(bundle, held)
    except FileNotFoundError:
        return None
    except OSError:
        return bundle if bundle.exists() else None
    return held


@router.delete(
    "/admin/migrate/export/{import_id}",
    status_code=204,
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
    responses={404: {"description": "No finished background export with that id."}},
)
def migrate_export_delete(import_id: str) -> None:
    """Remove a background export's bundle, once it was downloaded whole."""

    if not _forget_export(import_id):
        raise HTTPException(status_code=404, detail=_NO_BUNDLE)
    audit("admin.migrate_export_delete", workspace="", import_id=import_id)


# Entries a bundle may hold: its manifest and, per workspace, a backup and a snapshot.
BUNDLE_MAX_MEMBERS = 4096


# A bundle put back, in the background (follow it with GET /documents/imports/{id}, in
# the default workspace). A workspace whose snapshot fits this server gets its index
# back as it was; any other is indexed from its originals, as a restore would.
@router.post(
    "/admin/migrate/import",
    response_model=MigrateImportResponse,
    status_code=202,
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
    responses={400: {"description": "Not a migration bundle."}},
)
def migrate_import(
    file: Annotated[UploadFile, File()],
    server: ServerDep,
    feedback_store: FeedbackStoreDep,
    own_settings: WorkspaceSettingsStoreDep,
    shares: ShareStoreDep,
    audit_log: AuditLogDep,
    chats: ChatHistoryStoreDep,
) -> MigrateImportResponse:
    settings = server.settings
    # Before anything is copied or its directory read into memory: a bundle holds a
    # manifest and two files per workspace.
    if too_many_entries(file.file, BUNDLE_MAX_MEMBERS):
        raise HTTPException(
            status_code=400, detail=f"The bundle has more than {BUNDLE_MAX_MEMBERS} entries."
        )
    directory = _scratch(settings)
    require_import_room(settings)
    require_free_space(settings, directory or tempfile.gettempdir())
    # With IMPORT_SPOOL_DIR, copied onto the data volume (the temp copy goes with the
    # request), and remembered, to go on after a restart. Without it, the file the web
    # server already received is kept as it is: copying it into the same temp directory
    # needed room for the bundle twice.
    spool: Path | IO[bytes] = (
        spool_upload(file.file, "docrag-migrate-", directory)
        if directory is not None
        else adopt_upload(file)
    )

    name = file.filename or "bundle.zip"
    record = None
    if directory is not None and isinstance(spool, Path):
        try:
            record = remember(directory, {"kind": "migrate", "name": name, "workspace": ""}, spool)
        except BaseException:
            spool.unlink(missing_ok=True)
            raise
    started, workspaces = start_migrate_import(
        spool, name, server, feedback_store, own_settings, shares, audit_log, chats, record=record
    )
    audit("admin.migrate_import", workspace="", bundle=name, import_id=started.id)
    return MigrateImportResponse(import_id=started.id, workspaces=workspaces)


def start_migrate_import(
    spool: Path | IO[bytes],
    name: str,
    server: _Server,
    feedback_store: FeedbackStore | None,
    own_settings: WorkspaceSettingsStore,
    shares: ShareStore | None,
    audit_log: AuditLog | None,
    chats: ChatHistoryStore | None,
    *,
    record: Path | None = None,
    resumed: bool = False,
) -> tuple[BackgroundImport, list[str]]:
    """Unpack a bundle on the import thread (a request's, or one a restart cut off:
    ``record`` is what lets the next start run it again), and the workspaces it lists. A
    file that isn't a bundle is a 400, with the file removed."""

    def discard() -> None:
        if isinstance(spool, Path):
            spool.unlink(missing_ok=True)
        else:
            spool.close()
        forget(record)

    try:
        with open_zip(spool) as bundle:
            manifest = read_manifest(bundle)
    except (zipfile.BadZipFile, OSError) as exc:
        discard()
        raise HTTPException(status_code=400, detail="That file isn't a zip archive.") from exc
    except MigrateError as exc:
        discard()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def run(status: BackgroundImport) -> None:
        progress = ImportProgress.beside(record)
        with zipfile.ZipFile(spool) as bundle:
            for entry in manifest["workspaces"]:
                if status.cancel.is_set():
                    return
                if isinstance(entry, dict):
                    _unpack_workspace(
                        bundle,
                        manifest,
                        entry,
                        server,
                        feedback_store,
                        own_settings,
                        status,
                        progress,
                    )
            if not status.cancel.is_set():
                _import_extras(bundle, server, shares, audit_log, chats, status)

    started = start_import(
        "migrate",
        name,
        "",
        str(server.settings.qdrant_collection),
        run,
        cleanup=discard,
        resumable=record is not None,
        resumed=resumed,
    )
    return started, [str(e.get("name")) for e in manifest["workspaces"] if isinstance(e, dict)]


def _recover_closed(
    bundle: zipfile.ZipFile,
    entry: dict[str, object],
    server: _Server,
    target: WorkspaceTarget,
    name: str,
    points: int,
) -> str | None:
    """The workspace's snapshot put back with the workspace closed to uploads and
    deletes, or why it wasn't. Recovering replaces the collection: an upload indexed
    (or still queued) while the snapshot was being written out of the bundle was wiped,
    its job still saying done."""

    settings = target.settings
    if not ingest_sequencer.close_if_idle(name, lambda key: filename_of(settings, key) is not None):
        return "documents were being indexed or deleted here"
    try:
        collection = str(settings.qdrant_collection)
        now = server.client.count(collection_name=collection, exact=True).count
        if now != points:
            return f"{now - points} passage(s) were indexed here meanwhile"
        try:
            recover_workspace(
                bundle,
                entry,
                target,
                server.client,
                server.snapshots(),
                _scratch(server.settings),
            )
        except MigrateError as exc:
            return str(exc)
        return None
    finally:
        ingest_sequencer.reopen(name)


def _unpack_workspace(
    bundle: zipfile.ZipFile,
    manifest: dict[str, object],
    entry: dict[str, object],
    server: _Server,
    feedback_store: FeedbackStoreDep,
    own_settings: WorkspaceSettingsStore,
    status: BackgroundImport,
    progress: ImportProgress | None = None,
) -> None:
    """One workspace of the bundle, by its snapshot when that fits here, else from its
    originals. A workspace that can't be unpacked is noted and the rest go on.
    ``progress`` is what an earlier run of the import, cut off by a restart, had done."""

    label = str(entry.get("name") or "")
    progress = progress or ImportProgress(None)
    if progress.reached(label, "done"):
        return
    base = server.settings
    try:
        name = "" if label == "default" else validate_name(label, new=True)
    except WorkspaceError as exc:
        status.failed += 1
        status.note(f"{label!r}: not a workspace name ({exc})")
        return
    if name and not base.workspaces_enabled:
        status.failed += 1
        status.note(f"{label}: workspaces are off here (WORKSPACES_ENABLED); left out")
        return
    if name and name not in list_workspaces(server.client, base.qdrant_collection):
        if len(list_workspaces(server.client, base.qdrant_collection)) >= MAX_WORKSPACES:
            status.failed += 1
            status.note(f"{label}: at most {MAX_WORKSPACES} workspaces can exist; left out")
            return
    target = server.target(name)
    assert target.queue is not None
    backup: Path | None = None
    try:
        server.repository.ensure_writable(target.settings, create_workspace=bool(name))
        restored = put_back(
            values=entry.get("settings"),
            glossary=entry.get("glossary"),
            settings=base,
            own_settings=own_settings,
            name=name,
        )
        for note in restored.notes:
            status.note(f"{label}: {note}")
        collection = str(target.settings.qdrant_collection)
        points = server.client.count(collection_name=collection, exact=True).count
        backup = backup_of(bundle, entry, _scratch(base))
        reason = (
            can_use_snapshot(manifest, target.settings, points)
            if entry.get("snapshot")
            else "the bundle holds no snapshot of it"
        )
        # Cut off after its index was put back and before its originals were: those next.
        recovered = points > 0 and progress.reached(label, "recovering")
        if reason is None:
            progress.reach(label, "recovering")
            reason = _recover_closed(bundle, entry, server, target, name, points)
        elif recovered:
            reason = None
        if reason is None:
            # Now, not after the originals: an answer cached while the workspace was
            # empty was served until its TTL when storing them failed (or meanwhile).
            bump_corpus_generation(collection=collection)
            refused: list[str] = []
            notes: list[str] = []
            stored = store_originals(
                backup,
                target.raw_store,
                int(base.max_upload_bytes),
                feedback_store,
                name,
                max_members=int(base.max_migrate_members),
                lock_key=lambda filename: document_key(target.settings, filename),
                indexed_sha256=lambda filename: server.repository.content_sha256_of(
                    target.settings, filename
                ),
                rejected=refused,
                registers=get_register_store(base),
                notes=notes,
            )
            for note in notes:
                status.note(f"{label}: {note}")
            bump_corpus_generation(collection=collection)
            documents = len(server.repository.filename_metadata(target.settings))
            status.skipped += documents
            status.note(
                f"{label}: index recovered from its snapshot, nothing embedded again "
                f"({documents} documents, {stored} originals stored)"
            )
            for filename in refused:
                status.note(f"{label}: {filename}: indexed, but its original was refused here")
            progress.reach(label, "done")
            return
        status.note(f"{label}: indexed from its originals ({reason})")
        with backup.open("rb") as handle:
            outcome = backup_routes._restore(
                handle,
                server.repository,
                target.settings,
                target.queue,
                target.raw_store,
                feedback_store,
                source=f"bundle:{label}",
                status=status,
                progress=progress.of(label),
            )
        backup_routes.note_outcome(status, outcome, label, missing_is_failure=True)
        if not status.cancel.is_set():
            progress.reach(label, "done")
    except ImportPausedError:
        raise
    except HTTPException as exc:
        status.failed += 1
        status.note(f"{label}: {exc.detail}")
    except Exception as exc:  # noqa: BLE001 - this workspace's failure; the rest go on
        logger.exception("Could not unpack workspace %r from the bundle.", label)
        status.failed += 1
        status.note(f"{label}: could not be unpacked ({type(exc).__name__})")
    finally:
        if backup is not None:
            backup.unlink(missing_ok=True)

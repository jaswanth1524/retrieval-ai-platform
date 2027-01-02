"""Workspace routes: list, create and delete (an empty) workspace (api/workspaces.py)."""

from __future__ import annotations

import functools
import logging
import os
import shutil
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from qdrant_client import QdrantClient

from api import imports
from api.answer_cache import AnswerCache
from api.audit import audit
from api.batch_jobs import batch_job_store
from api.chat_history import ChatHistoryStore
from api.corpus import bump_corpus_generation, forget_corpus
from api.dependencies import (
    clear_workspace_raw_stores,
    get_answer_cache,
    get_app_settings,
    get_chat_history_store,
    get_feedback_store,
    get_glossary_store,
    get_ingest_job_store,
    get_query_log_store,
    get_register_store,
    get_schedule_store,
    get_share_store,
    get_trace_store,
    get_workspace_settings_store,
    request_grant,
    require_all_workspaces,
    require_api_key,
    require_full_key,
)
from api.feedback import FeedbackStore
from api.glossary import GlossaryStore, clean_entries
from api.ingestion import ingest_sequencer
from api.jobs import JobStore
from api.keys import KeyGrant
from api.metrics import forget_workspace_metrics
from api.qdrant_schema import forget_collection
from api.query_log import QueryLogStore
from api.raw_documents import OWN_DIRECTORIES, is_temp_file_name
from api.registers import RegisterStore
from api.repository import forget_metadata
from api.routes.deps import QdrantClientDep, VectorRepositoryDep
from api.routes.extraction import extraction_store
from api.scheduled_questions import ScheduleStore
from api.schemas import (
    GlossaryItem,
    GlossaryRequest,
    GlossaryResponse,
    WorkspaceCreateRequest,
    WorkspaceListResponse,
    WorkspaceResponse,
    WorkspaceSettingsRequest,
    WorkspaceSettingsResponse,
)
from api.settings import AppSettings
from api.shares import ShareStore
from api.sitemap import importing_into
from api.tracing import TraceStore
from api.watch import watched_workspaces
from api.workspace_settings import WORKSPACE_SETTING_FIELDS, WorkspaceSettingsStore
from api.workspaces import (
    MAX_WORKSPACES,
    RESERVED_NAMES,
    WorkspaceError,
    filename_of,
    forget_workspace,
    list_workspaces,
    settings_for,
    validate_name,
    workspace_exists,
    workspace_of,
)

logger = logging.getLogger(__name__)

# The app's own settings, never a workspace's: these routes manage workspaces by name.
BaseSettingsDep = Annotated[AppSettings, Depends(get_app_settings)]


def _require_enabled(settings: AppSettings) -> None:
    if not settings.workspaces_enabled:
        raise HTTPException(status_code=404, detail="Workspaces are not enabled on this server.")


def _name(raw: str, *, new: bool = False) -> str:
    try:
        return validate_name(raw, new=new)
    except WorkspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


WorkspaceSettingsStoreDep = Annotated[WorkspaceSettingsStore, Depends(get_workspace_settings_store)]
GlossaryStoreDep = Annotated[GlossaryStore, Depends(get_glossary_store)]
GrantDep = Annotated[KeyGrant, Depends(request_grant)]


def _check_grant(grant: KeyGrant, raw: str) -> None:
    """403 when the key may not use the workspace ``raw`` names — before anything
    says whether it exists."""

    if not grant.can_use("" if raw == "default" else raw):
        raise HTTPException(
            status_code=403, detail=f"This API key can't use the workspace '{raw}'."
        )


def _settings_target(settings: AppSettings, client: QdrantClient, raw: str) -> AppSettings:
    """The settings of the workspace ``raw`` names ("default": the default one)."""

    if raw == "default":
        return settings
    _require_enabled(settings)
    name = _name(raw)
    if not workspace_exists(client, settings.qdrant_collection, name):
        raise HTTPException(status_code=404, detail=f"No workspace named '{name}'.")
    return settings_for(settings, name)


def _settings_response(
    target: AppSettings, store: WorkspaceSettingsStore
) -> WorkspaceSettingsResponse:
    own = store.get(workspace_of(target))
    return WorkspaceSettingsResponse(
        workspace=workspace_of(target) or "default",
        settings=WorkspaceSettingsRequest(**own),
        effective=WorkspaceSettingsRequest(
            **{field: own.get(field, getattr(target, field)) for field in WORKSPACE_SETTING_FIELDS}
        ),
    )


def _glossary_response(target: AppSettings, store: GlossaryStore) -> GlossaryResponse:
    workspace = workspace_of(target)
    return GlossaryResponse(
        workspace=workspace or "default",
        entries=[GlossaryItem(term=e.term, meaning=e.meaning) for e in store.get(workspace)],
        kept=bool(target.glossary_path),
    )


def _delete_if_empty(client: QdrantClient, target: AppSettings, name: str) -> None:
    """Delete ``target``'s workspace when it holds no points and no originals, else 409."""

    # Only an empty one: deleting a corpus is one document at a time (or a backup,
    # then delete each), never a single call that drops everything in it.
    points = client.count(collection_name=target.qdrant_collection, exact=True).count
    originals = target.raw_document_dir
    entries = os.listdir(originals) if originals and os.path.isdir(originals) else []
    # Earlier versions belong to documents: with none left, they are history of
    # deleted ones, and an empty workspace stayed undeletable over them.
    entries = [entry for entry in entries if entry not in OWN_DIRECTORIES]
    # A save a crash interrupted leaves an `.upload-*` temp file behind; it is not a
    # document, and must not keep an empty workspace undeletable.
    temp_files = [entry for entry in entries if is_temp_file_name(entry)]
    if points or len(temp_files) < len(entries):
        raise HTTPException(
            status_code=409,
            detail=f"Workspace '{name}' still holds documents; delete them first.",
        )
    # The directory first, so a failure there (permissions, a file that appeared
    # meanwhile) is a 409 with the workspace still whole, not a 500 after its
    # collection was already gone.
    if originals and os.path.isdir(originals):
        try:
            for entry in temp_files:
                os.unlink(os.path.join(originals, entry))
            for own in OWN_DIRECTORIES:
                shutil.rmtree(os.path.join(originals, own), ignore_errors=True)
            os.rmdir(originals)
        except OSError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"Workspace '{name}': its stored originals could not be removed "
                f"({exc.strerror or exc}).",
            ) from exc
    client.delete_collection(target.qdrant_collection)
    forget_collection(client, target)
    forget_metadata(client, target.qdrant_collection)
    forget_workspace(client, target.qdrant_collection)
    # Answers cached for it are for a corpus that is gone (a workspace created again
    # under this name starts at a generation it never had); its change log goes too.
    forget_corpus(target.qdrant_collection)
    # The cached store for its directory: dropped, so a workspace created again
    # under this name starts from a fresh one (save also remakes the directory).
    clear_workspace_raw_stores()


def _forget_rows(
    name: str,
    feedback: FeedbackStore | None,
    query_log: QueryLogStore | None,
    traces: TraceStore,
    jobs: JobStore,
    workspace_settings: WorkspaceSettingsStore | None = None,
    shares: ShareStore | None = None,
    word_lists: GlossaryStore | None = None,
    chats: ChatHistoryStore | None = None,
    schedules: ScheduleStore | None = None,
    registers: RegisterStore | None = None,
) -> dict[str, int]:
    """Remove a deleted workspace's rows from every store keyed by workspace, so one
    created again under its name starts empty (its ratings, asked questions, traces and
    job history would otherwise come back, and its next backup would carry the
    feedback). Best effort: the workspace is already gone, so a failure is logged."""

    removed: dict[str, int] = {}
    stores: list[tuple[str, Callable[[str], int] | None]] = [
        ("feedback", feedback.delete_workspace if feedback is not None else None),
        ("queries", query_log.delete_workspace if query_log is not None else None),
        ("traces", traces.delete_workspace),
        ("jobs", jobs.delete_finished),
        (
            "settings",
            workspace_settings.delete_workspace if workspace_settings is not None else None,
        ),
        ("chats", chats.delete_workspace if chats is not None else None),
        ("schedules", schedules.delete_workspace if schedules is not None else None),
        ("registers", registers.delete_workspace if registers is not None else None),
        ("glossary", word_lists.delete_workspace if word_lists is not None else None),
        # A legacy workspace named "default" files its shares under the default
        # workspace's label: deleting "its" shares deleted the default workspace's.
        (
            "shares",
            shares.delete_workspace if shares is not None and name not in RESERVED_NAMES else None,
        ),
    ]
    for label, delete in stores:
        if delete is None:
            continue
        try:
            removed[label] = delete(name)
        except Exception:  # noqa: BLE001 - one store's failure must not hide the others
            logger.exception("Could not remove workspace %r's %s.", name, label)
    return removed


router = APIRouter()


@router.get(
    "/workspaces",
    response_model=WorkspaceListResponse,
    dependencies=[Depends(require_api_key)],
)
def workspaces(
    settings: BaseSettingsDep, client: QdrantClientDep, grant: GrantDep
) -> WorkspaceListResponse:
    # Answers when the feature is off too (enabled: false), so a client can ask.
    if not settings.workspaces_enabled:
        return WorkspaceListResponse(enabled=False, workspaces=[])
    # A key limited to some workspaces is shown only those.
    names = [
        name for name in list_workspaces(client, settings.qdrant_collection) if grant.can_use(name)
    ]
    return WorkspaceListResponse(enabled=True, workspaces=names)


@router.post(
    "/workspaces",
    response_model=WorkspaceResponse,
    status_code=201,
    # A new workspace is in no limited key's list: only a key for every workspace.
    dependencies=[Depends(require_full_key), Depends(require_all_workspaces)],
)
async def create_workspace(
    request: WorkspaceCreateRequest,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    repository: VectorRepositoryDep,
) -> WorkspaceResponse:
    _require_enabled(settings)
    name = _name(request.name, new=True)
    existing = await run_in_threadpool(list_workspaces, client, settings.qdrant_collection)
    if name in existing:
        raise HTTPException(status_code=409, detail=f"Workspace '{name}' already exists.")
    if len(existing) >= MAX_WORKSPACES:
        raise HTTPException(
            status_code=409, detail=f"At most {MAX_WORKSPACES} workspaces can exist."
        )
    await run_in_threadpool(
        functools.partial(
            repository.ensure_writable, settings_for(settings, name), create_workspace=True
        )
    )
    await run_in_threadpool(audit, "workspace.create", workspace=name)
    return WorkspaceResponse(name=name)


# A workspace's own relevance settings ("default" for the default workspace): read
# with any key, changed with the full key. A change empties its cached answers.
@router.get(
    "/workspaces/{name}/settings",
    response_model=WorkspaceSettingsResponse,
    dependencies=[Depends(require_api_key)],
)
def workspace_settings(
    name: str,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    store: WorkspaceSettingsStoreDep,
    grant: GrantDep,
) -> WorkspaceSettingsResponse:
    _check_grant(grant, name)
    return _settings_response(_settings_target(settings, client, name), store)


@router.put(
    "/workspaces/{name}/settings",
    response_model=WorkspaceSettingsResponse,
    dependencies=[Depends(require_full_key)],
)
def put_workspace_settings(
    name: str,
    request: WorkspaceSettingsRequest,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    store: WorkspaceSettingsStoreDep,
    cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
    grant: GrantDep,
) -> WorkspaceSettingsResponse:
    _check_grant(grant, name)
    target = _settings_target(settings, client, name)
    values = request.model_dump(exclude_none=True)
    store.put(workspace_of(target), values)
    # Answers cached under the old settings would be served as if given under these.
    if cache is not None:
        cache.drop_collection(target.qdrant_collection)
    # No document changed: answers derived from the old settings go, the listing stays.
    bump_corpus_generation((), collection=target.qdrant_collection)
    audit("workspace.settings", workspace=workspace_of(target), **values)
    return _settings_response(target, store)


# The workspace's word list ("PTO" means "annual leave"): read with any key, changed with
# the full key. No cache is emptied: the entries a question uses are part of its key.
@router.get(
    "/workspaces/{name}/glossary",
    response_model=GlossaryResponse,
    dependencies=[Depends(require_api_key)],
)
def workspace_glossary(
    name: str,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    store: GlossaryStoreDep,
    grant: GrantDep,
) -> GlossaryResponse:
    _check_grant(grant, name)
    return _glossary_response(_settings_target(settings, client, name), store)


@router.put(
    "/workspaces/{name}/glossary",
    response_model=GlossaryResponse,
    dependencies=[Depends(require_full_key)],
)
def put_workspace_glossary(
    name: str,
    request: GlossaryRequest,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    store: GlossaryStoreDep,
    grant: GrantDep,
) -> GlossaryResponse:
    _check_grant(grant, name)
    target = _settings_target(settings, client, name)
    try:
        entries = clean_entries((item.term, item.meaning) for item in request.entries)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    store.put(workspace_of(target), entries)
    audit("workspace.glossary", workspace=workspace_of(target), entries=len(entries))
    return _glossary_response(target, store)


@router.delete(
    "/workspaces/{name}",
    response_model=WorkspaceResponse,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {
            "description": "The workspace still holds documents or originals, or is a "
            "legacy workspace named 'default'."
        }
    },
)
def delete_workspace(
    name: str,
    http_request: Request,
    settings: BaseSettingsDep,
    client: QdrantClientDep,
    feedback: Annotated[FeedbackStore | None, Depends(get_feedback_store)],
    query_log: Annotated[QueryLogStore | None, Depends(get_query_log_store)],
    traces: Annotated[TraceStore, Depends(get_trace_store)],
    jobs: Annotated[JobStore, Depends(get_ingest_job_store)],
    workspace_settings: WorkspaceSettingsStoreDep,
    word_lists: GlossaryStoreDep,
    grant: GrantDep,
    shares: Annotated[ShareStore | None, Depends(get_share_store)],
    chats: Annotated[ChatHistoryStore | None, Depends(get_chat_history_store)],
    schedules: Annotated[ScheduleStore | None, Depends(get_schedule_store)],
    registers: Annotated[RegisterStore | None, Depends(get_register_store)],
) -> WorkspaceResponse:
    _require_enabled(settings)
    _check_grant(grant, name)
    name = _name(name)
    if not workspace_exists(client, settings.qdrant_collection, name):
        raise HTTPException(status_code=404, detail=f"No workspace named '{name}'.")
    if name in RESERVED_NAMES:
        # A workspace made under the name before it was reserved: every client reads
        # "default" as the default workspace, so a key, a share or a backup naming it
        # can't tell the two apart, and deleting it acted on the default one's.
        raise HTTPException(
            status_code=409,
            detail=f"'{name}' is a workspace made before the name was reserved for the "
            "default workspace; it can't be deleted by that name. Its documents can be "
            "exported (X-Workspace: default) and imported into another workspace.",
        )
    # The watched folder's workspace: its watcher would fail every pass once the
    # collection is gone (it is never recreated implicitly), until a restart.
    if name in watched_workspaces(settings):
        raise HTTPException(
            status_code=409,
            detail=f"Workspace '{name}' is where a watched folder, bucket or mailbox is "
            "indexed; change that setting (WATCH_WORKSPACE, WATCH_DIRS, S3_WORKSPACE or "
            "IMAP_WORKSPACE) before deleting it.",
        )
    target = settings_for(settings, name)
    if (
        importing_into(target.qdrant_collection)
        or imports.importing_into(target.qdrant_collection)
        # A migration bundle's workspaces are created and filled under the import of
        # the default workspace's name: deleting one mid-unpack lost what it restored.
        or imports.migrating()
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Workspace '{name}' has an import (a sitemap, a zip or a backup) "
            "still adding documents; try again when it finishes.",
        )
    # Not while anything for it is queued or running: a job would recreate the
    # collection on its first write (the repository recreates a missing one), or
    # fail, after the workspace was reported deleted. Keys are workspace-qualified
    # (api/workspaces.document_key), so only this workspace's work counts. The check
    # also closes the workspace to new work until the delete is done, in one step,
    # so an upload can't be admitted between the check and the delete.
    group = name
    if not ingest_sequencer.close_if_idle(group, lambda key: filename_of(target, key) is not None):
        raise HTTPException(
            status_code=409,
            detail=f"Workspace '{name}' has documents being indexed or deleted; try "
            "again when they finish.",
        )
    try:
        _delete_if_empty(client, target, name)
    finally:
        ingest_sequencer.reopen(group)
    # A batch still asking in it would fail question by question.
    batch_job_store().abort(str(target.qdrant_collection))
    extraction_store().abort(str(target.qdrant_collection))
    forget_workspace_metrics(name)
    backup = getattr(http_request.app.state, "backup", None)
    if backup is not None:
        backup.forget_workspace(name)
    removed = _forget_rows(
        name,
        feedback,
        query_log,
        traces,
        jobs,
        workspace_settings,
        shares,
        word_lists,
        chats,
        schedules,
        registers,
    )
    audit("workspace.delete", workspace=name, **{f"{k}_removed": v for k, v in removed.items()})
    return WorkspaceResponse(name=name)


def register(app: FastAPI) -> None:
    """Register the workspace routes."""

    app.include_router(router)

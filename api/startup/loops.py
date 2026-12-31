"""The background loops: backups, re-indexing, page refreshes, schedules, registers."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from api.auto_reindex import StaleReindexer
from api.dependencies import (
    get_answer_cache,
    get_embedding_provider,
    get_feedback_store,
    get_generator,
    get_ingest_job_store,
    get_qdrant_client,
    get_question_slots,
    get_rag_pipeline,
    get_raw_document_store,
    get_register_store,
    get_reranker,
    get_schedule_store,
    get_token_counter,
    get_trace_store,
    get_url_refresh_state_store,
    get_workspace_settings_store,
    raw_store_for,
    with_workspace_settings,
)
from api.extraction import read_document
from api.metrics import backup_enabled
from api.register_updates import RegisterUpdates, RegisterWorkspace
from api.repository import VectorRepository
from api.restore import DrillReport
from api.routes import backup as backup_routes
from api.scheduled_backup import ScheduledBackup
from api.scheduled_questions import AskedWorkspace, ScheduledQuestions
from api.settings import AppSettings
from api.startup.targets import workspace_targets
from api.url_refresh import UrlRefresher
from api.workspace_target import WorkspaceTarget
from api.workspaces import (
    list_workspaces,
    settings_for,
    workspace_exists,
)


def start_scheduled_backup(settings: AppSettings) -> ScheduledBackup:
    """Start BACKUP_DIR's backups (api/scheduled_backup.py) of every workspace."""

    repository = VectorRepository(get_qdrant_client())
    counter = get_token_counter()

    def targets() -> list[WorkspaceTarget]:
        # Without a queue (``workspace_targets`` builds one): that loads the embedding
        # models, and a server that can't load them stopped backing up too.
        found = [settings]
        if settings.workspaces_enabled:
            names = list_workspaces(get_qdrant_client(), settings.qdrant_collection)
            found += [settings_for(settings, name) for name in names]
        return [WorkspaceTarget(each, raw_store_for(each)) for each in found]

    def drill(path: Path, workspace_settings: AppSettings) -> DrillReport:
        return backup_routes.drill_file(
            path,
            workspace_settings,
            counter,
            int(workspace_settings.backup_drill_sample),
            originals_only=True,
        )

    backup = ScheduledBackup(
        settings,
        repository,
        targets,
        get_feedback_store(),
        backup_routes._export_running,
        drill=drill,
        own_settings=get_workspace_settings_store().get,
    )
    backup.start()
    backup_enabled.set(1)
    return backup


def start_stale_reindexer(settings: AppSettings) -> StaleReindexer | None:
    """Start AUTO_REINDEX_STALE's background passes (api/auto_reindex.py), or None
    when there are no stored originals to re-index from."""

    if get_raw_document_store() is None:
        return None
    repository = VectorRepository(get_qdrant_client())
    token_counter = get_token_counter()
    targets = workspace_targets(settings, repository, token_counter)
    reindexer = StaleReindexer(settings, repository, targets, get_ingest_job_store(), token_counter)
    reindexer.start()
    return reindexer


def start_scheduled_questions(settings: AppSettings) -> ScheduledQuestions | None:
    """Start asking SCHEDULED_QUESTIONS_ENABLED's questions as they come due."""

    store = get_schedule_store(settings)
    if store is None:
        return None
    slots = get_question_slots(settings)
    schedules = ScheduledQuestions(
        store, workspace_pipelines(settings), get_generator(), lambda: slots.try_acquire("batch")
    )
    schedules.start()
    return schedules


def workspace_pipelines(settings: AppSettings) -> Callable[[str], AskedWorkspace | None]:
    """What gives a background loop a workspace's pipeline, or None once it is gone."""

    client = get_qdrant_client()
    repository = VectorRepository(client)

    def asked_in(workspace: str) -> AskedWorkspace | None:
        target = settings
        if workspace:
            if not workspace_exists(client, settings.qdrant_collection, workspace):
                return None
            target = settings_for(settings, workspace)
        target = with_workspace_settings(target, get_workspace_settings_store())
        pipeline = get_rag_pipeline(
            repository,
            get_embedding_provider(),
            get_reranker(),
            get_generator(),
            target,
            get_trace_store(),
            get_answer_cache(settings),
            # The log is of what people ask.
            None,
            raw_store_for(target),
        )
        return AskedWorkspace(pipeline, target, partial(repository.filename_metadata, target))

    return asked_in


def start_register_updates(settings: AppSettings) -> RegisterUpdates | None:
    """Start keeping REGISTER_STORE_PATH's registers up with their documents."""

    store = get_register_store(settings)
    if store is None or not settings.extraction_enabled:
        return None
    repository = VectorRepository(get_qdrant_client())
    asked_in = workspace_pipelines(settings)

    def workspace(name: str) -> RegisterWorkspace | None:
        asked = asked_in(name)
        if asked is None:
            return None
        return RegisterWorkspace(
            asked.documents,
            lambda filename, fields, should_stop: read_document(
                filename,
                fields,
                repository,
                asked.pipeline,
                get_generator(),
                asked.settings,
                should_stop,
            ),
        )

    slots = get_question_slots(settings)
    updates = RegisterUpdates(
        store,
        workspace,
        lambda: slots.try_acquire("batch"),
        per_pass=int(settings.register_documents_per_pass),
    )
    updates.start()
    return updates


def start_url_refresher(settings: AppSettings) -> UrlRefresher:
    """Start URL_REFRESH_INTERVAL_MINUTES's background passes (api/url_refresh.py) over
    the default workspace and every other one."""

    repository = VectorRepository(get_qdrant_client())
    targets = workspace_targets(settings, repository, get_token_counter())
    refresher = UrlRefresher(settings, repository, targets, state=get_url_refresh_state_store())
    refresher.start()
    return refresher

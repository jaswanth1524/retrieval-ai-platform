"""A workspace as background work indexes into it."""

from __future__ import annotations

from collections.abc import Callable

from api.chunking import TokenCounter
from api.dependencies import (
    get_embedding_provider,
    get_ingest_backlog,
    get_ingest_executor,
    get_ingest_job_store,
    get_qdrant_client,
    raw_store_for,
)
from api.ingest_jobs import (
    IngestQueue,
)
from api.ingest_service import IngestService
from api.repository import VectorRepository
from api.settings import AppSettings
from api.workspace_target import WorkspaceTarget
from api.workspaces import (
    list_workspaces,
    settings_for,
)


def workspace_target(
    settings: AppSettings, repository: VectorRepository, token_counter: TokenCounter
) -> WorkspaceTarget:
    """What a background worker needs to index into ``settings``' workspace."""

    service = IngestService(repository, get_embedding_provider(), settings, token_counter)
    queue = IngestQueue(
        get_ingest_job_store(), get_ingest_executor(), get_ingest_backlog(), service
    )
    return WorkspaceTarget(settings, raw_store_for(settings), queue)


def workspace_targets(
    settings: AppSettings, repository: VectorRepository, token_counter: TokenCounter
) -> Callable[[], list[WorkspaceTarget]]:
    """The default workspace and every other one (with WORKSPACES_ENABLED), listed again
    on each call: what the stale re-indexer and the URL refresher go over each pass.
    Originals stores are the cached ones requests use, not a new store per pass."""

    def targets() -> list[WorkspaceTarget]:
        found = [workspace_target(settings, repository, token_counter)]
        if settings.workspaces_enabled:
            for name in list_workspaces(get_qdrant_client(), settings.qdrant_collection):
                found.append(
                    workspace_target(settings_for(settings, name), repository, token_counter)
                )
        return found

    return targets

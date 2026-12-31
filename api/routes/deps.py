"""Annotated FastAPI dependency aliases shared by the route modules."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from qdrant_client import QdrantClient

from api.admission import QuestionSlots
from api.chunking import TokenCounter
from api.dependencies import (
    check_workspace_access,
    get_app_settings,
    get_document_summarizer,
    get_feedback_store,
    get_ingest_backlog,
    get_ingest_executor,
    get_ingest_job_store,
    get_ingest_service,
    get_ollama_reachability_checker,
    get_qdrant_client,
    get_qdrant_reachability_checker,
    get_query_log_store,
    get_question_slots,
    get_rag_pipeline,
    get_request_raw_store,
    get_request_settings,
    get_token_counter,
    get_trace_store,
    get_vector_repository,
    get_workspace_settings_store,
    request_grant,
    with_workspace_settings,
)
from api.feedback import FeedbackStore
from api.ingest_jobs import IngestQueue
from api.jobs import IngestBacklog, JobStore
from api.keys import KeyGrant
from api.pipeline import IngestService, RagPipeline
from api.query_log import QueryLogStore
from api.rate_limit import retry_after_seconds
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.request_guard import charge_rate_limit
from api.settings import AppSettings
from api.summarize import DocumentSummarizer
from api.tracing import TraceStore
from api.workspace_settings import WorkspaceSettingsStore
from api.workspaces import (
    RESERVED_NAMES,
    WorkspaceError,
    settings_for,
    validate_name,
    workspace_exists,
)

# The request's settings: the app's, pointed at the X-Workspace workspace when one is
# named (api/workspaces.py). Routes read the collection and directories from these.
SettingsDep = Annotated[AppSettings, Depends(get_request_settings)]


IngestServiceDep = Annotated[IngestService, Depends(get_ingest_service)]


RagPipelineDep = Annotated[RagPipeline, Depends(get_rag_pipeline)]


DocumentSummarizerDep = Annotated[DocumentSummarizer, Depends(get_document_summarizer)]


OllamaCheckDep = Annotated[Callable[[AppSettings], bool], Depends(get_ollama_reachability_checker)]


QdrantClientDep = Annotated[QdrantClient, Depends(get_qdrant_client)]


QdrantCheckDep = Annotated[Callable[[QdrantClient], bool], Depends(get_qdrant_reachability_checker)]


VectorRepositoryDep = Annotated[VectorRepository, Depends(get_vector_repository)]


IngestJobStoreDep = Annotated[JobStore, Depends(get_ingest_job_store)]


RawDocumentStoreDep = Annotated[RawDocumentStore | None, Depends(get_request_raw_store)]


FeedbackStoreDep = Annotated[FeedbackStore | None, Depends(get_feedback_store)]


IngestExecutorDep = Annotated[ThreadPoolExecutor, Depends(get_ingest_executor)]


IngestBacklogDep = Annotated[IngestBacklog, Depends(get_ingest_backlog)]


def get_ingest_queue(
    job_store: IngestJobStoreDep,
    executor: IngestExecutorDep,
    backlog: IngestBacklogDep,
    ingest_service: IngestServiceDep,
) -> IngestQueue:
    """The four collaborators every route that queues an ingest takes, together.
    Sub-dependencies, so a test's override of any one of them still applies."""

    return IngestQueue(job_store, executor, backlog, ingest_service)


IngestQueueDep = Annotated[IngestQueue, Depends(get_ingest_queue)]


QuestionSlotsDep = Annotated[QuestionSlots, Depends(get_question_slots)]


TraceStoreDep = Annotated[TraceStore, Depends(get_trace_store)]
QueryLogDep = Annotated[QueryLogStore | None, Depends(get_query_log_store)]


TokenCounterDep = Annotated[TokenCounter, Depends(get_token_counter)]


def trace_owner(grant: Annotated[KeyGrant, Depends(request_grant)]) -> str | None:
    """Whose traces this request may see: None for all of the workspace's (a full key,
    or an open server), else only those its own key asked for. A trace holds what was
    asked, the prompt and the answer."""

    return None if grant.level == "full" else grant.name


TraceOwnerDep = Annotated[str | None, Depends(trace_owner)]
TraceGrantDep = Annotated[KeyGrant, Depends(request_grant)]


def _workspace_settings(
    names: list[str],
    settings: AppSettings,
    client: QdrantClient,
    store: WorkspaceSettingsStore,
    grant: KeyGrant,
) -> list[tuple[str, AppSettings]]:
    """Each workspace a search spans with the settings it is searched with (its own
    relevance settings folded in, as its own requests get), in order, once each.
    Refused as a request naming one in X-Workspace would be: 400 without workspaces or
    for a bad name, 403 for a key kept out (before the existence check, so it learns
    nothing of it), 404 for one that doesn't exist."""

    chosen: list[tuple[str, AppSettings]] = []
    for raw in names:
        name = "" if raw.strip() in ("", *RESERVED_NAMES) else raw
        if name and not settings.workspaces_enabled:
            raise HTTPException(
                status_code=400, detail="Workspaces are not enabled on this server."
            )
        if name:
            try:
                name = validate_name(name)
            except WorkspaceError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        check_workspace_access(grant, name)
        if name and not workspace_exists(client, settings.qdrant_collection, name):
            raise HTTPException(status_code=404, detail=f"No workspace named '{name}'.")
        if all(name != seen for seen, _ in chosen):
            chosen.append((name, with_workspace_settings(settings_for(settings, name), store)))
    return chosen


def charge_runs(http_request: Request, runs: int, counted: str) -> None:
    """429 unless RATE_LIMIT_PER_MINUTE has room for ``runs`` searches or model calls
    (the guard charged one already); ``counted`` says what was counted."""

    wait = charge_rate_limit(http_request.scope, runs - 1)
    if wait > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests: {counted}.",
            headers={"Retry-After": str(retry_after_seconds(wait))},
        )


WorkspaceSpanner = Callable[[list[str]], list[tuple[str, AppSettings]]]


def workspace_spanner(
    http_request: Request,
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    client: Annotated[QdrantClient, Depends(get_qdrant_client)],
    store: Annotated[WorkspaceSettingsStore, Depends(get_workspace_settings_store)],
    grant: Annotated[KeyGrant, Depends(request_grant)],
) -> WorkspaceSpanner:
    """What checks a request's ``workspaces`` (search or answer across workspaces) and
    gives each with its settings; called only when the request names some."""

    def span(names: list[str]) -> list[tuple[str, AppSettings]]:
        found = _workspace_settings(names, settings, client, store, grant)
        # Each is a search of its own; ten of them counted as one request.
        charge_runs(http_request, len(found), "a question counts each workspace it searches")
        return found

    return span


WorkspaceSpannerDep = Annotated[WorkspaceSpanner, Depends(workspace_spanner)]

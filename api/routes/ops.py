"""Health, readiness, metrics and public configuration routes."""

from __future__ import annotations

import dataclasses
import threading
import time
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from api.dependencies import (
    get_app_settings,
    key_grant,
    require_api_key,
    require_metrics_access,
    supplied_key_bytes,
)
from api.documents import SUPPORTED_EXTENSIONS
from api.lost_index import still_lost
from api.model_health import ModelHealth
from api.provider_health import missing_ollama_model
from api.qdrant_schema import index_compatibility
from api.routes.deps import OllamaCheckDep, QdrantCheckDep, QdrantClientDep
from api.routes.questions import allowed_request_providers
from api.schemas import (
    REQUEST_MAX_CONTEXT_CHUNKS_MAX,
    REQUEST_RERANK_TOP_K_MAX,
    REQUEST_TEMPERATURE_MAX,
    AccessResponse,
    BackupStatusResponse,
    HealthResponse,
    PublicConfigResponse,
    ReadinessResponse,
)
from api.settings import AppSettings
from api.version import app_version

# What /health lists for clients to check before relying on it (HealthResponse.features).
SERVER_FEATURES = (
    "batch_jobs",
    "migrate_export_delete",
    "restore_background",
    "restore_dry_run",
)


def public_config(settings: AppSettings, *, ollama_available: bool) -> PublicConfigResponse:
    """Build a non-secret config response."""

    return PublicConfigResponse(
        qdrant_collection=settings.qdrant_collection,
        dense_embedding_model=settings.dense_embedding_model,
        sparse_embedding_model=settings.sparse_embedding_model,
        reranker_model=settings.reranker_model,
        embedding_model_tag=settings.embedding_model_tag,
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        llm_temperature=float(settings.llm_temperature),
        openai_model=settings.openai_model,
        openai_available=bool(settings.openai_api_key),
        ollama_available=ollama_available,
        rrf_k=int(settings.rrf_k),
        dense_retrieval_limit=int(settings.dense_retrieval_limit),
        sparse_retrieval_limit=int(settings.sparse_retrieval_limit),
        fused_top_n=int(settings.fused_top_n),
        rerank_top_k=int(settings.rerank_top_k),
        max_context_chunks=int(settings.max_context_chunks),
        rerank_min_score=float(settings.rerank_min_score),
        max_upload_bytes=int(settings.max_upload_bytes),
        rerank_top_k_limit=min(REQUEST_RERANK_TOP_K_MAX, int(settings.fused_top_n)),
        max_context_chunks_limit=REQUEST_MAX_CONTEXT_CHUNKS_MAX,
        llm_temperature_max=REQUEST_TEMPERATURE_MAX,
        feedback_enabled=settings.feedback_enabled,
        raw_documents_enabled=bool(settings.raw_document_dir),
        openai_compatible_available=bool(
            settings.openai_compatible_base_url and settings.openai_compatible_model
        ),
        openai_compatible_model=settings.openai_compatible_model,
        anthropic_available=bool(settings.anthropic_api_key),
        url_ingest_enabled=settings.url_ingest_enabled,
        workspaces_enabled=settings.workspaces_enabled,
        shares_enabled=settings.shares_enabled,
        chat_history_enabled=settings.chat_history_enabled,
        scheduled_questions_enabled=settings.scheduled_questions_enabled,
        anthropic_model=settings.anthropic_model,
        allowed_request_providers=allowed_request_providers(settings),
        supported_extensions=sorted(SUPPORTED_EXTENSIONS),
        watch_enabled=bool(
            settings.watch_dir
            or settings.watch_dirs.strip()
            or settings.s3_bucket.strip()
            or settings.imap_host.strip()
        ),
        answer_language=settings.answer_language,
        summary_max_documents=settings.summary_max_documents,
        answer_format=settings.answer_format,
        query_log_enabled=settings.query_log_enabled,
        extraction_enabled=settings.extraction_enabled,
        registers_enabled=bool(settings.register_store_path),
        document_versions_enabled=bool(
            settings.raw_document_dir and int(settings.raw_document_versions) > 0
        ),
        traces_persisted=bool(settings.trace_enabled and settings.trace_store_path),
    )


def _last_backup(app: FastAPI, settings: AppSettings) -> BackupStatusResponse | None:
    backup = getattr(app.state, "backup", None)
    last = getattr(backup, "last", None)
    if last is None:
        return None
    status = BackupStatusResponse(**dataclasses.asdict(last))
    if settings.auth_required:
        # /health/ready needs no key: no workspace names, file names or error text
        # (which can carry paths) for anyone who can reach the port.
        status = BackupStatusResponse(
            at=status.at,
            workspace="",
            ok=status.ok,
            error=None if status.ok else "The backup failed; see the server log.",
            originals_missing=status.originals_missing,
        )
    return status


def _backups_failing(app: FastAPI, settings: AppSettings) -> list[str]:
    backup = getattr(app.state, "backup", None)
    failing = backup.failing() if backup is not None else []
    if settings.auth_required and failing:
        return ["(hidden)"]
    return list(failing)


def _lost_indexes(client: Any, settings: AppSettings) -> list[str]:
    lost = still_lost(client, settings)
    return ["(hidden)"] if lost and settings.auth_required else lost


# How long /health/ready reuses its last answer (a Docker or Kubernetes probe polls
# every few seconds; one Qdrant and Ollama check per second at most is plenty).
READINESS_CACHE_SECONDS = 1.0


def register(app: FastAPI) -> None:
    """Register health, readiness, metrics and config routes."""

    # async: it touches nothing blocking, and a sync handler waits for a threadpool
    # token — so a burst of slow questions holding every token failed the healthcheck.
    _readiness: dict[tuple[int, ...], tuple[float, int, dict[str, Any]]] = {}
    _readiness_lock = threading.Lock()
    # Held while probing: callers arriving meanwhile wait for that answer instead of each
    # asking Qdrant and Ollama themselves (40 at once, with a slow one).
    _probing = threading.Lock()

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", version=app_version(), features=list(SERVER_FEATURES))

    # The app's settings, never an X-Workspace one, as /config: a probe or a browser
    # holding a since-deleted workspace must not get a 404 (or 400 with workspaces off)
    # from a readiness check, and the index checked is the app's own collection.
    # A JSONResponse (so a degraded server answers 503 with the same body), declared here
    # so the schema reaches the OpenAPI document and the frontend contract test.
    @app.get(
        "/health/ready",
        responses={
            200: {"model": ReadinessResponse},
            503: {"model": ReadinessResponse, "description": "Degraded: the same body."},
        },
    )
    def health_ready(
        settings: Annotated[AppSettings, Depends(get_app_settings)],
        check_qdrant: QdrantCheckDep,
        qdrant_client: QdrantClientDep,
        check_ollama: OllamaCheckDep,
    ) -> Response:
        # Plain `def`, not `async def`: both probes below block (an httpx sync call,
        # a Qdrant client call), so this runs on FastAPI's request threadpool instead
        # of the event loop — a slow Ollama probe (~1.5s worst case) never stalls
        # other in-flight requests the way it would inside an async handler.
        # It needs no key, so the answer is kept for READINESS_CACHE_SECONDS: anyone who
        # can reach the port could otherwise drive a Qdrant and Ollama call per request.
        # Per settings object: the app's own (one per process), or a test's.
        key = (id(settings),)
        with _readiness_lock:
            cached = _readiness.get(key)
            if cached is not None and time.monotonic() - cached[0] < READINESS_CACHE_SECONDS:
                return JSONResponse(status_code=cached[1], content=cached[2])
        asked = time.monotonic()
        with _probing:
            with _readiness_lock:
                cached = _readiness.get(key)
            # Finished after this request came in, however long ago its own turn is.
            if cached is not None and cached[0] >= asked:
                return JSONResponse(status_code=cached[1], content=cached[2])
            response = _readiness_now(settings, check_qdrant, qdrant_client, check_ollama)
            with _readiness_lock:
                _readiness.clear()  # one app's settings and probes: only the latest matters
                _readiness[key] = (time.monotonic(), response[0], response[1])
        return JSONResponse(status_code=response[0], content=response[1])

    def _readiness_now(
        settings: AppSettings,
        check_qdrant: Any,
        qdrant_client: Any,
        check_ollama: Any,
    ) -> tuple[int, dict[str, Any]]:
        qdrant_ok = check_qdrant(qdrant_client)
        provider = settings.llm_provider.lower().strip()
        if provider == "ollama":
            provider_ok = check_ollama(settings)
        elif provider == "openai_compatible":
            provider_ok = bool(
                settings.openai_compatible_base_url and settings.openai_compatible_model
            )
        elif provider == "anthropic":
            provider_ok = bool(settings.anthropic_api_key)
        else:
            provider_ok = bool(settings.openai_api_key)
        index_detail = index_compatibility(qdrant_client, settings) if qdrant_ok else None
        # Set by the startup warmup (WARMUP_MODELS); absent when it didn't run.
        health: ModelHealth | None = getattr(app.state, "model_health", None)
        models_ok = True
        warming = False
        if health is not None:
            health.retry_failed()
            models_ok = not health.degraded()
            warming = health.warming()
        ready = qdrant_ok and provider_ok and models_ok and not warming
        problem = not (qdrant_ok and provider_ok and models_ok)
        body = ReadinessResponse(
            status="ok" if ready else ("degraded" if problem else "warming"),
            qdrant=qdrant_ok,
            generation_provider=provider_ok,
            llm_model_missing=(
                missing_ollama_model(settings) if provider == "ollama" and provider_ok else None
            ),
            llm_provider=settings.llm_provider,
            index_compatible=index_detail is None,
            index_detail=index_detail,
            originals_kept=bool(settings.raw_document_dir),
            models=health.states() if health is not None else {},
            last_backup=_last_backup(app, settings),
            backups_failing=_backups_failing(app, settings),
            lost_indexes=_lost_indexes(qdrant_client, settings) if qdrant_ok else [],
        )
        return (200 if ready else 503), body.model_dump()

    # Guarded when a key is configured. The labels carry no content (only `stage` and
    # `outcome`, see api/metrics.py), but the counters still disclose usage volume and
    # rough corpus growth, and an operator who bothered to set a key did not intend to
    # publish those. A Prometheus scraper needs the header threaded into its scrape
    # config — METRICS_KEY, which opens nothing else; /health and /health/ready stay
    # open for liveness either way.
    @app.get("/metrics", dependencies=[Depends(require_metrics_access)])
    def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # The app's settings, not a workspace's: the UI boots from /config, and a workspace
    # remembered in the browser but since deleted must not stop it booting (404).
    @app.get("/config", response_model=PublicConfigResponse)
    def config(
        settings: Annotated[AppSettings, Depends(get_app_settings)],
        check_ollama: OllamaCheckDep,
    ) -> PublicConfigResponse:
        return public_config(settings, ollama_available=check_ollama(settings))

    # Guarded (any valid key): /config is open, so it can't say which key the caller
    # holds. The UI asks here to hide what the read-only key would be refused (403).
    # The app's settings, not the request's: a key limited to other workspaces still
    # learns what it may do, and the UI asks without naming a workspace.
    @app.get("/access", response_model=AccessResponse, dependencies=[Depends(require_api_key)])
    def access(
        settings: Annotated[AppSettings, Depends(get_app_settings)],
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> AccessResponse:
        if not settings.auth_required:
            return AccessResponse(access="open")
        grant = key_grant(settings, supplied_key_bytes(x_api_key))
        if grant is None:  # the dependency has already refused it
            return AccessResponse(access="read")
        return AccessResponse(
            access=grant.level,
            key_name=grant.name,
            workspaces=None if grant.workspaces is None else sorted(grant.workspaces),
        )

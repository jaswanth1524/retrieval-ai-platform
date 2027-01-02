"""FastAPI application for DocRAG."""

from __future__ import annotations

import logging
import mimetypes
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from api import otel, waiting_uploads
from api.answer_streams import answer_streams
from api.audit import set_audit_store
from api.background import BackgroundLoop
from api.batch_jobs import batch_job_store
from api.dependencies import (
    get_app_settings,
    get_audit_log,
    get_qdrant_client,
    shutdown_executors,
)
from api.error_handlers import register_exception_handlers
from api.http_metrics import HttpMetricsMiddleware
from api.imports import reopen as reopen_background_imports
from api.imports import shutdown as shutdown_background_imports
from api.llm_http import install_llm_http_client, uninstall_llm_http_client
from api.logging_config import configure_logging
from api.metrics import backup_enabled, build_info, watch_index, watch_storage
from api.model_health import ModelHealth
from api.notify import Notifier, set_notifier
from api.process_lock import acquire_process_lock
from api.repository import VectorRepository
from api.request_guard import RequestGuardMiddleware
from api.request_id import RequestIdMiddleware
from api.routes import chats as chats_routes
from api.routes import documents as documents_routes
from api.routes import extraction as extraction_routes
from api.routes import feedback as feedback_routes
from api.routes import openai_compat as openai_compat_routes
from api.routes import ops as ops_routes
from api.routes import questions as questions_routes
from api.routes import registers as registers_routes
from api.routes import schedules as schedules_routes
from api.routes import search as search_routes
from api.routes import shares as shares_routes
from api.routes import traces as traces_routes
from api.routes import watch as watch_routes
from api.routes import workspaces as workspaces_routes
from api.routes.extraction import extraction_store
from api.routes.migrate import forget_all_exports
from api.security_headers import SecurityHeadersMiddleware
from api.settings import AppSettings
from api.sitemap import reopen_imports, shutdown_imports
from api.startup.config_checks import (
    notify_config_warnings,
    warn_on_open_host_check,
    warn_on_risky_reranker_config,
    warn_on_small_parse_memory_for_ocr,
    warn_on_unconfigured_provider,
)
from api.startup.loops import (
    start_register_updates,
    start_scheduled_backup,
    start_scheduled_questions,
    start_stale_reindexer,
    start_url_refresher,
)
from api.startup.recovery import requeue_interrupted_jobs, resume_imports, watch_for_lost_index
from api.startup.uploads import start_resuming_uploads
from api.startup.warmup import (
    start_background_warmup,
    start_llm_preload,
    start_process_warmup,
    warm_models,
)
from api.startup.watchers import start_folder_watcher, start_imap_watcher, start_s3_watcher
from api.static_files import FrontendFiles
from api.storage import check_writable_storage, enabled_store_directories
from api.version import app_version
from api.watch import (
    FolderWatcher,
    check_source_workspaces,
    watch_folders,
)

logger = logging.getLogger(__name__)


FRONTEND_DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"


# The UI's bundled fonts. python:3.12-slim has no /etc/mime.types, and Python's own table
# lacks .woff2, so StaticFiles served them as application/octet-stream.
mimetypes.add_type("font/woff2", ".woff2")


def _index_size(settings: AppSettings) -> tuple[int, int] | None:
    size = VectorRepository(get_qdrant_client()).index_size(settings)
    return (size.points, size.vector_bytes) if size is not None else None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Optionally warm up lazy-loaded models once at startup (see AppSettings.warmup_models)."""

    settings = get_app_settings()
    check_writable_storage(settings)
    # Before anything that two processes would both do (resumed jobs, background loops).
    process_lock = acquire_process_lock(settings.process_lock_path)
    # A previous app in this process (tests) shut these down.
    reopen_imports()
    reopen_background_imports()
    # Free disk per store, read whenever /metrics is scraped.
    watch_storage(
        [(name, str(directory)) for name, directory in enabled_store_directories(settings)]
    )
    watch_index(lambda: _index_size(settings))
    set_notifier(Notifier(settings) if settings.notify_url.strip() else None)
    # Audit events into AUDIT_LOG_PATH from now on (every action, the watcher's too).
    set_audit_store(app.dependency_overrides.get(get_audit_log, get_audit_log)())
    # Keeps the connection to an OpenAI-protocol LLM between questions (api/llm_http.py).
    install_llm_http_client()
    if settings.warmup_models:
        start_process_warmup(settings)
        health = ModelHealth(lambda names: warm_models(settings, names))
        # For /health/ready: a model that never loaded makes the app "degraded".
        app.state.model_health = health
        if settings.warmup_in_background:
            start_background_warmup(settings, health)
        else:
            health.record(await run_in_threadpool(warm_models, settings))
            if settings.warmup_llm:
                start_llm_preload(settings, health)
    watchers: list[FolderWatcher] = []
    lost_index_stop = threading.Event()
    reindexer = None
    refresher = None
    schedules = None
    registers = None
    backup = None
    try:
        # Before the watchers and the first request: what comes after them is newer.
        start_resuming_uploads(settings, lost_index_stop)
        check_source_workspaces(settings)
        # One at a time: if a later folder fails to start, the earlier ones are still
        # in ``watchers`` and stopped below.
        for folder in watch_folders(settings):
            watchers.append(
                start_folder_watcher(settings.model_copy(update=folder.settings_update()))
            )
        if settings.s3_bucket.strip():
            watchers.append(start_s3_watcher(settings))
        if settings.imap_host.strip():
            watchers.append(start_imap_watcher(settings))
        watcher = watchers[0] if watchers else None
        # For GET /watch and POST /watch/scan.
        app.state.watcher = watcher
        app.state.watchers = watchers
        reindexer = start_stale_reindexer(settings) if settings.auto_reindex_stale else None
        if settings.requeue_interrupted_jobs:
            # On its own thread: a URL fetch can take its whole timeout, and startup
            # must not wait for it.
            threading.Thread(
                target=requeue_interrupted_jobs,
                args=(settings, lost_index_stop),
                name="docrag-requeue",
                daemon=True,
            ).start()
        if settings.url_refresh_interval_minutes and settings.url_ingest_enabled:
            refresher = start_url_refresher(settings)
        imports_resumed = threading.Event()
        if settings.import_spool_dir or settings.raw_document_dir:

            def resume_then_say_so() -> None:
                try:
                    resume_imports(settings, lost_index_stop)
                finally:
                    imports_resumed.set()

            threading.Thread(target=resume_then_say_so, name="docrag-resume", daemon=True).start()
        else:
            imports_resumed.set()
        if settings.notify_url.strip():
            threading.Thread(
                target=notify_config_warnings, args=(settings,), name="docrag-doctor", daemon=True
            ).start()
        if settings.raw_document_dir:
            threading.Thread(
                target=watch_for_lost_index,
                args=(settings, lost_index_stop, imports_resumed),
                name="docrag-lost",
                daemon=True,
            ).start()
        schedules = start_scheduled_questions(settings)
        # For POST /schedules: it looks at once.
        app.state.schedules = schedules
        registers = start_register_updates(settings)
        # For POST /registers, as above.
        app.state.registers = registers
        backup = start_scheduled_backup(settings) if settings.backup_dir else None
        # For GET /health/ready's last_backup.
        app.state.backup = backup
        yield
    finally:
        lost_index_stop.set()
        waiting_uploads.stop()
        await answer_streams.stop_all()
        # Their threads would go on calling the model while the executors shut down.
        batch_job_store().abort()
        extraction_store().abort()
        # All told first, then waited for: each may take its join timeout to finish what
        # it is doing, and one after another they outlasted Docker's ten seconds.
        loops: list[BackgroundLoop | None] = [
            *(backup, schedules, registers, refresher, reindexer),
            *watchers,
        ]
        for loop in loops:
            if loop is not None:
                loop.request_stop()
        if backup is not None:
            backup.stop()
            backup_enabled.set(0)
        if schedules is not None:
            schedules.stop()
        if registers is not None:
            registers.stop()
        if refresher is not None:
            refresher.stop()
        if reindexer is not None:
            reindexer.stop()
        for each in watchers:
            each.stop()
        shutdown_imports()
        shutdown_background_imports()
        forget_all_exports()
        set_audit_store(None)
        set_notifier(None)
        uninstall_llm_http_client()
    shutdown_executors()
    if process_lock is not None:
        process_lock.release()


def create_app() -> FastAPI:
    """Create the FastAPI app."""

    build_info.info({"version": app_version()})
    settings = get_app_settings()
    # DOCS_ENABLED=false drops /docs and /redoc: their pages load scripts from a CDN on
    # the UI's own origin. /openapi.json stays, for clients and generators.
    docs = bool(settings.docs_enabled)
    app = FastAPI(
        # OTEL_ENABLED: request spans on api.otel's provider; off, FastAPI's own
        # request telemetry is switched off too.
        telemetry=otel.telemetry_config(settings),
        title="DocRAG API",
        version=app_version(),
        description="Self-hostable document Q&A API with hybrid retrieval and citations.",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
    )
    configure_logging(settings.log_level, settings.log_format)
    warn_on_risky_reranker_config(settings)
    warn_on_open_host_check(settings)
    warn_on_small_parse_memory_for_ocr(settings)
    warn_on_unconfigured_provider(settings)
    # Inside CORS (add_middleware wraps outward), so its 401/413 answers still carry CORS
    # headers for a separately-hosted frontend.
    app.add_middleware(RequestGuardMiddleware)
    # Outside the guard: a refused key is an error the client shows too.
    app.add_middleware(openai_compat_routes.OpenAIErrorsMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allow_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        # X-API-Key is not a CORS-simple header, so a cross-origin request carrying it
        # is preflighted — omitting it here made the middleware answer that preflight
        # with "Disallowed CORS headers" and every authenticated request failed before
        # it reached a route. Configuring API_KEY and CORS_ALLOW_ORIGINS together (the
        # separately-hosted-frontend fallback documented in .env.example) was therefore
        # impossible. The single-origin Docker path never preflights, which is why this
        # went unnoticed.
        allow_headers=[
            "Content-Type",
            "X-API-Key",
            "Authorization",
            "X-Request-ID",
            "X-Workspace",
            "X-Stream-Id",
        ],
        expose_headers=["X-Request-ID", "X-Resume-Seconds"],
    )
    # Outside CORS and the guard, so their rejections carry the headers too.
    app.add_middleware(SecurityHeadersMiddleware)
    # Outermost, so even a CORS or guard rejection carries the id it was logged under.
    # Outside the guard, so what it refuses is counted too.
    app.add_middleware(HttpMetricsMiddleware)
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    register_routes(app)

    # Registered last: Starlette matches routes in registration order, so the API
    # routes above are matched before this catch-all mount ever sees the request.
    # Guarded by existence so a plain `uv run uvicorn api.main:app` (no frontend
    # build) still boots instead of crashing on StaticFiles' directory check.
    if FRONTEND_DIST_DIR.is_dir():
        app.mount("/", FrontendFiles(directory=FRONTEND_DIST_DIR, html=True), name="frontend")

    return app


def register_routes(app: FastAPI) -> None:
    """Register API routes, in the order they match (the static frontend mount comes last)."""

    ops_routes.register(app)
    documents_routes.register(app)
    feedback_routes.register(app)
    traces_routes.register(app)
    questions_routes.register(app)
    search_routes.register(app)
    workspaces_routes.register(app)
    watch_routes.register(app)
    shares_routes.register(app)
    chats_routes.register(app)
    schedules_routes.register(app)
    extraction_routes.register(app)
    registers_routes.register(app)
    openai_compat_routes.register(app)


app = create_app()

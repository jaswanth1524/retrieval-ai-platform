"""FastAPI application for DocRAG."""

from __future__ import annotations

import functools
import logging
import mimetypes
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from api import lost_index, otel
from api.audit import audit, set_audit_store
from api.auto_reindex import StaleReindexer
from api.background import BackgroundLoop
from api.batch_jobs import batch_job_store
from api.chunking import TokenCounter
from api.dependencies import (
    get_answer_cache,
    get_app_settings,
    get_audit_log,
    get_chat_history_store,
    get_embedding_provider,
    get_feedback_store,
    get_generator,
    get_ingest_backlog,
    get_ingest_executor,
    get_ingest_job_store,
    get_qdrant_client,
    get_question_slots,
    get_rag_pipeline,
    get_raw_document_store,
    get_register_store,
    get_reranker,
    get_schedule_store,
    get_share_store,
    get_token_counter,
    get_trace_store,
    get_url_refresh_state_store,
    get_workspace_settings_store,
    raw_store_for,
    shutdown_executors,
    with_workspace_settings,
)
from api.doctor import diagnose
from api.document_names import (
    indexing_now,
    known_filenames,
    refuse_near_duplicate_name,
)
from api.document_ops import (
    delete_indexed_document,
    enqueue_refetched,
    refuse_if_replaced,
    reindex_from_original,
    retry_refusal,
)
from api.documents import normalize_tags
from api.embeddings import EmbeddedText, EmbeddingError
from api.error_handlers import register_exception_handlers
from api.extraction import read_document
from api.http_metrics import HttpMetricsMiddleware
from api.imports import forget as forget_import
from api.imports import leftover, spool_directory
from api.imports import reopen as reopen_background_imports
from api.imports import shutdown as shutdown_background_imports
from api.ingest_jobs import (
    JOB_CANCELLED_ERROR,
    OUTAGE_ERROR_TYPES,
    IngestQueue,
)
from api.ingest_service import IngestService
from api.llm import (
    GenerationConfigError,
    completion_model_and_kwargs,
    preload_ollama_model,
    remember_ollama_window,
)
from api.llm_http import install_llm_http_client, uninstall_llm_http_client, warm_litellm
from api.logging_config import configure_logging
from api.metrics import backup_enabled, build_info, watch_index, watch_storage
from api.model_health import ModelHealth, ModelState
from api.notify import Notifier, notify, set_notifier
from api.process_lock import acquire_process_lock
from api.qdrant_schema import check_dense_dimension
from api.rebuild import originals_to_rebuild, start_rebuild
from api.register_updates import RegisterUpdates, RegisterWorkspace
from api.repository import VectorRepository
from api.request_guard import RequestGuardMiddleware
from api.request_id import RequestIdMiddleware
from api.restore import DrillReport
from api.routes import backup as backup_routes
from api.routes import chats as chats_routes
from api.routes import documents as documents_routes
from api.routes import documents_write as documents_write_routes
from api.routes import extraction as extraction_routes
from api.routes import feedback as feedback_routes
from api.routes import migrate as migrate_routes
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
from api.scheduled_backup import ScheduledBackup
from api.scheduled_questions import AskedWorkspace, ScheduledQuestions
from api.security_headers import SecurityHeadersMiddleware
from api.settings import AppSettings
from api.sitemap import reopen_imports, shutdown_imports
from api.static_files import FrontendFiles
from api.storage import check_writable_storage, enabled_store_directories, require_free_space
from api.url_fetch import fetch_document, fetch_slots
from api.url_refresh import UrlRefresher
from api.version import app_version
from api.watch import (
    FolderWatcher,
    WatchedJob,
    WatchSource,
    check_bucket_workspace,
    watch_folders,
)
from api.workspace_target import WorkspaceTarget
from api.workspaces import (
    WorkspaceError,
    list_workspaces,
    settings_for,
    validate_name,
    workspace_exists,
    workspace_of,
)

logger = logging.getLogger(__name__)


FRONTEND_DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"
# The UI's bundled fonts. python:3.12-slim has no /etc/mime.types, and Python's own table
# lacks .woff2, so StaticFiles served them as application/octet-stream.
mimetypes.add_type("font/woff2", ".woff2")


# The largest reranker_batch_size with a measured peak (2.66 GB over 50 candidates of
# ~448 tokens) equal to the loaded-model baseline — i.e. the point past which scoring
# starts costing memory on top of just having the model resident. See the field's
# docstring in api/settings.py for the full 8 / 16 / 50 -> 2.66 / 3.53 / 6.33 GB ladder.
MEASURED_SAFE_RERANKER_BATCH_SIZE = 8


def warn_on_unconfigured_provider(settings: AppSettings) -> None:
    """Log at startup when the default LLM provider can't be used as configured
    (``LLM_PROVIDER=openai`` with no key, an OpenAI-compatible server with no URL).

    A warning, not a refusal: upload, indexing and passage search never need the LLM,
    and another provider may still be picked per question. Unwarned, the first sign was
    every question failing.
    """

    try:
        completion_model_and_kwargs(settings)
    except GenerationConfigError as exc:
        logger.warning("Questions will fail until this is fixed: %s", exc)


def warn_on_risky_reranker_config(settings: AppSettings) -> None:
    """Log a startup warning for reranker batch settings that have OOM-killed before.

    Warnings, not validation errors, and deliberately so: peak reranker memory is
    absolute (see MEASURED_SAFE_RERANKER_BATCH_SIZE), but how much memory is *available*
    is deployment-specific — a 64 GB host is entitled to batch 50, and refusing to boot
    there would be wrong. What an operator actually lacks is the signal, since the config
    looks reasonable field-by-field and the failure only shows up as exit 137 partway
    through the first whole-corpus question.
    """

    batch_size = int(settings.reranker_batch_size)
    candidates = int(settings.rerank_candidates)

    if batch_size > MEASURED_SAFE_RERANKER_BATCH_SIZE:
        logger.warning(
            "RERANKER_BATCH_SIZE=%d exceeds the measured-safe %d. Peak reranker memory "
            "scales with this value alone (measured over 50 candidates of ~448 tokens: "
            "8 -> 2.66 GB, 16 -> 3.53 GB, 50 -> 6.33 GB) and 6.33 GB OOM-kills a default "
            "~6 GB Docker Desktop. Latency is flat across the range, so this buys no "
            "speed — confirm the container has the headroom.",
            batch_size,
            MEASURED_SAFE_RERANKER_BATCH_SIZE,
        )

    if batch_size > candidates:
        logger.warning(
            "RERANKER_BATCH_SIZE=%d exceeds RERANK_CANDIDATES=%d, so batching is a no-op "
            "— every pair goes through the cross-encoder in one forward pass. Lower the "
            "batch size to at most %d.",
            batch_size,
            candidates,
            candidates,
        )


def warn_on_open_host_check(settings: AppSettings) -> None:
    """Log at startup when ALLOWED_HOSTS=["*"] lets any Host name through: the guard's
    DNS-rebinding check is then off (a page on the attacker's name, rebound to this
    address, reads as this server's own)."""

    if settings.cross_site_guard and "*" in {name.strip() for name in settings.allowed_hosts}:
        logger.warning(
            'ALLOWED_HOSTS=["*"] accepts any host name, which turns off DNS-rebinding '
            "protection: a web page can read this server through a name it controls. List "
            "the names this server is reached by instead."
        )


def warn_on_small_parse_memory_for_ocr(settings: AppSettings) -> None:
    """Log at startup when OCR is installed but PARSE_MEMORY_LIMIT_MB leaves it too
    little address space to read a scanned page."""

    from api.parse_isolation import OCR_PARSE_MEMORY_MB
    from api.parsers.image import ocr_available

    limit = int(settings.parse_memory_limit_mb)
    if 0 < limit < OCR_PARSE_MEMORY_MB and settings.parse_timeout_seconds and ocr_available():
        logger.warning(
            "PARSE_MEMORY_LIMIT_MB=%d is below the %d MB OCR needs: scanned pages and "
            "images will fail to parse. Raise it to %d (or 0 for no cap).",
            limit,
            OCR_PARSE_MEMORY_MB,
            OCR_PARSE_MEMORY_MB,
        )


class WarmupEmbeddingProvider(Protocol):
    """Minimal embedding surface the warmup step needs."""

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]: ...


class WarmupReranker(Protocol):
    """Minimal reranker surface the warmup step needs."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]: ...


class WarmupTokenCounter(Protocol):
    """Minimal token-counter surface the warmup step needs."""

    def count(self, text: str) -> int: ...


def run_model_warmup(
    embedding_provider: WarmupEmbeddingProvider | None,
    reranker: WarmupReranker | None,
    token_counter: WarmupTokenCounter | None = None,
    settings: AppSettings | None = None,
) -> dict[str, ModelState]:
    """Force the lazy-loaded models to load once, logging duration or failure; each
    warmed model's state (``api/model_health.py``).

    Both models are constructed with ``lazy_load=True``, so the real download/load
    cost is paid on first use, not at construction — this runs that first use at boot
    instead of on a user's first request. The chunking tokenizer is a separate fetch
    (the first upload paid it otherwise). All three load concurrently, and each
    failure is logged on its own so one bad model name doesn't leave the others cold.
    Deliberately never raises: a warmup failure (e.g. a transient network blip
    fetching a model) must not prevent the app from starting and serving requests that
    might succeed once the model is retried lazily; it only means the
    misconfiguration is now visible in the startup log instead of silently deferred.
    """

    def warm_embedding() -> None:
        assert embedding_provider is not None
        embedded = embedding_provider.embed_texts(["warmup"])
        # A wrong QDRANT_DENSE_VECTOR_SIZE named at boot, not at the first upload.
        if settings is not None:
            check_dense_dimension(len(embedded[0].dense), settings)

    tasks: dict[str, Callable[[], object]] = {}
    if embedding_provider is not None:
        tasks["embedding"] = warm_embedding
    if reranker is not None:
        tasks["reranker"] = lambda: reranker.score("warmup", ["warmup"])
    if token_counter is not None:
        tasks["tokenizer"] = lambda: token_counter.count("warmup")
    if not tasks:
        return {}

    start = time.monotonic()
    failed = False
    states: dict[str, ModelState] = {}
    with ThreadPoolExecutor(max_workers=len(tasks), thread_name_prefix="docrag-warmup") as pool:
        futures = {name: pool.submit(task) for name, task in tasks.items()}
    for name, future in futures.items():
        exc = future.exception()
        states[name] = "ok" if exc is None else "failed"
        if exc is not None:
            failed = True
            logger.error(
                "Model warmup failed for the %s — this will resurface as an error on the "
                "first real request instead. Check DENSE_EMBEDDING_MODEL/"
                "SPARSE_EMBEDDING_MODEL/RERANKER_MODEL.",
                name,
                exc_info=exc,
            )
    # The HF tokenizer falls back to the heuristic counter instead of raising.
    if token_counter is not None and getattr(token_counter, "mode", None) == "heuristic":
        states["tokenizer"] = "fallback"
    if not failed:
        logger.info("Model warmup completed in %.1fs", time.monotonic() - start)
    return states


def warm_models(
    settings: AppSettings, names: frozenset[str] | None = None
) -> dict[str, ModelState]:
    """Build and warm the models (``names`` only, when given). A model that can't even
    be constructed counts as failed."""

    def wanted(name: str) -> bool:
        return names is None or name in names

    embedding = (
        _build_for_warmup("embedding models", get_embedding_provider)
        if wanted("embedding")
        else None
    )
    reranker = _build_for_warmup("reranker", get_reranker) if wanted("reranker") else None
    token_counter = get_token_counter() if wanted("tokenizer") else None
    states = run_model_warmup(embedding, reranker, token_counter, settings)
    if wanted("embedding") and embedding is None:
        states["embedding"] = "failed"
    if wanted("reranker") and reranker is None:
        states["reranker"] = "failed"
    return states


def start_llm_preload(
    settings: AppSettings, health: ModelHealth | None = None
) -> threading.Thread | None:
    """With LLM_PROVIDER=ollama, load the model in Ollama on a background thread; the
    thread started, if any. Startup never waits for it, and a failure (Ollama still
    starting, the model still being pulled) is only logged — the first question loads
    it then; a success shows as ``llm: ok`` in readiness."""

    if settings.llm_provider.lower().strip() != "ollama":
        return None

    if health is not None:
        health.record({"llm": "warming"})

    def preload() -> None:
        start = time.monotonic()
        try:
            preload_ollama_model(settings)
            remember_ollama_window(settings)
        except Exception:  # noqa: BLE001 - logged; the first question loads it instead
            if health is not None:
                health.forget(frozenset({"llm"}))
            logger.warning(
                "Could not have Ollama load %s at startup; the first question will load it.",
                settings.llm_model,
                exc_info=True,
            )
            # Not recorded as "failed": nothing retries a preload, so readiness (and the
            # UI's banner) would say so long after questions load the model themselves.
            # Readiness's generation_provider already says whether Ollama answers.
            return
        logger.info("Ollama loaded %s in %.1fs.", settings.llm_model, time.monotonic() - start)
        if health is not None:
            health.record({"llm": "ok"})

    thread = threading.Thread(target=preload, name="docrag-llm-preload", daemon=True)
    thread.start()
    return thread


def start_process_warmup(settings: AppSettings) -> threading.Thread:
    """With WARMUP_MODELS: start the parse forkserver and run LiteLLM's first-call
    setup on a background thread, so the first upload and the first question after boot
    don't pay for them (1-3 s and ~75 ms). Nothing is sent anywhere; never raises."""

    def warm() -> None:
        from api.parse_isolation import start_parse_server

        start = time.monotonic()
        start_parse_server(settings)
        try:
            model, _ = completion_model_and_kwargs(settings)
        except GenerationConfigError:
            model = ""
        if model:
            warm_litellm(model)
        logger.info("Parse server and LiteLLM warmed in %.1fs.", time.monotonic() - start)

    thread = threading.Thread(target=warm, name="docrag-process-warmup", daemon=True)
    thread.start()
    return thread


# What ``warm_models`` loads, reported "warming" while a background warmup runs.
WARMED_MODELS = ("embedding", "reranker", "tokenizer")


def start_background_warmup(settings: AppSettings, health: ModelHealth) -> threading.Thread:
    """WARMUP_IN_BACKGROUND: warm the models on a thread (then the LLM's preload, with
    WARMUP_LLM), each "warming" in ``health`` until it is done; the thread started."""

    health.record(dict.fromkeys(WARMED_MODELS, "warming"))

    def warm() -> None:
        results: dict[str, ModelState] = {}
        try:
            results = warm_models(settings)
        except Exception:  # noqa: BLE001 - warmup never raises; unnamed models count failed
            logger.exception("The background model warmup failed.")
        health.finish_warming(results)
        if settings.warmup_llm:
            start_llm_preload(settings, health)

    thread = threading.Thread(target=warm, name="docrag-warmup", daemon=True)
    thread.start()
    return thread


def _build_for_warmup[T](name: str, factory: Callable[[], T]) -> T | None:
    """Construct one warmup model, logging instead of raising (a misspelled model name
    must not stop the app from booting — the same error reaches the first request)."""

    try:
        return factory()
    except Exception:  # noqa: BLE001 - warmup never raises, see run_model_warmup
        logger.error(
            "Could not construct the %s for warmup; check DENSE_EMBEDDING_MODEL/"
            "SPARSE_EMBEDDING_MODEL/RERANKER_MODEL.",
            name,
            exc_info=True,
        )
        return None


def watch_target(settings: AppSettings) -> AppSettings:
    """The settings of the workspace WATCH_DIR indexes into (WATCH_WORKSPACE; the app's
    own for the default). A bad name, or a workspace with workspaces off, stops startup
    with the setting named — rather than a watcher quietly indexing somewhere else."""

    name = settings.watch_workspace.strip()
    if not name:
        return settings
    if not settings.workspaces_enabled:
        raise RuntimeError("WATCH_WORKSPACE needs WORKSPACES_ENABLED=true.")
    try:
        # Reserved names too: "default" here would make a workspace called "default",
        # not use the default one (leave the setting empty for that).
        validate_name(name, new=True)
    except WorkspaceError as exc:
        raise RuntimeError(f"WATCH_WORKSPACE: {exc}") from exc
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
    return start_folder_watcher(bucket, source=source)


def start_folder_watcher(settings: AppSettings, source: WatchSource | None = None) -> FolderWatcher:
    """Start indexing WATCH_DIR into WATCH_WORKSPACE (api/watch.py), or ``source`` (a
    bucket) into it."""

    target = watch_target(settings)
    repository = VectorRepository(get_qdrant_client())
    if target is not settings:
        # Named in the configuration, so made here if it doesn't exist yet (a request
        # never creates a workspace by naming it).
        name = workspace_of(target)
        if not workspace_exists(get_qdrant_client(), settings.qdrant_collection, name):
            logger.info("Creating workspace %r for WATCH_DIR.", name)
        repository.ensure_writable(target, create_workspace=True)
    # The same store requests use for that workspace (one per process, not a second).
    raw_store = raw_store_for(target)
    settings = target
    # What its documents are marked as indexed from: only those are its to delete.
    folder = source.label if source is not None else str(Path(settings.watch_dir).resolve())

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


def requeue_interrupted_jobs(
    settings: AppSettings, stop: threading.Event | None = None
) -> list[str]:
    """Start again, once, each re-index and URL fetch the last restart cut off
    (REQUEUE_INTERRUPTED_JOBS; the sqlite job store remembers which they were): the new
    jobs' ids. Uploads, imports and version restores can't be (their bytes weren't
    kept); a job that can't be queued now is logged and left failed, for its Retry."""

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


def notify_config_warnings(settings: AppSettings) -> None:
    """Tell the operator (NOTIFY_URL) what the settings check warns about at startup."""

    try:
        warnings = [f for f in diagnose(settings) if f.level == "warning"]
    except Exception:  # noqa: BLE001 - advice only
        logger.warning("The startup settings check failed.", exc_info=True)
        return
    if warnings:
        notify(
            "config_warning",
            "; ".join(f"{finding.subject}: {finding.message}" for finding in warnings[:5]),
        )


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
        # One at a time: if a later folder fails to start, the earlier ones are still
        # in ``watchers`` and stopped below.
        for folder in watch_folders(settings):
            watchers.append(
                start_folder_watcher(settings.model_copy(update=folder.settings_update()))
            )
        if settings.s3_bucket.strip():
            check_bucket_workspace(settings)
            watchers.append(start_s3_watcher(settings))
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
        ],
        expose_headers=["X-Request-ID"],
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

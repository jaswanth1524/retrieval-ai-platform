"""FastAPI dependency factories."""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import lru_cache, update_wrapper
from typing import Annotated, Literal, cast

import httpx
from fastapi import Depends, Header, HTTPException, status
from qdrant_client import QdrantClient

from api.admission import QuestionSlots
from api.answer_cache import AnswerCache
from api.audit_log import AuditLog
from api.chat_history import ChatHistoryStore
from api.chunking import TokenCounter, make_token_counter
from api.embeddings import EmbeddingError, LocalEmbeddingProvider
from api.feedback import FeedbackStore
from api.generation import LiteLLMGenerator
from api.glossary import GlossaryStore, forget_glossary_stores, glossary_store
from api.jobs import IngestBacklog, IngestJobStore, JobStore, SqliteIngestJobStore
from api.keys import KeyGrant, KeyRing, clear_key_file_cache, key_ring, shared_key_hashes
from api.metrics import auth_failures_total
from api.pipeline import IngestService, RagPipeline
from api.provider_health import (
    check_ollama_reachable_cached,
    check_qdrant_reachable,
    clear_ollama_reachability_cache,
)
from api.qdrant_schema import clear_readiness_cache, make_qdrant_client
from api.query_log import CompositeTraceSink, QueryLogSink, QueryLogStore
from api.raw_documents import RawDocumentStore
from api.registers import RegisterStore
from api.repository import (
    VectorRepository,
    clear_hybrid_fallback_cache,
    clear_metadata_cache,
)
from api.reranking import LocalCrossEncoderReranker, RerankingError
from api.scheduled_questions import ScheduleStore
from api.settings import AppSettings
from api.shares import ShareStore
from api.sqlite_store import open_or_set_aside
from api.summarize import DocumentSummarizer
from api.tables_kept import forget_tables
from api.trace_archive import TraceArchive
from api.tracing import TraceSink, TraceStore
from api.url_refresh_state import (
    MemoryRefreshStateStore,
    RefreshStateStore,
    SqliteRefreshStateStore,
)
from api.workspace_settings import WorkspaceSettingsStore
from api.workspaces import RESERVED_NAMES as RESERVED_WORKSPACE_NAMES
from api.workspaces import (
    WORKSPACE_HEADER,
    WorkspaceError,
    settings_for,
    validate_name,
    workspace_exists,
    workspace_of,
)

logger = logging.getLogger(__name__)


# What building a model raises: fastembed's ValueError (an unknown name, or every
# download source failed), a disk it can't write to, and the HTTP client's own errors,
# which fastembed lets through when the connection drops part way.
_MODEL_LOAD_ERRORS = (ValueError, OSError, httpx.HTTPError)


@lru_cache
def get_app_settings() -> AppSettings:
    """Return cached application settings."""

    return AppSettings()


class _BuiltOnce[T]:
    """A zero-argument factory's result, built once even when several threads ask at
    the same time (``lru_cache`` lets each of them build one): a question arriving
    during WARMUP_IN_BACKGROUND's warmup would have loaded a second reranker. Cleared
    like an ``lru_cache`` (``cache_clear``); a factory that raises is asked again."""

    def __init__(self, factory: Callable[[], T]) -> None:
        self._factory = factory
        self._lock = threading.Lock()
        self._built: tuple[T] | None = None
        update_wrapper(self, factory)

    def __call__(self) -> T:
        built = self._built
        if built is None:
            with self._lock:
                built = self._built
                if built is None:
                    built = (self._factory(),)
                    self._built = built
        return built[0]

    def cache_clear(self) -> None:
        with self._lock:
            self._built = None

    @property
    def built(self) -> bool:
        return self._built is not None


class _BuiltOncePerKey[**P, T]:
    """``_BuiltOnce`` for a factory with arguments: one result per arguments, built
    once — two first requests at once each built a store (a second SQLite schema
    upgrade raced the first, and whatever the discarded store recorded was lost)."""

    def __init__(self, factory: Callable[P, T]) -> None:
        self._cached = lru_cache(maxsize=None)(factory)
        self._lock = threading.RLock()
        update_wrapper(self, factory)

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> T:
        with self._lock:
            return cast(Callable[P, T], self._cached)(*args, **kwargs)

    def cache_clear(self) -> None:
        with self._lock:
            self._cached.cache_clear()


@_BuiltOnce
def get_qdrant_client() -> QdrantClient:
    """Return a cached Qdrant client."""

    return make_qdrant_client(get_app_settings())


@_BuiltOnce
def get_embedding_provider() -> LocalEmbeddingProvider:
    """Return a cached local embedding provider.

    Intentionally hardcoded to local — embeddings stay local by design regardless of
    the selected generation provider (see CLAUDE.md's provider rules), so there is no
    settings-driven switch here.
    """

    settings = get_app_settings()
    try:
        return LocalEmbeddingProvider(settings)
    except _MODEL_LOAD_ERRORS as exc:
        # fastembed looks the name up and downloads the model in the constructor; its
        # message (supported-model lists, paths) stays in the log, as for the reranker.
        logger.warning("Could not load the embedding models.", exc_info=True)
        raise EmbeddingError(
            f"Embedding models '{settings.dense_embedding_model}' / "
            f"'{settings.sparse_embedding_model}' could not be loaded; check "
            "DENSE_EMBEDDING_MODEL and SPARSE_EMBEDDING_MODEL, and that the server can "
            "reach huggingface.co to download them the first time."
        ) from exc


@_BuiltOnce
def get_reranker() -> LocalCrossEncoderReranker:
    """Return a cached local cross-encoder reranker."""

    settings = get_app_settings()
    try:
        return LocalCrossEncoderReranker(settings)
    except _MODEL_LOAD_ERRORS as exc:
        logger.warning("Could not load the reranker.", exc_info=True)
        raise RerankingError(
            f"Reranker model '{settings.reranker_model}' could not be loaded; check "
            "RERANKER_MODEL, and that the server can reach huggingface.co to download it "
            "the first time."
        ) from exc


@_BuiltOnce
def get_generator() -> LiteLLMGenerator:
    """Return a cached LiteLLM generator."""

    return LiteLLMGenerator(get_app_settings())


def get_ollama_reachability_checker() -> Callable[[AppSettings], bool]:
    """Return the Ollama-reachability probe.

    The result is remembered per base URL for ``OLLAMA_REACHABILITY_TTL_SECONDS`` —
    long enough that the unauthenticated ``/config`` can't be used to fan out probes,
    short enough that starting or stopping Ollama shows up promptly. Exposed as a
    dependency (rather than a direct import in main.py) so tests can override it
    without hitting a real localhost:11434.
    """

    return check_ollama_reachable_cached


def get_qdrant_reachability_checker() -> Callable[[QdrantClient], bool]:
    """Return the Qdrant-reachability probe.

    Not cached (unlike the Ollama probe): a readiness check must see Qdrant as it is
    now. Exposed as a dependency so tests can override it without a real Qdrant.
    """

    return check_qdrant_reachable


def api_key_matches(settings: AppSettings, supplied: bytes) -> bool:
    """Whether ``supplied`` (the X-API-Key header's wire bytes) is the full key."""

    return _same_key(supplied, settings.api_key.get_secret_value())


def _same_key(supplied: bytes, configured: str) -> bool:
    """Compared as digests: ``compare_digest`` on the raw bytes can show, by its timing,
    how long the configured key is. False for an unset key."""

    return bool(configured) and secrets.compare_digest(
        hashlib.sha256(supplied).digest(), hashlib.sha256(configured.encode("utf-8")).digest()
    )


KeyAccess = Literal["full", "read", "none"]

# API_KEY and API_READ_KEY as grants: every workspace, named as audit lines named them.
FULL_KEY_GRANT = KeyGrant("full", "full")
READ_KEY_GRANT = KeyGrant("read", "read")
OPEN_GRANT = KeyGrant("open", "full")


# The grant the guard found for the request in hand: the dependencies reuse it, so one
# request is judged by one reading of the keys file. Each request has its own context.
_guarded_grant: ContextVar[tuple[AppSettings, bytes | None, KeyGrant] | None] = ContextVar(
    "docrag_guarded_grant", default=None
)


def remember_grant(
    settings: AppSettings,
    supplied: bytes | None,
    grant: KeyGrant | None,
    *,
    signed_in: bool = False,
) -> None:
    """Keep ``grant`` as this request's answer to ``supplied`` (None forgets). With
    ``signed_in`` (TRUSTED_HEADER_USER: the proxy vouched for the user), it is the
    answer for a request that sent no key."""

    if grant is not None and (supplied is not None or signed_in):
        _guarded_grant.set((settings, None if signed_in else supplied, grant))
    else:
        _guarded_grant.set(None)


def key_grant(settings: AppSettings, supplied: bytes | None) -> KeyGrant | None:
    """The key ``supplied`` (the X-API-Key header's wire bytes) is: API_KEY,
    API_READ_KEY or a named key of API_KEYS_FILE (api/keys.py); None for no key or a
    wrong one. ``OPEN_GRANT`` when no key is configured at all.

    Shared by the ``require_*`` dependencies and ``api.request_guard``, which sees raw
    header bytes before Starlette decodes them. See ``require_api_key`` for why this
    compares bytes. Every key is always compared, so timing doesn't say which matched.
    """

    if not settings.auth_required:
        return OPEN_GRANT
    if supplied is None:
        signed_in = _guarded_grant.get()
        if signed_in is not None and signed_in[0] is settings and signed_in[1] is None:
            return signed_in[2]
        return None
    known = _guarded_grant.get()
    if known is not None and known[0] is settings and known[1] == supplied:
        return known[2]
    full = api_key_matches(settings, supplied)
    read = _same_key(supplied, settings.api_read_key.get_secret_value())
    named = _key_ring(settings).match(supplied)
    if full:
        return FULL_KEY_GRANT
    if read:
        return READ_KEY_GRANT
    return named


def _key_ring(settings: AppSettings) -> KeyRing:
    return key_ring(
        settings.api_keys_file,
        shared_key_hashes(
            settings.api_key.get_secret_value(), settings.api_read_key.get_secret_value()
        ),
    )


def person_grant(settings: AppSettings, user: str) -> KeyGrant | None:
    """What the person the proxy signed in may do: their ``[[user]]`` table of
    API_KEYS_FILE, or TRUSTED_HEADER_LEVEL everywhere when it lists nobody. None: not let
    in."""

    return _key_ring(settings).person(user, settings.trusted_header_level)


def metrics_key_matches(settings: AppSettings, supplied: bytes | None) -> bool:
    """Whether ``supplied`` is METRICS_KEY: a Prometheus scraper's key, for GET
    /metrics only (it never matches when the setting is empty)."""

    key = settings.metrics_key.get_secret_value()
    return bool(key) and supplied is not None and _same_key(supplied, key)


def require_metrics_access(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    """/metrics: METRICS_KEY, or a full key that may use every workspace — so a scraper
    needn't hold a key that can delete or export the corpus."""

    if not settings.auth_required:
        return
    supplied = supplied_key_bytes(x_api_key)
    if metrics_key_matches(settings, supplied):
        return
    grant = key_grant(settings, supplied)
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid API key."
        )
    if grant.level == "read":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=READ_ONLY_KEY_ERROR)
    if not grant.everywhere:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ALL_WORKSPACES_ERROR)


def key_access(settings: AppSettings, supplied: bytes | None) -> KeyAccess:
    """What ``supplied`` unlocks: "full", "read" or "none" (see ``key_grant``)."""

    grant = key_grant(settings, supplied)
    return "none" if grant is None else grant.level


def supplied_key_bytes(x_api_key: str | None) -> bytes | None:
    return x_api_key.encode("latin-1", "replace") if x_api_key else None


def require_api_key(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    """Enforce the optional shared API key (see AppSettings.api_key).

    No-op when neither ``api_key`` nor ``api_keys_file`` is set (the default) — every
    route stays fully open, preserving the zero-config self-host story. When set, the
    request must carry a matching ``X-API-Key`` header, compared with
    ``secrets.compare_digest`` to avoid a timing side channel. Not applied to /health
    or /health/ready, so healthchecks and readiness probes keep working regardless of
    whether a key is configured.

    The comparison is on *bytes*, not str: ``compare_digest`` raises TypeError on a
    non-ASCII str, and Starlette hands header values over latin-1-decoded, so any
    unauthenticated request carrying a non-ASCII byte in X-API-Key used to surface as a
    500 instead of a 401. Re-encoding the header with latin-1 recovers the exact wire
    bytes, which also lets a non-ASCII configured key (utf-8 out of the environment)
    match a client sending it as utf-8 rather than mismatching via mojibake.
    """

    if not settings.auth_required:
        return
    if key_grant(settings, supplied_key_bytes(x_api_key)) is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API key.",
        )


def require_full_key(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    """``require_api_key`` for routes that change the corpus or expose operator data:
    a read-only key (API_READ_KEY, or a named key with ``level = "read"``) gets a 403."""

    if not settings.auth_required:
        return
    grant = key_grant(settings, supplied_key_bytes(x_api_key))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid API key."
        )
    if grant.level == "read":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=READ_ONLY_KEY_ERROR)


def request_grant(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> KeyGrant:
    """The key this request was sent with (``OPEN_GRANT`` on an open server). A
    request with no valid key never reaches a route: the guard refuses it first."""

    grant = key_grant(settings, supplied_key_bytes(x_api_key))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid API key."
        )
    return grant


def require_all_workspaces(
    grant: Annotated[KeyGrant, Depends(request_grant)],
) -> None:
    """For routes that span or create workspaces (migration, the audit log of every
    workspace, a new workspace, the server's metrics and settings check): a key
    limited to some workspaces gets a 403."""

    if not grant.everywhere:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ALL_WORKSPACES_ERROR)


def check_workspace_access(grant: KeyGrant, name: str) -> None:
    """403 unless ``grant`` may use workspace ``name`` ("" is the default)."""

    if not grant.can_use(name):
        auth_failures_total.labels(reason="workspace").inc()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{'You' if grant.name.startswith('user:') else 'This API key'} can't use "
            f"the workspace '{name or 'default'}'.",
        )


ALL_WORKSPACES_ERROR = "This needs an API key that may use every workspace."
NOT_LISTED_ERROR = (
    "You are signed in, but not on this server's list of people. Ask whoever runs it to add you."
)
READ_ONLY_KEY_ERROR = "This API key is read-only; changing documents needs the full API key."


def get_vector_repository(
    client: Annotated[QdrantClient, Depends(get_qdrant_client)],
) -> VectorRepository:
    """Return the vector-store repository seam, built from the cached Qdrant client.

    Expressed as a FastAPI sub-dependency (not a plain call to ``get_qdrant_client()``)
    so overriding ``get_qdrant_client`` in tests cascades through this and every seam
    built on top of it.
    """

    return VectorRepository(client)


@_BuiltOnce
def get_workspace_settings_store() -> WorkspaceSettingsStore:
    """Each workspace's relevance settings (api/workspace_settings.py)."""

    return WorkspaceSettingsStore(get_app_settings().workspace_settings_path)


def get_glossary_store(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> GlossaryStore:
    """Each workspace's word list (api/glossary.py)."""

    return glossary_store(settings)


def with_workspace_settings(settings: AppSettings, store: WorkspaceSettingsStore) -> AppSettings:
    """``settings`` with its workspace's own relevance settings, when it has any."""

    values = store.get(workspace_of(settings))
    return settings.model_copy(update=values) if values else settings


def get_request_settings(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
    client: Annotated[QdrantClient, Depends(get_qdrant_client)],
    store: Annotated[WorkspaceSettingsStore, Depends(get_workspace_settings_store)],
    x_workspace: Annotated[str | None, Header(alias=WORKSPACE_HEADER)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> AppSettings:
    """The settings this request runs with: the app's, pointed at the workspace its
    ``X-Workspace`` header names (api/workspaces.py), with that workspace's relevance
    settings (api/workspace_settings.py). No header (or an empty one) is the default
    workspace, so a client that has never heard of workspaces is unaffected. A named
    key (API_KEYS_FILE) limited to other workspaces gets a 403.
    """

    grant = key_grant(settings, supplied_key_bytes(x_api_key))
    if (
        x_workspace
        and x_workspace.strip() in RESERVED_WORKSPACE_NAMES
        and not (
            settings.workspaces_enabled
            and workspace_exists(client, settings.qdrant_collection, x_workspace.strip())
        )
    ):
        # "default" is what every client calls the default workspace (only one made
        # before the name was reserved is its own): a 404 for it was a client's guess
        # gone wrong.
        x_workspace = None
    if not x_workspace or not x_workspace.strip():
        if grant is not None:
            check_workspace_access(grant, "")
        return with_workspace_settings(settings, store)
    if not settings.workspaces_enabled:
        raise HTTPException(status_code=400, detail="Workspaces are not enabled on this server.")
    try:
        name = validate_name(x_workspace)
    except WorkspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Never created implicitly: the repository recreates a missing collection on use,
    # so a typo in the header would otherwise become a new, empty workspace.
    # Before the existence check: a key kept out of a workspace learns nothing of it.
    if grant is not None:
        check_workspace_access(grant, name)
    if not workspace_exists(client, settings.qdrant_collection, name):
        raise HTTPException(status_code=404, detail=f"No workspace named '{name}'.")
    return with_workspace_settings(settings_for(settings, name), store)


@_BuiltOnce
def get_trace_store() -> TraceStore:
    """Return the process-wide per-query debug trace store.

    Reads settings directly (not through FastAPI's DI) the same way
    ``get_ingest_executor``'s worker count does — the retention cap is sized once at
    first use, not per request. A test wanting a non-default cap should override this
    dependency directly, or unit-test ``TraceStore`` in isolation.
    """

    settings = get_app_settings()
    archive = (
        open_or_set_aside(
            "TRACE_STORE_PATH",
            settings.trace_store_path,
            lambda: TraceArchive(settings.trace_store_path, int(settings.trace_store_max_rows)),
        )
        if settings.trace_enabled and settings.trace_store_path
        else None
    )
    return TraceStore(max_retained=int(settings.trace_max_retained), archive=archive)


def get_rag_pipeline(
    repository: Annotated[VectorRepository, Depends(get_vector_repository)],
    embedding_provider: Annotated[LocalEmbeddingProvider, Depends(get_embedding_provider)],
    reranker: Annotated[LocalCrossEncoderReranker, Depends(get_reranker)],
    generator: Annotated[LiteLLMGenerator, Depends(get_generator)],
    settings: Annotated[AppSettings, Depends(get_request_settings)],
    trace_store: Annotated[TraceStore, Depends(get_trace_store)],
    answer_cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
    query_log: Annotated[QueryLogStore | None, Depends(get_query_log_store)],
    raw_store: Annotated[RawDocumentStore | None, Depends(get_request_raw_store)],
) -> RagPipeline:
    """Return the query orchestration seam: retrieve -> rerank -> generate."""

    def raw_stores(of: AppSettings) -> RawDocumentStore | None:
        # Another workspace's, on an answer across several.
        return raw_store if workspace_of(of) == workspace_of(settings) else raw_store_for(of)

    return RagPipeline(
        repository=repository,
        embedding_provider=embedding_provider,
        reranker=reranker,
        generator=generator,
        settings=settings,
        # The gate reads the *injected* settings (not a direct get_app_settings()
        # call) so a test overriding get_app_settings controls trace_enabled too.
        trace_store=_trace_sink(settings, trace_store, query_log),
        answer_cache=answer_cache,
        raw_stores=raw_stores,
    )


def get_document_summarizer(
    repository: Annotated[VectorRepository, Depends(get_vector_repository)],
    generator: Annotated[LiteLLMGenerator, Depends(get_generator)],
    settings: Annotated[AppSettings, Depends(get_request_settings)],
    trace_store: Annotated[TraceStore, Depends(get_trace_store)],
    answer_cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
    query_log: Annotated[QueryLogStore | None, Depends(get_query_log_store)],
) -> DocumentSummarizer:
    """Return the whole-document summary seam (POST /questions/summary)."""

    return DocumentSummarizer(
        repository=repository,
        generator=generator,
        settings=settings,
        trace_store=_trace_sink(settings, trace_store, query_log),
        answer_cache=answer_cache,
    )


@_BuiltOncePerKey
def _question_slots_for(limit: int, summary_limit: int) -> QuestionSlots:
    return QuestionSlots(limit, summary_limit)


def get_question_slots(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> QuestionSlots:
    """The process-wide question concurrency cap (MAX_CONCURRENT_QUESTIONS)."""

    return _question_slots_for(
        int(settings.max_concurrent_questions), int(settings.max_concurrent_summaries)
    )


@_BuiltOncePerKey
def _answer_cache_for(max_entries: int, ttl_seconds: float) -> AnswerCache:
    return AnswerCache(max_entries, ttl_seconds)


def get_answer_cache(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> AnswerCache | None:
    """Return the process-wide answer cache, or None when ANSWER_CACHE_SIZE is 0.

    A sub-dependency of the injected settings (not a direct get_app_settings() call),
    so a test overriding the settings controls whether caching is on.
    """

    if settings.answer_cache_size <= 0:
        return None
    return _answer_cache_for(settings.answer_cache_size, settings.answer_cache_ttl_seconds)


@_BuiltOnce
def get_token_counter() -> TokenCounter:
    """Return the process-wide token counter for chunk sizing.

    Built from the dense embedding model name so chunking counts the same subword
    tokens the model will. Lazy-loads the tokenizer on first use and degrades to a
    word heuristic if it can't be fetched (see api/chunking.py).
    """

    return make_token_counter(get_app_settings().dense_embedding_model)


def get_ingest_service(
    repository: Annotated[VectorRepository, Depends(get_vector_repository)],
    embedding_provider: Annotated[LocalEmbeddingProvider, Depends(get_embedding_provider)],
    settings: Annotated[AppSettings, Depends(get_request_settings)],
    token_counter: Annotated[TokenCounter, Depends(get_token_counter)],
) -> IngestService:
    """Return the ingest orchestration seam: parse -> chunk -> embed -> index."""

    return IngestService(
        repository=repository,
        embedding_provider=embedding_provider,
        settings=settings,
        token_counter=token_counter,
    )


@_BuiltOnce
def get_ingest_job_store() -> JobStore:
    """Return the process-wide background ingest job status store.

    Reads settings directly (not through FastAPI's DI), the same pattern as
    ``get_trace_store`` — the retention cap is sized once at first use. The backend
    (in-memory vs sqlite-persisted) is picked here, the only place that needs to know
    which concrete class is in play — everything else types against ``JobStore``.
    """

    settings = get_app_settings()
    if settings.job_store_backend == "sqlite":
        return SqliteIngestJobStore(
            path=settings.job_store_path,
            max_retained=int(settings.ingest_jobs_max_retained),
        )
    return IngestJobStore(max_retained=int(settings.ingest_jobs_max_retained))


@_BuiltOnce
def get_raw_document_store() -> RawDocumentStore | None:
    """Return the optional original-bytes store, or None when the feature is off.

    Same direct-settings-read pattern as ``get_ingest_job_store``. An empty string
    (the ``.env.example`` default's literal value) means off, same as unset.
    """

    settings = get_app_settings()
    directory = settings.raw_document_dir
    return RawDocumentStore(directory, int(settings.raw_document_versions)) if directory else None


@_BuiltOncePerKey
def _workspace_raw_store(directory: str) -> RawDocumentStore:
    return RawDocumentStore(directory, int(get_app_settings().raw_document_versions))


def clear_workspace_raw_stores() -> None:
    """Forget the per-workspace originals stores (a workspace was deleted)."""

    _workspace_raw_store.cache_clear()


def raw_store_for(settings: AppSettings) -> RawDocumentStore | None:
    """The originals store of ``settings``' workspace, outside a request (the background
    workers): the app's own for the default workspace, the cached one for any other;
    None when originals aren't kept."""

    base = get_raw_document_store()
    directory = settings.raw_document_dir
    if base is None or not directory or not workspace_of(settings):
        return base
    return _workspace_raw_store(directory)


def get_request_raw_store(
    base: Annotated[RawDocumentStore | None, Depends(get_raw_document_store)],
    settings: Annotated[AppSettings, Depends(get_request_settings)],
) -> RawDocumentStore | None:
    """The originals store for this request's workspace: the app's own for the default
    workspace (so overriding ``get_raw_document_store`` still cascades), a directory of
    its own under ``RAW_DOCUMENT_DIR/workspaces/`` for any other."""

    directory = settings.raw_document_dir
    if base is None or not directory or not workspace_of(settings):
        return base
    return _workspace_raw_store(directory)


@_BuiltOnce
def get_feedback_store() -> FeedbackStore | None:
    """Return the optional feedback store, or None when the feature is off.

    Same direct-settings-read pattern as ``get_raw_document_store``.
    """

    settings = get_app_settings()
    if not settings.feedback_enabled:
        return None
    return FeedbackStore(
        settings.feedback_store_path,
        max_rows=int(settings.feedback_max_rows),
        max_age_days=int(settings.feedback_retention_days),
    )


@_BuiltOncePerKey
def _share_store(path: str, max_per_workspace: int, ttl_days: int) -> ShareStore:
    return ShareStore(path, max_per_workspace=max_per_workspace, ttl_seconds=ttl_days * 86400.0)


def get_share_store(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> ShareStore | None:
    """The shared-answer store (SHARES_ENABLED), or None when sharing is off. One per
    file and limits, so the app's settings (overridden in tests) decide."""

    if not settings.shares_enabled:
        return None
    return _share_store(
        settings.share_store_path,
        int(settings.share_max_per_workspace),
        int(settings.share_ttl_days),
    )


@_BuiltOncePerKey
def _chat_history_store(path: str, max_conversations: int) -> ChatHistoryStore:
    return ChatHistoryStore(path, max_conversations=max_conversations)


def get_chat_history_store(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> ChatHistoryStore | None:
    """The chat history store (CHAT_HISTORY_ENABLED), or None when it is off."""

    if not settings.chat_history_enabled:
        return None
    return _chat_history_store(
        settings.chat_history_path, int(settings.chat_history_max_conversations)
    )


@_BuiltOncePerKey
def _schedule_store(path: str, max_per_workspace: int) -> ScheduleStore:
    return ScheduleStore(path, max_per_workspace=max_per_workspace)


def get_schedule_store(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> ScheduleStore | None:
    """The scheduled questions (SCHEDULED_QUESTIONS_ENABLED), or None when they are off."""

    if not settings.scheduled_questions_enabled:
        return None
    return _schedule_store(
        settings.scheduled_questions_path, int(settings.scheduled_questions_max_per_workspace)
    )


@_BuiltOncePerKey
def _register_store(path: str) -> RegisterStore:
    return RegisterStore(path)


def get_register_store(
    settings: Annotated[AppSettings, Depends(get_app_settings)],
) -> RegisterStore | None:
    """The registers (REGISTER_STORE_PATH), or None when they are off."""

    return _register_store(settings.register_store_path) if settings.register_store_path else None


@_BuiltOnce
def get_audit_log() -> AuditLog | None:
    """The optional audit store (AUDIT_LOG_PATH), or None when it is off."""

    settings = get_app_settings()
    if not settings.audit_log_path:
        return None
    return AuditLog(settings.audit_log_path, int(settings.audit_log_max_rows))


@_BuiltOnce
def get_query_log_store() -> QueryLogStore | None:
    """The optional query log (QUERY_LOG_ENABLED), or None when it is off."""

    settings = get_app_settings()
    if not settings.query_log_enabled:
        return None
    return open_or_set_aside(
        "QUERY_LOG_PATH",
        settings.query_log_path,
        lambda: QueryLogStore(
            settings.query_log_path,
            int(settings.query_log_max_rows),
            max_age_days=int(settings.query_log_retention_days),
        ),
    )


@_BuiltOnce
def get_url_refresh_state_store() -> RefreshStateStore:
    """When each fetched document was last checked by the scheduled refresh: in
    URL_REFRESH_STATE_PATH when set, else in memory. Shared by the refresher and the
    document listing."""

    settings = get_app_settings()
    if settings.url_refresh_state_path:
        return SqliteRefreshStateStore(settings.url_refresh_state_path)
    return MemoryRefreshStateStore()


def _trace_sink(
    settings: AppSettings, trace_store: TraceStore, query_log: QueryLogStore | None
) -> TraceSink | None:
    """Where a pipeline records its traces: the trace buffer (TRACE_ENABLED) and the
    query log (QUERY_LOG_ENABLED), either, both or neither."""

    sinks: list[TraceSink] = []
    if settings.trace_enabled:
        sinks.append(trace_store)
    if query_log is not None:
        sinks.append(QueryLogSink(query_log))
    if not sinks:
        return None
    return sinks[0] if len(sinks) == 1 else CompositeTraceSink(sinks)


@_BuiltOnce
def get_ingest_executor() -> ThreadPoolExecutor:
    """Return the process-wide executor background ingest jobs run on.

    INGEST_WORKERS workers (2 by default): enough to overlap ingest of a couple of
    documents without starving query-time model calls of CPU. More index a big folder
    sooner on a machine with cores and memory to spare (each worker holds a document's
    parsed text and vectors). Its queue is unbounded; ``get_ingest_backlog`` is what
    bounds how much accepted-but-unfinished upload data can pile up behind it.
    """

    workers = int(get_app_settings().ingest_workers)
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix="docrag-ingest")


@_BuiltOnce
def get_ingest_backlog() -> IngestBacklog:
    """Return the process-wide byte and job budget for queued/in-progress uploads."""

    settings = get_app_settings()
    return IngestBacklog(
        int(settings.ingest_max_pending_bytes),
        max_jobs=int(settings.ingest_jobs_max_retained),
    )


def shutdown_executors() -> None:
    """Stop the ingest pool at app shutdown (the lifespan's exit).

    Queued ingest jobs are cancelled — their done callbacks release backlog bytes and
    fail the job — while running ones finish (``wait=False`` returns at once, and the
    interpreter joins pool threads before exiting). Only a pool that was actually built
    is touched, and its cache is cleared afterwards, so a later lifespan (the next
    TestClient, a reload) builds a fresh pool instead of reusing a dead one.

    The embedding provider's pools are deliberately *not* shut down: a running ingest
    job still embeds its remaining batches through them, and shutting them down failed
    that job halfway. Its idle workers cost nothing and exit with the interpreter.
    """

    if get_ingest_executor.built:
        get_ingest_executor().shutdown(wait=False, cancel_futures=True)
        get_ingest_executor.cache_clear()


def clear_dependency_caches() -> None:
    """Clear dependency caches for tests and process reloads."""

    clear_key_file_cache()
    _share_store.cache_clear()
    _schedule_store.cache_clear()
    _register_store.cache_clear()
    get_audit_log.cache_clear()
    get_app_settings.cache_clear()
    get_qdrant_client.cache_clear()
    get_embedding_provider.cache_clear()
    get_reranker.cache_clear()
    get_generator.cache_clear()
    get_token_counter.cache_clear()
    get_ingest_job_store.cache_clear()
    get_raw_document_store.cache_clear()
    _workspace_raw_store.cache_clear()
    get_feedback_store.cache_clear()
    get_query_log_store.cache_clear()
    get_url_refresh_state_store.cache_clear()
    get_ingest_executor.cache_clear()
    get_ingest_backlog.cache_clear()
    get_trace_store.cache_clear()
    _answer_cache_for.cache_clear()
    _question_slots_for.cache_clear()
    get_workspace_settings_store.cache_clear()
    forget_glossary_stores()
    forget_tables()
    clear_readiness_cache()
    clear_ollama_reachability_cache()
    clear_hybrid_fallback_cache()
    clear_metadata_cache()

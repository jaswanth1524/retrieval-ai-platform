"""The server itself: health, readiness, configuration, access, audit log and doctor."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Health check response."""

    status: str
    # The running version (pyproject.toml), open like the rest of /health so an operator
    # can tell what is deployed without a key.
    version: str = ""
    # What this server can do that an older one can't, for clients to check first: an
    # older server ignores an unknown parameter instead of refusing it. Open-ended.
    features: list[str] = Field(default_factory=list)


class BackupStatusResponse(BaseModel):
    """The last scheduled backup written or attempted (BACKUP_DIR). /health/ready is
    open, so with API_KEY set ``workspace`` is "" and ``file`` and ``error`` are left
    out (the error is in the server log)."""

    at: float
    workspace: str
    ok: bool
    file: str | None = None
    error: str | None = None
    # Indexed documents that backup holds no original of (a restore can't bring them
    # back): all of them without RAW_DOCUMENT_DIR.
    originals_missing: int = 0


class ReadinessResponse(BaseModel):
    """Readiness check response — unlike /health, this probes real dependencies."""

    # "warming" (with WARMUP_IN_BACKGROUND): the models are still loading; served as a
    # 503 like "degraded", since a question would wait for them.
    status: Literal["ok", "degraded", "warming"]
    qdrant: bool
    generation_provider: bool
    llm_provider: str
    # LLM_MODEL when Ollama is up but hasn't pulled it: questions fail until it is.
    # `status` leaves it out, as another provider may still be picked per question.
    llm_model_missing: str | None = None
    # False when the collection was built for another embedding setup: questions and
    # uploads are refused (409) while listing, export and delete still work. Not part
    # of `status` — the app is up, and the UI is how the operator recovers.
    index_compatible: bool = True
    index_detail: str | None = None
    # Whether uploaded originals are kept (RAW_DOCUMENT_DIR): only then can a backup
    # rebuild the index, so the UI offers that way out of a mismatch only then.
    originals_kept: bool = False
    # Each model the startup warmup loaded: "ok", "failed" (questions will fail until a
    # background retry loads it; makes `status` degraded) or "fallback" (the tokenizer
    # fell back to the heuristic counter; never degraded) or "warming" (still loading,
    # WARMUP_IN_BACKGROUND or the LLM's preload). Empty when warmup is off.
    models: dict[str, Literal["ok", "failed", "fallback", "warming"]] = Field(default_factory=dict)
    # With BACKUP_DIR: the last scheduled backup (null until one has run). A failed one
    # doesn't make `status` degraded: questions still work.
    last_backup: BackupStatusResponse | None = None
    # Workspaces whose last scheduled backup failed (empty with API_KEY set, unless
    # one failed: then ["(hidden)"], as workspace names are not public).
    backups_failing: list[str] = Field(default_factory=list)
    # Workspaces with stored originals and no indexed document at the last check (a
    # wiped Qdrant): POST /admin/rebuild. ["(hidden)"] with a key set, as above; never
    # part of `status`, since the rest still answers.
    lost_indexes: list[str] = Field(default_factory=list)


class PublicConfigResponse(BaseModel):
    """Non-secret runtime configuration exposed to the UI."""

    qdrant_collection: str
    dense_embedding_model: str
    sparse_embedding_model: str
    reranker_model: str
    embedding_model_tag: str
    llm_provider: str
    llm_model: str
    llm_temperature: float
    openai_model: str
    openai_available: bool
    ollama_available: bool
    rrf_k: int
    dense_retrieval_limit: int
    sparse_retrieval_limit: int
    fused_top_n: int
    rerank_top_k: int
    max_context_chunks: int
    rerank_min_score: float
    max_upload_bytes: int
    # Real ceilings the frontend should clamp sliders to, so a user can never submit
    # an override the backend would reject. rerank_top_k_limit is capped by the
    # server's own fused_top_n (RRF can't surface more candidates than that).
    rerank_top_k_limit: int
    max_context_chunks_limit: int
    llm_temperature_max: float
    feedback_enabled: bool
    # RAW_DOCUMENT_DIR is set: originals are stored, so documents can be re-indexed.
    raw_documents_enabled: bool = False
    # OPENAI_COMPATIBLE_BASE_URL and _MODEL are set (the server itself isn't probed).
    openai_compatible_available: bool = False
    openai_compatible_model: str = ""
    # WORKSPACES_ENABLED: requests may name a workspace (X-Workspace).
    workspaces_enabled: bool = False
    # SHARES_ENABLED: answers can be shared by link (POST /shares).
    shares_enabled: bool = False
    # CHAT_HISTORY_ENABLED: conversations can be kept on the server (/chats).
    chat_history_enabled: bool = False
    # SCHEDULED_QUESTIONS_ENABLED: questions can be asked again on a schedule (/schedules).
    scheduled_questions_enabled: bool = False
    # URL_INGEST_ENABLED: POST /documents/from-url is available.
    url_ingest_enabled: bool = False
    # ANTHROPIC_API_KEY is set (the key itself is never checked here).
    anthropic_available: bool = False
    anthropic_model: str = ""
    # Providers a question may choose per request (ALLOWED_REQUEST_PROVIDERS, plus
    # LLM_PROVIDER). Whether each is reachable is the *_available fields above.
    allowed_request_providers: list[str] = Field(
        default_factory=lambda: ["ollama", "openai", "openai_compatible", "anthropic"]
    )
    # File suffixes an upload may have (".pdf", ".epub", ...), so the UI's file picker
    # and its pre-upload check follow the server instead of a hard-coded copy.
    supported_extensions: list[str] = Field(default_factory=list)
    # WATCH_DIR is set: GET /watch and POST /watch/scan are available.
    watch_enabled: bool = False
    # ANSWER_LANGUAGE ("" = the model's choice, "match" = the question's language).
    answer_language: str = ""
    # SUMMARY_MAX_DOCUMENTS: the most documents one brief may cover.
    summary_max_documents: int = 5
    # ANSWER_FORMAT: how answers are laid out unless a question asks otherwise.
    answer_format: str = "default"
    # QUERY_LOG_ENABLED: GET /query-log (the questions the documents didn't answer).
    query_log_enabled: bool = False
    # EXTRACTION_ENABLED: POST /extractions (fields read out of each document).
    extraction_enabled: bool = False
    # REGISTER_STORE_PATH: extractions can be kept as registers (/registers).
    registers_enabled: bool = False
    # RAW_DOCUMENT_VERSIONS > 0 with RAW_DOCUMENT_DIR: replaced originals are kept, so
    # GET /documents/{f}/versions and their restore are available.
    document_versions_enabled: bool = False
    # TRACE_STORE_PATH: traces are kept on disk (GET /traces/export has them all).
    traces_persisted: bool = False


class AccessResponse(BaseModel):
    """What the caller's key unlocks: everything ("full"), reading and asking only
    ("read", API_READ_KEY), or everything because no key is configured ("open")."""

    access: Literal["full", "read", "open"]
    # The key's name: its API_KEYS_FILE name, or "full"/"read" for API_KEY/API_READ_KEY
    # (null on an open server).
    key_name: str | None = None
    # The workspaces the key may use ("default" is the default one); null: every one.
    workspaces: list[str] | None = None


class NotifyTestResponse(BaseModel):
    """POST /admin/notify-test: whether the test notification was delivered."""

    sent: bool
    # Why not, when it wasn't (never the webhook's path, which is its secret).
    error: str | None = None


class AuditEntryResponse(BaseModel):
    created_at: float
    workspace: str
    # e.g. document.delete, document.upload, backup.import (extensible).
    event: str
    # The kind of key used: full, read, open (no API_KEY), or system (background work).
    key: str
    client: str | None = None
    fields: dict[str, Any] = {}
    # Which key: its API_KEYS_FILE name, "full"/"read" for API_KEY/API_READ_KEY,
    # "system"; empty on an event recorded before named keys existed.
    key_name: str = ""


class AuditResponse(BaseModel):
    """GET /admin/audit: stored audit events (AUDIT_LOG_PATH), newest first."""

    entries: list[AuditEntryResponse]


class DoctorFindingResponse(BaseModel):
    # "warning" (something will go wrong or is at risk) or "note"; extensible.
    level: str
    # The setting (or document) it is about.
    subject: str
    message: str


class DoctorResponse(BaseModel):
    """GET /admin/doctor: risky configurations of this server. A report only."""

    findings: list[DoctorFindingResponse]

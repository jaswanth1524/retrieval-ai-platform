"""FastAPI request and response schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from api.calculation import MAX_FILTERS, NAME_MAX_CHARS, FilterTest, Operation, Period
from api.citations import ANSWER_STATUSES
from api.documents import MAX_TAGS_PER_DOCUMENT
from api.glossary import MAX_ENTRIES as GLOSSARY_MAX_ENTRIES
from api.glossary import MAX_MEANING_CHARS as GLOSSARY_MEANING_MAX_CHARS
from api.glossary import MAX_TERM_CHARS as GLOSSARY_TERM_MAX_CHARS
from api.settings import SUMMARY_DOCUMENTS_LIMIT, AnswerFormat, normalize_answer_language
from api.tracing import TRACE_DROP_REASONS

# Bounds for per-question retrieval/generation overrides accepted by QuestionRequest.
# rrf_k and fused_top_n stay server-only (hybrid retrieval / RRF fusion is spec-pinned
# by CLAUDE.md) — only these fields are ever user-adjustable per request.
REQUEST_RERANK_TOP_K_MAX = 50
REQUEST_MAX_CONTEXT_CHUNKS_MAX = 20
REQUEST_TEMPERATURE_MIN = 0.0
REQUEST_TEMPERATURE_MAX = 2.0
# One question's text (and a search query, and a rated question). The frontend's
# MAX_QUESTION_CHARS (src/utils/limits.ts) must match; tests/test_schemas_limits.py checks.
MAX_QUESTION_CHARS = 4000
# Providers a question may name per request (routes/questions.py's allowlist reads these).
RequestProvider = Literal["ollama", "openai", "openai_compatible", "anthropic"]

# Bounds for the client-sent conversation history on QuestionRequest. The server
# also has its own conversation_max_history_messages setting for further truncation;
# these are the hard request-shape limits enforced regardless of server config.
REQUEST_HISTORY_MAX_MESSAGES = 12
REQUEST_HISTORY_MESSAGE_MAX_CHARS = 4000

# Upper bound on the per-request search scope. Generous relative to any realistic
# self-hosted corpus — this exists to stop an unbounded client-supplied list, not to
# constrain legitimate scoping.
REQUEST_FILENAMES_MAX = 500
# A section filter on POST /search; stored labels are capped well below it
# (parsers.common.MAX_SECTION_CHARS).
SEARCH_SECTION_MAX_CHARS = 200

# Per-item caps on client-sent lists, which were capped only in count: one feedback row
# could carry ~1 MB of filenames, and question scopes are copied into every trace and
# answer-cache key. Generous on purpose: uploads cap names at 255 bytes, but documents
# indexed before that may carry longer ones; stored tags are at most 40 characters, but
# question tags are whitespace-collapsed before matching, so a padded one still works.
REQUEST_FILENAME_MAX_CHARS = 1024
REQUEST_TAG_MAX_CHARS = 128
# Names one POST /documents/missing may ask about (the body stays under the JSON cap).
MISSING_DOCUMENTS_MAX = 2000
# The most documents one page of GET /documents returns.
DOCUMENT_PAGE_MAX = 5000
# Trace ids are 32 hex characters (uuid4().hex).
REQUEST_TRACE_ID_MAX_CHARS = 64
# Feedback limits, shared with a backup restore (api/restore.py) so a restored row is one
# POST /feedback could have stored. A citation number is an answer's [n]: a few dozen at
# most, and an unbounded int overflowed sqlite's INTEGER into a 500.
FEEDBACK_EXCERPT_MAX_CHARS = 2000
FEEDBACK_CITED_FILENAMES_MAX = 50
FEEDBACK_CITATION_NUMBER_MAX = 1000
# Passages a question or search may be narrowed to (picked in the Search panel). Chunk
# ids are 20 hex characters (documents.build_chunk_id).
# A URL document's own refresh interval is at most a year (in minutes).
MAX_REFRESH_MINUTES = 525_600
REQUEST_CHUNK_IDS_MAX = 100
REQUEST_CHUNK_ID_MAX_CHARS = 64
RequestFilename = Annotated[str, StringConstraints(max_length=REQUEST_FILENAME_MAX_CHARS)]
RequestTag = Annotated[str, StringConstraints(max_length=REQUEST_TAG_MAX_CHARS)]
RequestChunkId = Annotated[
    str, StringConstraints(min_length=1, max_length=REQUEST_CHUNK_ID_MAX_CHARS)
]


# A sheet's or column's name, or a value, in a calculation's request.
CALCULATION_NAME_MAX_CHARS = NAME_MAX_CHARS


class PassageNarrowing(BaseModel):
    """Where in the documents to look, shared by POST /search and questions. Every field
    narrows the same hybrid search, fusion and rerank; none replaces them."""

    # Passages on a page in this range (either end optional): one that starts before
    # page_min but runs onto it (a passage crossing a page break) counts too.
    page_min: int | None = Field(default=None, ge=1)
    page_max: int | None = Field(default=None, ge=1)
    # Passages under exactly this section label (as citations show it).
    section: str | None = Field(default=None, min_length=1, max_length=SEARCH_SECTION_MAX_CHARS)
    # Documents to leave out.
    exclude_filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    # Only these passages, by chunk id.
    chunk_ids: list[RequestChunkId] | None = Field(
        default=None, min_length=1, max_length=REQUEST_CHUNK_IDS_MAX
    )
    # Passages to leave out, by chunk id ("answer again without this source").
    exclude_chunk_ids: list[RequestChunkId] | None = Field(
        default=None, min_length=1, max_length=REQUEST_CHUNK_IDS_MAX
    )
    # Documents uploaded in this range (Unix seconds, either end optional). Documents
    # indexed before upload times were recorded have none and are left out by it.
    uploaded_after: float | None = Field(default=None, ge=0)
    uploaded_before: float | None = Field(default=None, ge=0)
    # Documents whose own date (a PDF's or Office file's last-modified property) is in
    # this range. A document without one — most formats, and everything indexed before
    # dates were read, until re-indexed — is left out by either end.
    doc_date_after: float | None = Field(default=None, ge=0)
    doc_date_before: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _page_range_in_order(self) -> PassageNarrowing:
        if self.page_min is not None and self.page_max is not None:
            if self.page_min > self.page_max:
                raise ValueError("page_min must not be greater than page_max.")
        if self.uploaded_after is not None and self.uploaded_before is not None:
            if self.uploaded_after > self.uploaded_before:
                raise ValueError("uploaded_after must not be later than uploaded_before.")
        if self.doc_date_after is not None and self.doc_date_before is not None:
            if self.doc_date_after > self.doc_date_before:
                raise ValueError("doc_date_after must not be later than doc_date_before.")
        return self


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


class DocumentIngestResponse(BaseModel):
    """Completed document ingestion result (also embedded in a finished job status)."""

    filename: str
    sections_parsed: int
    chunks_ingested: int
    collection_name: str
    # The document was already indexed from these exact bytes, with current chunking
    # settings: nothing was parsed, embedded or written.
    unchanged: bool = False
    # Of chunks_ingested, how many kept their stored vectors (same text, same
    # chunking: not embedded again), and how many chunks of the previous version were
    # removed. 0 for a first upload.
    chunks_reused: int = 0
    chunks_removed: int = 0
    # Another indexed document in this workspace with exactly these bytes. Information
    # only: both are kept (and both are searched).
    duplicate_of: str | None = None
    # What indexing left out or couldn't read: a cap reached (MAX_OCR_PAGES, a
    # mailbox's message limit), a page OCR failed on. Empty when the whole was read.
    warnings: list[str] = []


class DocumentJobAcceptedResponse(BaseModel):
    """Response returned immediately when an upload is accepted for background ingestion."""

    job_id: str
    filename: str
    state: Literal["queued"]


class DocumentJobStatusResponse(BaseModel):
    """Current status of a background ingestion job."""

    job_id: str
    filename: str
    state: Literal["queued", "parsing", "embedding", "done", "failed"]
    chunks_total: int
    chunks_done: int
    error: str | None = None
    result: DocumentIngestResponse | None = None
    # True for a job stopped by DELETE /documents/jobs/{job_id} (state "failed").
    cancelled: bool = False
    # When the job was accepted (Unix time).
    created_at: float | None = None
    # True for a job that found the document already indexed from identical bytes and
    # left it as it was (state "done", nothing re-embedded).
    unchanged: bool = False
    # What started it: upload, url, reindex, restore, import or watch (extensible).
    kind: str = "upload"
    # A failed job POST /documents/jobs/{id}/retry can run again (a URL fetch, a
    # re-index); the others need the file sent again.
    retryable: bool = False


class DocumentJobListResponse(BaseModel):
    """A workspace's queued and running ingest jobs, oldest first: uploads from any
    client, the watched folder, a bulk re-index or a restore."""

    jobs: list[DocumentJobStatusResponse]


class DocumentListResponse(BaseModel):
    """Filenames currently indexed, for per-document query filtering."""

    filenames: list[str]
    chunk_counts: dict[str, int] = {}
    page_counts: dict[str, int] = {}
    # A filename ingested before byte_size/uploaded_at were stamped at ingest time
    # (api.documents.DocumentChunk) is simply absent from these two — not present with
    # a null value — since neither field exists in any of its points' payloads.
    byte_sizes: dict[str, int] = {}
    uploaded_ats: dict[str, float] = {}
    # Indexed by an older chunker (or before the version was recorded) — re-indexing
    # them applies the current chunking.
    stale_filenames: list[str] = []
    # With a page asked for: how many documents of the whole listing are stale.
    stale_total: int | None = None
    # Points left from more than one ingest, or fewer than the ingest meant to write (a
    # write cut off part way): re-indexing from the original repairs them.
    incomplete_filenames: list[str] = []
    # Have a stored original (RAW_DOCUMENT_DIR), so POST /documents/{f}/reindex works.
    reindexable_filenames: list[str] = []
    # Tagged documents only (PATCH /documents/{f}/tags); an untagged one is absent.
    tags: dict[str, list[str]] = {}
    # Documents fetched by URL (POST /documents/from-url): where from, without its query
    # string (POST /documents/{f}/refresh uses the full one). Uploads are absent.
    source_urls: dict[str, str] = {}
    # The scheduled refresh of each document fetched by URL.
    url_refresh: dict[str, UrlRefreshStatusResponse] = {}
    # The SHA-256 of each document's original bytes (absent for one indexed before it
    # was recorded): what `docrag sync` compares a local file with before sending it.
    content_sha256s: dict[str, str] = {}
    # Documents holding exactly the same bytes under different names (each group in
    # name order). Both copies are searched, and citations split between them.
    duplicate_groups: list[list[str]] = []
    # Only with limit/cursor/prefix/tag: how many documents matched the filters, and the
    # cursor of the next page (null on the last). Without them the whole listing is
    # returned, as it always was, and both are null.
    total: int | None = None
    next_cursor: str | None = None


class DuplicateGroupResponse(BaseModel):
    # Names in order; the first is the one `docrag dedupe --delete` keeps.
    filenames: list[str]
    byte_size: int | None = None
    chunk_count: int = 0


class DuplicateReportResponse(BaseModel):
    """GET /documents/duplicates: documents holding identical bytes under other names."""

    groups: list[DuplicateGroupResponse]
    # Documents beyond the first of each group: what deleting the copies removes.
    copies: int


class LocalDocument(BaseModel):
    name: RequestFilename
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class MissingDocumentsRequest(BaseModel):
    """Files a client holds (POST /documents/missing): which of them aren't indexed
    with exactly these bytes?"""

    documents: Annotated[list[LocalDocument], Field(max_length=MISSING_DOCUMENTS_MAX)]


class MissingDocumentsResponse(BaseModel):
    # Not indexed under that name, or indexed with other bytes (or from before hashes
    # were recorded): worth sending.
    missing: list[str]


class UrlRefreshStatusResponse(BaseModel):
    """A fetched document's scheduled refresh (URL_REFRESH_INTERVAL_MINUTES)."""

    # Its own interval in minutes (0 = never); null = the server's.
    refresh_minutes: int | None = None
    # The last scheduled check, when there was one since the state was kept.
    last_checked: float | None = None
    # unchanged, queued, failed or redirected (its URL now leads to another page, which
    # didn't replace it: refresh it and accept the new address). Extensible.
    last_outcome: str | None = None
    # Failed checks in a row (each one doubles the wait, up to a day).
    failures: int = 0
    # When it is next checked; null when it never is (the refresh is off, or its own
    # interval is 0).
    next_due: float | None = None


class DocumentVersionResponse(BaseModel):
    version: str
    # When it was replaced (Unix time).
    saved_at: float
    size: int


class DocumentVersionsResponse(BaseModel):
    """Earlier versions of a document's original (RAW_DOCUMENT_VERSIONS), newest first."""

    filename: str
    versions: list[DocumentVersionResponse]


class VersionTextSectionResponse(BaseModel):
    section: str
    page: int
    text: str


class DocumentVersionTextResponse(BaseModel):
    """GET /documents/{f}/versions/{v}/text: a stored version's text as it parses now
    (``current``: the original indexed now), section by section, for a diff."""

    filename: str
    version: str
    sections: list[VersionTextSectionResponse]
    # Past VERSION_TEXT_MAX_CHARS the rest is left out.
    truncated: bool = False


class DocumentRenameRequest(BaseModel):
    """POST /documents/{f}/rename."""

    # The whole new name, folders and file type included (the type can't change).
    new_name: str = Field(min_length=1, max_length=1024)


class DocumentRefreshRequest(BaseModel):
    """POST /documents/{f}/refresh (the body may be left out)."""

    # The document's URL now leads to another page than before (a 409 says where): take
    # what is there as its new version, and that address as the one it is fetched from.
    accept_redirect: bool = False


class DocumentRefreshResponse(BaseModel):
    """POST /documents/{f}/refresh when the source said nothing changed (304)."""

    filename: str
    unchanged: bool = True


class DocumentTagsRequest(BaseModel):
    """Replace a document's tags. An empty list removes them all."""

    tags: list[str] = Field(max_length=MAX_TAGS_PER_DOCUMENT)


class DocumentTagsResponse(BaseModel):
    filename: str
    tags: list[str]


class DocumentReindexAllResponse(BaseModel):
    """Result of re-indexing every stale document that has a stored original."""

    jobs: list[DocumentJobAcceptedResponse]
    # Stale and re-indexable, but the ingest backlog was full; retry later.
    deferred: list[str] = []
    # Already being indexed (an earlier re-index, or an upload): not queued twice.
    in_progress: list[str] = []
    # Could not be queued (logged on the server); the others were.
    failed: list[str] = []
    # Stale, but no stored original to re-index from (re-upload them).
    no_original: list[str] = []
    # Stale, but the stored original is older than what is indexed: re-indexing it would
    # bring the old text back (re-upload the current files).
    originals_outdated: list[str] = []


class DocumentDeleteResponse(BaseModel):
    """Result of removing an indexed document's chunks."""

    filename: str
    points_deleted: int


class FeedbackRequest(BaseModel):
    """A thumbs up/down rating of an assistant answer, optionally one citation.

    Denormalized rather than trace_id-only: the client already holds the question,
    answer, and cited filenames for the turn being rated, and TraceStore's ring
    buffer can evict trace_id before this ever reaches durable storage.
    """

    trace_id: str | None = Field(default=None, max_length=REQUEST_TRACE_ID_MAX_CHARS)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    answer_excerpt: str = Field(min_length=1, max_length=FEEDBACK_EXCERPT_MAX_CHARS)
    cited_filenames: list[RequestFilename] = Field(
        default_factory=list, max_length=FEEDBACK_CITED_FILENAMES_MAX
    )
    rating: Literal["up", "down"]
    # Set only when the rating targets one specific citation (its [n] source_number
    # as shown in the answer), rather than the answer as a whole.
    citation_source_number: int | None = Field(default=None, ge=1, le=FEEDBACK_CITATION_NUMBER_MAX)
    # What was rated: an answer to a question (the default, and all a client that
    # predates this sends), a suggested follow-up question, or a summary/comparison.
    # Only "question" ratings become retrieval labels (eval/feedback_dataset.py).
    kind: Literal["question", "follow_up", "summary"] = "question"


class FeedbackResponse(BaseModel):
    """Confirmation that a feedback rating was recorded."""

    id: str


FEEDBACK_LIST_MAX_LIMIT = 500


class FeedbackItemResponse(BaseModel):
    """One recorded rating, as stored — the denormalized row, not a trace_id join."""

    id: str
    trace_id: str | None
    question: str
    answer_excerpt: str
    cited_filenames: list[str]
    rating: Literal["up", "down"]
    citation_source_number: int | None
    created_at: float
    kind: Literal["question", "follow_up", "summary"] = "question"
    # The name of the key that gave it (API_KEYS_FILE), "full"/"read"/"open"; "" when
    # recorded before names were.
    key_name: str = ""


class FeedbackListResponse(BaseModel):
    """Recently recorded ratings, newest first."""

    feedback: list[FeedbackItemResponse]


class DocumentChunkResponse(BaseModel):
    """One stored chunk of a document, for the source viewer."""

    chunk_id: str
    page: int
    section: str
    text: str
    chunk_ordinal: int | None = None
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None


class OutlineEntryResponse(BaseModel):
    """Where a section (or a page) starts: open the viewer around ``chunk_id``."""

    section: str
    page: int
    chunk_id: str


class DocumentOutlineResponse(BaseModel):
    """GET /documents/{filename}/outline: the document's sections and pages, in order,
    each with its first passage — for a table of contents and "go to page"."""

    filename: str
    total_chunks: int
    sections: list[OutlineEntryResponse]
    # Each page's first passage (the pages that hold one).
    pages: list[OutlineEntryResponse]
    # More sections than OUTLINE_MAX_SECTIONS: the list stops there.
    truncated: bool = False


class DocumentContentResponse(BaseModel):
    """A document reconstructed from its stored chunks, in ordinal order."""

    filename: str
    chunks: list[DocumentChunkResponse]
    # Every chunk the document has; with `around` or `start`/`end`, `chunks` is a page.
    total_chunks: int | None = None
    # With `around`: whether that chunk still exists (a re-index changes chunk ids).
    target_found: bool | None = None


class TimingsResponse(BaseModel):
    """Per-stage wall-clock latency, in milliseconds, for one answer."""

    embed_ms: float
    search_ms: float
    rerank_ms: float
    generate_ms: float
    total_ms: float
    # 0.0 when no history was sent, or when CONVERSATION_CONDENSE_ENABLED is off.
    condense_ms: float = 0.0
    # LLM generation of alternative query phrasings, which runs BEFORE embedding. 0.0
    # when QUERY_EXPANSION_ENABLED is off (the default) or it produced no variants.
    query_expansion_ms: float = 0.0
    # Neighbour/context expansion after rerank (small-to-big). 0.0 when
    # CONTEXT_NEIGHBOR_RADIUS is 0. Previously folded into rerank_ms.
    context_expansion_ms: float = 0.0
    # The zero-citation retry's LLM round trip. 0.0 when it didn't fire, which is the
    # common case. generate_ms now excludes it in both response modes.
    citation_retry_ms: float = 0.0
    # Part of rerank_ms spent queued behind another question's rerank (the model scores
    # one question at a time). 0.0 when nothing was ahead of it.
    rerank_wait_ms: float = 0.0
    # Request start to the first streamed answer token. 0.0 on /questions (nothing
    # streams) and on answers served from the cache.
    first_token_ms: float = 0.0


class PromptMessageResponse(BaseModel):
    """One message from the exact prompt sent to the generation provider."""

    role: Literal["system", "user", "assistant"]
    content: str


class TraceConfigResponse(BaseModel):
    """Effective per-request settings a trace was generated under."""

    llm_provider: str
    rerank_top_k: int
    max_context_chunks: int
    llm_temperature: float
    rerank_min_score: float
    fused_top_n: int
    filenames: list[str] | None
    # The tag scope the question was asked under; None when it wasn't tag-scoped.
    tags: list[str] | None = None
    reranker_model: str | None = None
    answer_format: str = "default"
    answer_language: str = ""
    # The question's passage narrowing (page_min, page_max, section, chunk_ids,
    # exclude_filenames — only the ones given); None when it had none.
    narrowing: dict[str, Any] | None = None
    # The model the provider was asked for (LiteLLM's name).
    llm_model: str | None = None
    # Neighbouring passages added per side (0: the matched passages only) and how many
    # closest passages are used when none clears the bar (0: none).
    context_neighbor_radius: int | None = None
    rerank_fallback_count: int | None = None
    # Ranking settings that move scores or order (null on traces from before they were
    # recorded): what a trace comparison needs to explain a difference.
    rerank_candidates: int | None = None
    rerank_relative_floor: float | None = None
    recency_boost_weight: float | None = None
    # Pass 30's ordering options (null on older traces).
    archived_document_penalty: float | None = None
    rerank_dense_blend: float | None = None
    rerank_dense_blend_below: float | None = None
    query_expansion_enabled: bool | None = None
    reranker_onnx_file: str | None = None
    context_neighbor_max_chars: int | None = None
    # Also moved selection or the answer (None on traces from before pass 17).
    context_diversity_enabled: bool | None = None
    context_diversity_max_similarity: float | None = None
    citation_retry_mode: str | None = None
    llm_max_tokens: int | None = None
    query_expansion_count: int | None = None
    # The optional searches and calculations, and how much of a passage the reranker read
    # (None on traces from before they were recorded).
    multi_hop_retrieval: str | None = None
    query_decomposition_enabled: bool | None = None
    query_decomposition_max_parts: int | None = None
    insufficient_context_second_hop: bool | None = None
    spreadsheet_calculations: bool | None = None
    rerank_max_passage_chars: int | None = None
    rerank_passage_window: str | None = None


class TraceCandidateResponse(BaseModel):
    """One fused retrieval candidate's journey through rerank and context selection."""

    point_id: str
    filename: str
    page: int
    section: str
    chunk_id: str
    retrieval_score: float
    rerank_score: float | None
    kept: bool
    # Declared extensible: traces gain drop reasons as retrieval gains stages, and a
    # client should show an unknown one as-is (the UI does) rather than reject it.
    drop_reason: str | None = Field(
        json_schema_extra={"x-extensible-enum": list(TRACE_DROP_REASONS)}
    )
    selected_for_context: bool
    neighbor_expanded: bool
    # Its [n] in the prompt (null: not in the prompt), and whether the answer cited it.
    source_number: int | None = None
    cited: bool = False
    # Its rank on the dense and the BM25 leg before fusion (null: not returned by that
    # leg, or not recorded — TRACE_LEG_RANKS when Qdrant fuses).
    dense_rank: int | None = None
    sparse_rank: int | None = None
    # On an answer across workspaces: the workspace it was found in ("" the default).
    workspace: str | None = None
    # What was worked out over its whole sheet for the prompt.
    calculation: CitedCalculation | None = None


class TraceSummaryResponse(BaseModel):
    """One row of the trace list — enough to pick a trace without fetching it."""

    trace_id: str
    created_at: float
    question: str
    mode: Literal["sync", "stream"]
    status: Literal["ok", "insufficient_context", "error"]
    llm_provider: str | None
    total_ms: float | None
    candidate_count: int
    kept_count: int
    # citations.answer_status ("answered", "uncited", "insufficient_context",
    # "no_context", ...); None on errors and on traces from before it was recorded.
    answer_status: str | None = None
    # The best cross-encoder score among its candidates (how well anything matched).
    top_rerank_score: float | None = None


class TraceListResponse(BaseModel):
    """Recent query traces, newest first."""

    traces: list[TraceSummaryResponse]


class CalibrateRequest(BaseModel):
    """POST /admin/calibrate: the request's workspace's relevance bar, from its traces."""

    # What decides each side, as GET /traces/score-report's ``labels``.
    labels: Literal["model", "feedback"] = "model"
    # Write the suggested bar into the workspace's settings (WORKSPACE_SETTINGS_PATH);
    # without it, only the report.
    apply: bool = False


class ScoreReportResponse(BaseModel):
    """GET /traces/score-report: the best rerank score of each traced question, for
    questions answered against questions not answered, and a suggested
    RERANK_MIN_SCORE when there are enough of both."""

    current_min_score: float
    # SCORE_BINS + 1 edges over [0, 1]; answered[i] counts scores in [edge i, edge i+1).
    bin_edges: list[float]
    answered: list[int]
    unanswered: list[int]
    answered_count: int
    unanswered_count: int
    suggested_min_score: float | None = None
    note: str
    # Traced questions whose best score lies between the current and the suggested bar.
    would_change: int = 0
    # POST /admin/calibrate with apply: the suggested bar is now the workspace's.
    applied: bool = False
    # Traced questions left out: scored by another reranker, about picked passages, or
    # summaries (left_out); outside the asked-for since/bar (filtered_out).
    left_out: int = 0
    filtered_out: int = 0
    # What decided each side: "model" (the answer's status) or "feedback" (people's
    # ratings, ``labels=feedback``).
    labels: str = "model"


class TraceSettingChangeResponse(BaseModel):
    name: str
    a: Any = None
    b: Any = None


class TraceCandidateChangeResponse(BaseModel):
    point_id: str
    filename: str
    page: int
    section: str = ""
    chunk_id: str
    rank_a: int | None = None
    rank_b: int | None = None
    score_a: float | None = None
    score_b: float | None = None
    selected_a: bool = False
    selected_b: bool = False
    drop_reason_a: str | None = None
    drop_reason_b: str | None = None


class TraceDiffResponse(BaseModel):
    """GET /traces/{a}/diff/{b}: the settings that differ and the candidates whose
    rank, selection or drop reason moved between two traces."""

    question_a: str
    question_b: str
    same_answer: bool
    settings: list[TraceSettingChangeResponse]
    candidates: list[TraceCandidateChangeResponse]


class TraceRerunRequest(BaseModel):
    """POST /traces/{id}/rerun: ranking settings to try (each optional; unset ones are
    those the question was asked with, or the server's where the trace has none)."""

    rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    rerank_top_k: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    rerank_relative_floor: float | None = Field(default=None, ge=0.0, le=1.0)
    recency_boost_weight: float | None = Field(default=None, ge=0.0, le=1.0)


class TraceWhatIfRequest(BaseModel):
    """POST /traces/what-if: ranking settings to try on the latest traced questions
    (each optional; unset ones are those each question was asked with)."""

    rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    rerank_relative_floor: float | None = Field(default=None, ge=0.0, le=1.0)
    rerank_fallback_count: int | None = Field(default=None, ge=0, le=20)
    # The latest this many traced questions (summaries and picked passages left out).
    limit: int = Field(default=20, ge=1, le=100)
    # Only those that went unanswered (insufficient_context, no_context).
    only_unanswered: bool = True


class TraceWhatIfItemResponse(BaseModel):
    trace_id: str
    question: str
    # Answered from the documents when it was asked; would be under the settings tried.
    answered_before: bool
    would_answer: bool
    # Only from the closest passages (the weak-match fallback).
    weak_matches: bool = False
    top_score: float | None = None
    error: str | None = None


class TraceWhatIfResponse(BaseModel):
    """The latest traced questions searched again under other ranking settings
    (retrieval only, nothing stored): how many would be answered from the documents."""

    settings: dict[str, float | int]
    checked: int
    would_answer: int
    # Unanswered then, answered now; answered then, not now.
    newly_answered: int
    newly_unanswered: int
    items: list[TraceWhatIfItemResponse]
    # RECHECK_TIME_BUDGET_SECONDS ran out before every question was searched.
    stopped_early: bool = False


class TraceRerunResponse(BaseModel):
    """A traced question searched again under other ranking settings (no answer is
    written): whether passages would reach the prompt, and how the ranking moved."""

    query: str
    settings: dict[str, float | int]
    # Passages cleared the bar and would be sent to the model.
    would_answer: bool
    # Only the closest passages would be (the weak-match fallback).
    weak_matches: bool
    diff: TraceDiffResponse
    candidates: list[TraceCandidateResponse]


class QueryRecheckItemResponse(BaseModel):
    question: str
    status: str
    # Some passage now clears RERANK_MIN_SCORE (searched over the whole workspace).
    covered_now: bool
    top_score: float | None = None
    top_filename: str | None = None
    top_chunk_id: str | None = None
    # Why this one couldn't be searched (the rest were).
    error: str | None = None


class QueryRecheckResponse(BaseModel):
    """POST /query-log/recheck: the latest questions that went unanswered, searched
    again (retrieval only, no LLM call) against the documents as they are now."""

    checked: int
    covered_now: int
    items: list[QueryRecheckItemResponse]
    # RECHECK_TIME_BUDGET_SECONDS ran out before every question was searched.
    stopped_early: bool = False


class QueryLogEntryResponse(BaseModel):
    """One logged question or summary (QUERY_LOG_ENABLED)."""

    created_at: float
    question: str
    # The trace's status: ok, insufficient_context (not answered from the documents),
    # error. Extensible.
    status: str
    # Best passage score (0-1) the question found; None for a summary.
    top_score: float | None = None
    mode: str
    trace_id: str | None = None
    # The documents the answer was drawn from (empty for rows logged before this).
    filenames: list[str] = []
    # "question" or "summary".
    kind: str = "question"
    # Served from the answer cache (or by joining the same question in flight).
    cached: bool = False
    # True when ``filenames`` are the documents the answer cited; False when they are
    # the prompt's (an answer citing none), a summary's, or the row predates this.
    filenames_cited: bool = False
    # What was searched when it differs from ``question``: a follow-up's rewrite.
    retrieval_query: str | None = None
    # The documents, tags, dates or passages the question was limited to (None: all).
    scope: dict[str, Any] | None = None
    # The name of the key that asked (API_KEYS_FILE; "full"/"read"/"open"); "" when
    # logged before names were.
    key_name: str = ""


class QueryLogResponse(BaseModel):
    queries: list[QueryLogEntryResponse]


class UsageResponse(BaseModel):
    """Tokens the provider reported for an answer's LLM calls: the condense, query
    expansion, the answer, its citation retry, a summary's notes, and (on POST
    /questions) the follow-ups; a stream's `done` comes before its follow-ups."""

    prompt_tokens: int
    completion_tokens: int
    # An estimate at the hosted model's list price (LiteLLM's bundled table); absent for
    # local providers and models it doesn't list.
    cost_usd: float | None = None


class TraceDetailResponse(BaseModel):
    """Full per-query debug trace: candidates, the exact prompt, and timings."""

    trace_id: str
    created_at: float
    question: str
    mode: Literal["sync", "stream"]
    status: Literal["ok", "insufficient_context", "error"]
    config: TraceConfigResponse | None
    candidates: list[TraceCandidateResponse]
    prompt_messages: list[PromptMessageResponse] | None
    answer: str | None
    cited_source_numbers: list[int]
    timings: TimingsResponse | None
    error: str | None
    # None when no history was sent, condense was disabled, or the condense call
    # failed/returned empty and the pipeline fell back to the raw question.
    condensed_question: str | None = None
    # Why condense did not run, or did not use the model's output as returned:
    # "standalone", "disabled", "failed", "empty", "cleaned", "rejected: ...".
    condense_note: str | None = None
    # The kept candidates scored under RERANK_MIN_SCORE (the weak-match fallback).
    weak_matches: bool = False
    history_message_count: int = 0
    # Alternative query phrasings used for multi-query retrieval (empty when disabled).
    query_variants: list[str] = Field(default_factory=list)
    # The workspace's word-list entries the question used ("PTO: annual leave").
    glossary_terms: list[str] = Field(default_factory=list)
    # True when a zero-citation answer was retried and the retry supplied citations.
    citation_retry_used: bool = False
    # True when a zero-citation answer had citations added by matching its sentences to
    # the sources (CITATION_RETRY_MODE), without a second LLM call.
    citation_backfilled: bool = False
    unsupported_claims: int = 0
    unsupported_numbers: int = 0
    # The answer's LLM reply was reused from an identical earlier call (PROMPT_CACHE_SIZE).
    prompt_cached: bool = False
    # The provider read far less of the prompt than was sent: cut to fit its context
    # window, grounding rules first (raise OLLAMA_NUM_CTX).
    prompt_cut: bool = False
    # The X-Request-ID of the request that asked it, to find its log lines.
    request_id: str | None = None
    usage: UsageResponse | None = None
    # The answer's status as the response gave it (answered, uncited,
    # insufficient_context, no_context, ...); null on errors and older traces.
    answer_status: str | None = None
    # The answer stopped at the token limit.
    truncated: bool = False
    # History messages left out of the prompt to fit the context window.
    dropped_history_messages: int = 0
    # "question", or "summary" (whose question is its task line).
    kind: str = "question"
    # The LLM_FALLBACK_PROVIDER model, when it answered one of this trace's LLM calls.
    fallback_model: str | None = None
    # An answer across workspaces: every one it searched ("" the default); empty for
    # one workspace. It can't be continued or rerun.
    spans: list[str] = []


class HistoryMessageRequest(BaseModel):
    """One prior turn of client-sent conversation history."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=REQUEST_HISTORY_MESSAGE_MAX_CHARS)


# Workspaces one search or answer may span (each is a full search and rerank).
SEARCH_WORKSPACES_MAX = 10


class QuestionRequest(PassageNarrowing):
    """Question-answering request."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    llm_provider: RequestProvider | None = None
    rerank_top_k: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    max_context_chunks: int | None = Field(default=None, ge=1, le=REQUEST_MAX_CONTEXT_CHUNKS_MAX)
    llm_temperature: float | None = Field(
        default=None, ge=REQUEST_TEMPERATURE_MIN, le=REQUEST_TEMPERATURE_MAX
    )
    # Restricts retrieval to these documents only, when given. None/omitted searches
    # the whole collection — the pre-existing behavior. Capped like every other
    # list-valued request field here: it becomes a Qdrant MatchAny filter that gets
    # rebuilt once per query variant when query expansion is on, so an unbounded list
    # is unbounded server-side work driven entirely by the client.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    # Prior turns of the conversation, oldest first. None/omitted (the pre-existing
    # behavior) skips the condense step entirely — the server itself stores no
    # conversation state, the client resends what it wants remembered each request.
    history: list[HistoryMessageRequest] | None = Field(
        default=None, max_length=REQUEST_HISTORY_MAX_MESSAGES
    )
    # Restricts retrieval to documents carrying any of these tags (and, with
    # `filenames`, also to those files).
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # False skips the answer cache's lookup (Regenerate); the new answer is still cached.
    use_cache: bool = True
    # This answer's layout and language, over ANSWER_FORMAT / ANSWER_LANGUAGE.
    answer_format: AnswerFormat | None = None
    answer_language: str | None = Field(default=None, max_length=40)
    # Stricter answers, for checking what the documents say: only the matched passages
    # in the prompt (no neighbouring text), and no answer from weak matches (nothing
    # cleared the relevance bar: "not found", rather than the closest passages).
    passages_only: bool = False
    strong_matches_only: bool = False
    workspaces: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=SEARCH_WORKSPACES_MAX,
        description="Answer from these workspaces together (WORKSPACES_ENABLED; "
        '"default" is the default one) instead of the request\'s alone: each is '
        "searched with its own settings, the passages merged by rerank score, and each "
        "citation names its workspace. The request's workspace (X-Workspace) sets the "
        "model and answer settings. The key must be allowed every one. Not cached; an "
        "answer across workspaces can't be continued or rerun.",
    )

    @field_validator("answer_language", mode="after")
    @classmethod
    def _check_answer_language(cls, value: str | None) -> str | None:
        return None if value is None else normalize_answer_language(value)

    @model_validator(mode="after")
    def _validate_context_within_rerank(self) -> QuestionRequest:
        # Shape-level rule (both fields present and internally inconsistent) -> 422
        # via FastAPI's built-in validation error handler. This is distinct from the
        # fused_top_n business rule in RagPipeline.answer, which depends on live
        # server config and therefore surfaces as a 400 through RetrievalConfigError.
        if (
            self.rerank_top_k is not None
            and self.max_context_chunks is not None
            and self.max_context_chunks > self.rerank_top_k
        ):
            raise ValueError("max_context_chunks cannot exceed rerank_top_k.")
        return self


# Messages one chat completion request may carry; only the newest are used.
CHAT_MAX_MESSAGES = 2000


class ChatCompletionPart(BaseModel):
    """One part of a message whose content is a list (text, or an image and so on)."""

    type: str
    text: str | None = None


class ChatCompletionMessage(BaseModel):
    role: str
    content: str | list[ChatCompletionPart] | None = None


class ChatStreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    """POST /v1/chat/completions: a chat in the OpenAI format. The last message is the
    question and the ones before it its history. Other fields of the format (model,
    temperature, max_tokens, tools and so on) are accepted and not used."""

    messages: list[ChatCompletionMessage] = Field(min_length=1, max_length=CHAT_MAX_MESSAGES)
    model: str | None = None
    stream: bool | None = False
    stream_options: ChatStreamOptions | None = None
    # DocRAG's own: as on POST /questions.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


# Questions one POST /questions/batch answers (each its own retrieval and LLM call).
BATCH_MAX_QUESTIONS = 20

BatchQuestion = Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUESTION_CHARS)]


class BatchQuestionRequest(QuestionRequest):
    """Several questions answered one after another, with the same scope and options
    (POST /questions/batch): a checklist of questions over a set of documents. No
    conversation history: each question stands alone."""

    question: str = Field(default="", max_length=0)
    questions: list[BatchQuestion] = Field(min_length=1, max_length=BATCH_MAX_QUESTIONS)
    history: list[HistoryMessageRequest] | None = Field(default=None, max_length=0)
    # One workspace per batch (its X-Workspace).
    workspaces: list[str] | None = Field(default=None, max_length=0)


class CitationSpanResponse(BaseModel):
    """The passage of a cited chunk an answer's claim rests on (see api/citations.py)."""

    # Code-point offsets into the chunk's full text (GET /documents/{f}/content).
    start: int
    end: int
    # The passage itself: a client indexing strings differently finds it by search.
    quote: str


class CalculationFilter(BaseModel):
    """One condition on a sheet's rows. Numbers compare as numbers and dates
    (YYYY-MM-DD) as dates; text is matched whatever its letter case."""

    column: str = Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    test: FilterTest = "equals"
    value: str = Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)


class CalculationQuery(BaseModel):
    """A calculation over every row of a spreadsheet's sheet."""

    operation: Operation
    # The column to take it of; may be left out only for "count" (the rows themselves).
    # "count_distinct" is how many different values it holds.
    column: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    # May be left out when only one sheet has the columns named.
    sheet: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    filters: list[CalculationFilter] = Field(default=[], max_length=MAX_FILTERS)
    # A column to give one result for each value of.
    group_by: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    # With `group_by` naming a column of dates: one result for each month ("2026-03"),
    # quarter ("2026-Q1") or year.
    group_by_period: Period | None = None


class CalculationGroupResponse(BaseModel):
    group: str
    # null: no row of the group has a number in the column.
    value: str | None
    rows_used: int


class CalculationResponse(BaseModel):
    """POST /documents/{filename}/calculate."""

    filename: str
    # What was worked out, with the sheet and the columns as the file names them.
    query: CalculationQuery
    # As the sheet writes it ("$1,200.30", "25%"); null when no row had a number.
    value: str | None
    # Rows the filters let through, and those of them with no number in the column.
    rows_matched: int
    rows_skipped: int
    rows_used: int
    # Rows that are totals themselves, left out of the calculation.
    total_rows: int
    # The rows it was worked out from, by their number in the sheet: "4-9, 12".
    rows: str
    # With `group_by`: one result per value (or per month, quarter or year), the largest first.
    groups: list[CalculationGroupResponse] = []
    # "min" and "max": the first rows holding the value.
    held_by: list[str] = []
    # What reading the file left out (hidden rows).
    notes: list[str] = []


class CitedCalculation(BaseModel):
    """A figure an answer took from a calculation over the cited passage's whole sheet
    (SPREADSHEET_CALCULATIONS)."""

    query: CalculationQuery
    value: str | None
    rows_used: int
    rows_skipped: int
    # The calculation in words, as the model read it.
    text: str


class CitationResponse(BaseModel):
    """Citation metadata returned with an answer."""

    source_number: int
    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    # Empty in the `sources` frame (sent before the answer exists) and when no passage
    # matched the answer closely enough to point at.
    spans: list[CitationSpanResponse] = []
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None
    # The cross-encoder's score for this passage, in [0, 1] (absent on answers cached
    # before it was recorded).
    rerank_score: float | None = None
    # On an answer across workspaces (`workspaces`): the workspace the passage is in
    # ("" the default); open it there.
    workspace: str | None = None
    # The figure was worked out over the passage's whole sheet, not read in it.
    calculation: CitedCalculation | None = None


class ChatCompletionResponseMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    # The answer, with its sources listed under it.
    content: str


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatCompletionResponseMessage
    finish_reason: str


class ChatCompletionUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatCompletionResponse(BaseModel):
    """An answer as a chat completion, with DocRAG's own fields beside the format's."""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: ChatCompletionUsage
    sources: list[CitationResponse]
    answer_status: str
    trace_id: str | None = None


class ChatModelResponse(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int = 0
    owned_by: str = "docrag"


class ChatModelsResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[ChatModelResponse]


class BatchAnswerResponse(BaseModel):
    question: str
    # The answer, or why this question failed (the others still ran).
    answer: QuestionResponse | None = None
    error: str | None = None


class BatchQuestionResponse(BaseModel):
    answers: list[BatchAnswerResponse]


class ExtractionFieldRequest(BaseModel):
    # How the value is named in the table (letters, digits, spaces, _ and -).
    name: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[\w -]+$")]
    # What to look for, for the model ("the total contract value, with its currency").
    description: Annotated[str, StringConstraints(max_length=300)] = ""


class ExtractionRequest(BaseModel):
    """POST /extractions: these fields read out of each of these documents."""

    fields: Annotated[list[ExtractionFieldRequest], Field(min_length=1, max_length=20)]
    filenames: Annotated[list[RequestFilename], Field(min_length=1, max_length=50)]


class ExtractedValueResponse(BaseModel):
    field: str
    # "found" (a value citing the document), "unsupported" (a value citing none of its
    # passages), "not_in_source" (its figure isn't in the passages it cites), "not_found"
    # or "not_read" (its model call failed; the row's ``incomplete`` says why). Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "found",
                "unsupported",
                "not_in_source",
                "not_found",
                "not_read",
            ]
        }
    )
    value: str | None = None
    sources: list[CitationResponse] = []


class ExtractionRowResponse(BaseModel):
    filename: str
    values: list[ExtractedValueResponse] = []
    # Why this document couldn't be read (the others still were).
    error: str | None = None
    # The model's reply stopped at the token limit: fields after the cut read as
    # not found (a smaller field list per run, or a higher LLM_MAX_TOKENS, reads them).
    truncated: bool = False
    # The model server read only part of a prompt (raise OLLAMA_NUM_CTX): fields whose
    # passages it never saw read as not found.
    prompt_cut: bool = False
    # Fields whose model call failed, and why, when others were read.
    incomplete: str | None = None


class ExtractionStartedResponse(BaseModel):
    """POST /extractions: the job to follow (GET /extractions/{id})."""

    extraction_id: str
    total: int


class ExtractionResponse(BaseModel):
    """An extraction: its rows so far, in the order the documents were asked for."""

    extraction_id: str
    # "queued", "running", "done", "cancelled" or "failed". Extensible.
    state: str = Field(
        json_schema_extra={
            "x-extensible-enum": ["queued", "running", "done", "cancelled", "failed"]
        }
    )
    fields: list[str]
    total: int
    done: int
    rows: list[ExtractionRowResponse]
    created_at: float
    finished_at: float | None = None
    error: str | None = None


RegisterName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class RegisterCreateRequest(BaseModel):
    """POST /registers: a finished extraction kept as a register. It covers the documents
    the extraction read, unless told to cover more: each one costs model calls."""

    name: RegisterName
    extraction_id: str = Field(max_length=64)
    # Every document with any of these tags, now and later.
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # Every document of the workspace, now and later.
    all_documents: bool = False

    @model_validator(mode="after")
    def _validate_one_scope(self) -> RegisterCreateRequest:
        if self.tags and self.all_documents:
            raise ValueError("Give tags or all_documents, not both.")
        return self


class RegisterRenameRequest(BaseModel):
    name: RegisterName


class RegisterFieldResponse(BaseModel):
    name: str
    description: str = ""


class RegisterResponse(BaseModel):
    id: str
    name: str
    fields: list[RegisterFieldResponse]
    # What it covers: these documents, those with any of the tags, or every one.
    filenames: list[str] | None = None
    tags: list[str] = []
    all_documents: bool = False
    created_at: float
    # The name of the key that made it.
    created_by: str
    # The indexed documents it covers, and of them those not read (again) yet and those
    # that couldn't be.
    documents: int
    waiting: int
    failed: int
    # Whether new and changed documents are read (EXTRACTION_ENABLED).
    updating: bool


class RegisterListResponse(BaseModel):
    registers: list[RegisterResponse]


class RegisterSourceResponse(BaseModel):
    """The passage a value was read from."""

    page: int
    section: str
    chunk_id: str
    quotes: list[str] = []


class RegisterValueResponse(BaseModel):
    field: str
    # As an extracted value's (ExtractedValueResponse). Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "found",
                "unsupported",
                "not_in_source",
                "not_found",
                "not_read",
            ]
        }
    )
    value: str | None = None
    sources: list[RegisterSourceResponse] = []


class RegisterRowResponse(BaseModel):
    """One document of a register."""

    filename: str
    # "read"; "changed": its values are of an earlier version, and it is read again;
    # "waiting": not read yet; "failed": it couldn't be read (``error``). Extensible.
    state: str = Field(
        json_schema_extra={"x-extensible-enum": ["read", "changed", "waiting", "failed"]}
    )
    values: list[RegisterValueResponse] = []
    error: str | None = None
    # As an extraction's row.
    truncated: bool = False
    prompt_cut: bool = False
    incomplete: str | None = None
    read_at: float | None = None
    # The version of the document the values were read from.
    content_sha256: str | None = None
    # The filtered fields this document can't be held against: no value, one its document
    # doesn't surely state, another currency, or one that isn't an amount or a date as it
    # stands. It is shown all the same.
    uncertain: list[str] = []


class RegisterRowsResponse(BaseModel):
    """GET /registers/{id}: a page of its rows, filtered and sorted."""

    register_info: RegisterResponse
    rows: list[RegisterRowResponse]
    # The rows the filters leave, on every page, and how many of them are uncertain.
    total: int
    uncertain: int


class BatchJobStartedResponse(BaseModel):
    """POST /questions/batch/jobs: the job to follow (GET /questions/batch/jobs/{id})."""

    batch_id: str
    total: int


class BatchJobResponse(BaseModel):
    """A background batch: its answers so far, in question order."""

    batch_id: str
    # "queued", "running", "done", "cancelled" or "failed". Extensible.
    state: str = Field(
        json_schema_extra={
            "x-extensible-enum": ["queued", "running", "done", "cancelled", "failed"]
        }
    )
    total: int
    done: int
    answers: list[BatchAnswerResponse]
    created_at: float
    finished_at: float | None = None
    error: str | None = None


class AnswerCheckResponse(BaseModel):
    """One sentence of an answer against the passages it cites (ANSWER_SELF_CHECK)."""

    sentence: str
    # "supported" / "numbers_differ" / "unsupported" / "no_claim", as /questions/verify,
    # and "other_language": written in another language than the passages it cites, so
    # only its figures were compared.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "supported",
                "numbers_differ",
                "unsupported",
                "no_claim",
                "other_language",
            ]
        }
    )
    # The source (its [n]) whose words support it, when one does.
    source_number: int | None = None
    quote: str | None = None
    missing_numbers: list[str] = []


class QuestionResponse(BaseModel):
    """Grounded answer response."""

    answer: str
    sources: list[CitationResponse]
    timings: TimingsResponse | None = None
    trace_id: str | None = None
    # Served from the answer cache: no retrieval or generation ran for this request.
    cached: bool = False
    # "no_context": retrieval found nothing to use (nothing cleared the rerank bar, with
    # RERANK_FALLBACK_COUNT=0); "insufficient_context": the model said the documents
    # don't cover the question (citing nothing, or citing only to say so); "uncited": it
    # answered without citing a source. Extensible: show an unknown value as "answered".
    answer_status: str = Field(
        default="answered", json_schema_extra={"x-extensible-enum": list(ANSWER_STATUSES)}
    )
    # Best cross-encoder score (0-1) among the candidates, whether or not it was kept.
    top_rerank_score: float | None = None
    # The relevance bar the answer was given under (RERANK_MIN_SCORE or the
    # workspace's), to compare top_rerank_score with.
    rerank_min_score: float | None = None
    # No passage cleared RERANK_MIN_SCORE: the answer comes from the closest ones
    # (RERANK_FALLBACK_COUNT), which the model was told match the question only weakly.
    weak_matches: bool = False
    # The provider stopped at the token limit (LLM_MAX_TOKENS): the answer is cut off.
    truncated: bool = False
    # Continuing (POST /questions/continue) added nothing: the model replied empty or
    # only repeated the answer. It is still cut off; another Continue would most likely
    # do the same (raise LLM_MAX_TOKENS, or ask again).
    nothing_added: bool = False
    # The model cited nothing; its citations were added by matching its sentences to the
    # sources (CITATION_RETRY_MODE), so check them ("auto-cited" in the UI).
    citation_backfilled: bool = False
    unsupported_claims: int = 0
    unsupported_numbers: int = 0
    # The answer's LLM reply was reused from an identical earlier call (PROMPT_CACHE_SIZE).
    prompt_cached: bool = False
    # The provider read far less of the prompt than was sent: cut to fit its context
    # window, grounding rules first (raise OLLAMA_NUM_CTX).
    prompt_cut: bool = False
    # What was searched when it differs from the question: a follow-up's rewrite (the
    # stream's `done` frame carries the same).
    retrieval_query: str | None = None
    # Suggested next questions (FOLLOWUPS_ENABLED); empty when off or none were found.
    # Picked passages (chunk_ids) the prompt had no room for: past max_context_chunks,
    # past the reranker's candidates, or cut to fit the context window.
    passages_left_out: int = 0
    followups: list[str] = []
    # None when the provider reported no usage, and on a cache hit.
    usage: UsageResponse | None = None
    # Each sentence against the passages it cites (ANSWER_SELF_CHECK); None when off or
    # the answer cites nothing.
    verification: list[AnswerCheckResponse] | None = None
    # The answer had more sentences than that check looks at (200).
    verification_more: bool = False


class WorkspaceCreateRequest(BaseModel):
    """Create a workspace (POST /workspaces); see api/workspaces.py for the name rule."""

    name: str = Field(min_length=1, max_length=64)


class WorkspaceResponse(BaseModel):
    name: str


class CachedQuestionResponse(BaseModel):
    question: str
    age_seconds: float


class AnswerCacheResponse(BaseModel):
    """GET /answer-cache: this workspace's cached answers (ANSWER_CACHE_SIZE)."""

    enabled: bool
    entries: list[CachedQuestionResponse]
    total_entries: int
    max_entries: int
    ttl_seconds: float
    in_flight: int


class AnswerCacheClearResponse(BaseModel):
    removed: int


class WorkspaceSettingsRequest(BaseModel):
    """A workspace's own relevance and answer settings (PUT /workspaces/{name}/settings).
    Each one unset (null) is the server's; the PUT replaces them all."""

    rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    recency_boost_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    answer_language: str | None = Field(default=None, max_length=40)
    answer_format: AnswerFormat | None = None
    rerank_fallback_count: int | None = Field(default=None, ge=0, le=20)
    rerank_relative_floor: float | None = Field(default=None, ge=0.0, le=1.0)
    max_context_chunks: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    followups_enabled: bool | None = None

    @field_validator("answer_language")
    @classmethod
    def _check_answer_language(cls, value: str | None) -> str | None:
        return None if value is None else normalize_answer_language(value)


class WorkspaceSettingsResponse(BaseModel):
    """A workspace's own settings (``settings``; unset ones null), and what its requests
    run with (``effective``: those, else the server's)."""

    workspace: str
    settings: WorkspaceSettingsRequest
    effective: WorkspaceSettingsRequest


class GlossaryItem(BaseModel):
    """One word-list entry: people ask with ``term``, the documents say ``meaning``."""

    term: str = Field(min_length=1, max_length=GLOSSARY_TERM_MAX_CHARS)
    meaning: str = Field(min_length=1, max_length=GLOSSARY_MEANING_MAX_CHARS)


class GlossaryRequest(BaseModel):
    """A workspace's word list (PUT /workspaces/{name}/glossary), replaced whole."""

    entries: list[GlossaryItem] = Field(max_length=GLOSSARY_MAX_ENTRIES)


class GlossaryResponse(BaseModel):
    workspace: str
    entries: list[GlossaryItem]
    # False: only in the server's memory (no GLOSSARY_PATH), so a restart loses it.
    kept: bool = True


class WorkspaceListResponse(BaseModel):
    """The workspaces besides the default one (which has no name and is always there)."""

    enabled: bool
    workspaces: list[str]


class ContinueRequest(BaseModel):
    """Continue an answer cut off at the token limit (POST /questions/continue)."""

    # The cut-off answer's trace (its `trace_id` from `done`).
    trace_id: str = Field(min_length=1, max_length=REQUEST_TRACE_ID_MAX_CHARS)


class UrlIngestRequest(BaseModel):
    """Index a document fetched from a URL (POST /documents/from-url)."""

    url: str = Field(min_length=1, max_length=2048)
    # The stored name; else the server's Content-Disposition, else the URL's last path
    # segment (with an extension from the content type when it names no supported one).
    filename: RequestFilename | None = None
    # Tags to give the document (replacing any it has).
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    # How often the scheduled refresh checks it (URL_REFRESH_INTERVAL_MINUTES must be on),
    # in minutes: omitted = the server's interval, 0 = never.
    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)
    # A document of that name from another source (an upload, another URL) is
    # replaced only with this set (or with `filename` given); otherwise the request is
    # a 409. The same URL always updates its own document.
    replace: bool = False
    # Kept under this folder ("handbook/2024"): the document is named
    # "<folder>/<its name>", as folder paths are named elsewhere.
    folder: RequestFilename | None = None
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class ArchiveUrlIngestRequest(BaseModel):
    """Index the documents of a zip fetched from a URL, in the background
    (POST /documents/archive-from-url)."""

    url: str = Field(min_length=1, max_length=2048)
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    # Name each document by its path in the zip, not its base name.
    keep_paths: bool = False
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class SitemapIngestRequest(BaseModel):
    """Add a site's pages from its sitemap, sitemap index, RSS or Atom feed
    (POST /documents/from-sitemap)."""

    url: str = Field(min_length=1, max_length=2048)
    # At most this many pages (and never more than SITEMAP_MAX_PAGES).
    max_pages: int | None = Field(default=None, ge=1, le=10_000)
    # Only pages on the sitemap's own host (a feed often links elsewhere).
    same_host: bool = True
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)
    # Every page kept under this folder ("docs-site"): named "<folder>/<page name>".
    folder: RequestFilename | None = None
    # Only read the sitemap and say what each page would be (``pages``): nothing is
    # fetched or indexed, and no import starts.
    dry_run: bool = False
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class SitemapPageResponse(BaseModel):
    url: str
    # "new" (no document from it yet), "unchanged" (indexed, and the sitemap dates it no
    # later than that: skipped), "check" (indexed: fetched again only if it changed).
    # Extensible.
    state: str = Field(json_schema_extra={"x-extensible-enum": ["new", "unchanged", "check"]})


class SitemapIngestResponse(BaseModel):
    """The pages that are being fetched and queued, one after another, in the background
    (each a ``url`` job in GET /documents/jobs?state=active as it goes)."""

    urls: list[str]
    # Listed but not added: another host, a duplicate, no usable address, or past the cap.
    left_out: int
    # Sitemaps of a sitemap index that were read for pages.
    child_sitemaps: int
    # Follow it at GET /documents/sitemap-imports/{import_id}; cancel with DELETE.
    import_id: str | None = None
    # dry_run: what each page would be (no import_id then).
    pages: list[SitemapPageResponse] | None = None
    # What wasn't read ("url: why"): sitemaps of an index that failed, or that a limit
    # left out.
    notes: list[str] = []


class BackgroundImportResponse(BaseModel):
    """A zip or backup being imported in the background (GET /documents/imports/{id})."""

    id: str
    # "archive" (a zip of documents) or "restore" (a backup); extensible.
    kind: str
    name: str
    # waiting (behind another import: one runs at a time) / running / cancelling /
    # done / cancelled / failed (it ended on an error: see problems); extensible.
    state: str
    started_at: float
    finished_at: float | None = None
    # Documents queued for indexing so far, how many of those are indexed (the import ends
    # when all their jobs have), and those skipped or failed (with why, in problems; also
    # what it is waiting for, while Qdrant or the embedding model is away).
    queued: int = 0
    indexed: int = 0
    skipped: int = 0
    failed: int = 0
    problems: list[str] = []
    # Started again at startup after a restart cut it off (IMPORT_SPOOL_DIR).
    resumed: bool = False


class BackgroundImportListResponse(BaseModel):
    imports: list[BackgroundImportResponse]


class SitemapImportResponse(BaseModel):
    """A sitemap import as it goes (GET /documents/sitemap-imports/{id})."""

    id: str
    url: str
    # running, cancelling, done, cancelled
    state: str
    total: int
    done: int
    queued: int
    failed: int
    skipped: int
    # Already indexed and unchanged since (the listing's date, or the server said so).
    unchanged: int
    cancelled_pages: int
    started_at: float
    finished_at: float | None = None
    # The first problems met, each "url: why".
    problems: list[str] = []


class SitemapImportListResponse(BaseModel):
    imports: list[SitemapImportResponse]


class PreviewChunkResponse(BaseModel):
    """One passage a file would be indexed as."""

    ordinal: int
    page: int
    page_end: int | None = None
    section: str
    text: str


class DocumentPreviewResponse(BaseModel):
    """How a file would be indexed (POST /documents/preview), without indexing it."""

    filename: str
    section_count: int
    chunk_count: int
    # The highest page number (1 for formats without pages).
    page_count: int
    # The distinct section labels, in order (at most 100).
    section_labels: list[str]
    # The first passages, in order (at most 20).
    first_chunks: list[PreviewChunkResponse]
    # About how long indexing it would take here, from the embedding speed this server
    # has measured; None before it has indexed anything since it started.
    estimated_seconds: float | None = None
    # More passages than MAX_CHUNKS_PER_DOCUMENT allows: indexing it would fail.
    over_chunk_limit: bool = False


class DocumentRefreshSettingsRequest(BaseModel):
    """A fetched document's own refresh interval (PATCH /documents/{f}/refresh-settings):
    minutes between scheduled checks, 0 = never, null = the server's interval."""

    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)


class DocumentRefreshSettingsResponse(BaseModel):
    filename: str
    refresh_minutes: int | None


class SummaryRequest(BaseModel):
    """Summarize one whole document, compare two, or write one brief across several
    (POST /questions/summary)."""

    mode: Literal["summarize", "compare", "brief"]
    # One document to summarize, two (different ones) to compare, two up to
    # SUMMARY_MAX_DOCUMENTS (different ones) for a brief.
    filenames: list[RequestFilename] = Field(min_length=1, max_length=SUMMARY_DOCUMENTS_LIMIT)
    # What to concentrate on ("deadlines", "risks"); omitted for a general summary.
    instruction: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS)
    llm_provider: RequestProvider | None = None
    llm_temperature: float | None = Field(
        default=None, ge=REQUEST_TEMPERATURE_MIN, le=REQUEST_TEMPERATURE_MAX
    )
    # False skips the answer cache's lookup (Regenerate); the new summary is still cached.
    use_cache: bool = True
    # Only part of the document (a summary of one document): a page range, or one
    # section by its exact label.
    page_min: int | None = Field(default=None, ge=1)
    page_max: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, min_length=1, max_length=SEARCH_SECTION_MAX_CHARS)

    @model_validator(mode="after")
    def _validate_document_count(self) -> SummaryRequest:
        distinct = len(set(self.filenames))
        if distinct != len(self.filenames):
            raise ValueError("each document may be named once")
        if self.mode == "compare" and distinct != 2:
            raise ValueError("compare takes two different documents")
        if self.mode == "summarize" and distinct != 1:
            raise ValueError("summarize takes one document")
        if self.mode == "brief" and distinct < 2:
            raise ValueError("a brief takes two documents or more")
        narrowed = self.page_min is not None or self.page_max is not None or self.section
        if narrowed and self.mode != "summarize":
            raise ValueError("a page range or section narrows a summary of one document")
        return self


class SummaryResponse(QuestionResponse):
    """A summary or comparison: an answer, plus how much of the documents it read."""

    # Passages read, of the passages the documents hold. Fewer when a long document was
    # read at evenly spaced passages (SUMMARY_MAX_BATCHES parts per request).
    chunks_read: int = 0
    chunks_total: int = 0
    # Parts left out after their call failed twice, and parts whose notes stopped at
    # the token limit: the summary may miss what they held.
    parts_skipped: int = 0
    notes_truncated: int = 0


class AccessResponse(BaseModel):
    """What the caller's key unlocks: everything ("full"), reading and asking only
    ("read", API_READ_KEY), or everything because no key is configured ("open")."""

    access: Literal["full", "read", "open"]
    # The key's name: its API_KEYS_FILE name, or "full"/"read" for API_KEY/API_READ_KEY
    # (null on an open server).
    key_name: str | None = None
    # The workspaces the key may use ("default" is the default one); null: every one.
    workspaces: list[str] | None = None


class SearchRequest(PassageNarrowing):
    """Retrieval without an answer: the passages a question would be answered from, or
    (``like_chunk_id``) the passages most like a stored one."""

    query: str = Field(default="", max_length=MAX_QUESTION_CHARS)
    # Each result's rank on the dense and the BM25 search, and with expect_chunk_id or
    # expect_filename, where that passage was lost (`explanation`).
    explain: bool = False
    expect_chunk_id: RequestChunkId | None = None
    expect_filename: RequestFilename | None = None
    # Search from this passage instead of a query: its own stored vectors drive both
    # search legs and the reranker scores against its text; it is left out of the
    # results. 404 when no passage has the id.
    like_chunk_id: RequestChunkId | None = None
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # How many reranked passages to return; capped by the server's fused_top_n (400).
    rerank_top_k: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    workspaces: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=SEARCH_WORKSPACES_MAX,
        description='Search these workspaces together (WORKSPACES_ENABLED; "default" is the '
        "default one) instead of the request's: each is searched with its own settings and "
        "the passages merged by rerank score, each naming its workspace. The key must be "
        "allowed every one. Not with like_chunk_id or explain.",
    )
    order: Literal["relevance", "answer"] = Field(
        default="relevance",
        description='"relevance": the reranker\'s own order. "answer": the order an answer '
        "reads them in — RECENCY_BOOST_WEIGHT and ARCHIVED_DOCUMENT_PENALTY applied (an "
        "archived document by name or tag lower), unless the query asks about the past. "
        "Not with workspaces.",
    )
    history: list[HistoryMessageRequest] | None = Field(
        default=None,
        max_length=REQUEST_HISTORY_MAX_MESSAGES,
        description="The conversation a follow-up belongs to, oldest first: the query is "
        "rewritten into a standalone one first (an LLM call, as /questions makes) and both "
        "are searched. Not with like_chunk_id.",
    )

    @model_validator(mode="after")
    def _query_or_passage(self) -> SearchRequest:
        if not self.query.strip() and self.like_chunk_id is None:
            raise ValueError("Give a query, or like_chunk_id to search from a passage.")
        if self.workspaces and (self.like_chunk_id is not None or self.explain):
            raise ValueError("workspaces can't be combined with like_chunk_id or explain.")
        if self.workspaces and self.order != "relevance":
            raise ValueError('workspaces can\'t be combined with order "answer".')
        return self


# A text sent to POST /questions/verify, at most (a page of an answer or an email).
VERIFY_MAX_CHARS = 8000


class VerifyRequest(BaseModel):
    """A text to check against the documents, sentence by sentence (no LLM call)."""

    text: str = Field(min_length=1, max_length=VERIFY_MAX_CHARS)
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


class VerifySentenceResponse(BaseModel):
    sentence: str
    # "supported" (a passage says it: ``quote``), "numbers_differ" (a passage says
    # it with other numbers: ``missing_numbers`` are the sentence's it lacks),
    # "unsupported" (no passage found says it), "no_claim" (too short to check).
    # A recheck also has "other_language" (see AnswerCheckResponse).
    # Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "supported",
                "numbers_differ",
                "unsupported",
                "no_claim",
                "other_language",
            ]
        }
    )
    filename: str | None = None
    page: int | None = None
    section: str | None = None
    chunk_id: str | None = None
    quote: str | None = None
    rerank_score: float | None = None
    missing_numbers: list[str] = []


class VerifyResponse(BaseModel):
    sentences: list[VerifySentenceResponse]
    # The text had more sentences than are checked at once (the first ones were).
    more: bool = False
    # The scope (filenames, tags) names no indexed document: nothing was searched, and
    # ``sentences`` is empty — a typo'd name, not text the documents don't support.
    empty_scope: bool = False


# Sources a recheck looks at (an answer cites at most max_context_chunks of them).
RECHECK_MAX_SOURCES = 50


class RecheckSource(BaseModel):
    source_number: int = Field(ge=1)
    filename: RequestFilename
    chunk_id: str = Field(min_length=1, max_length=128)
    # The source's calculation (its `query`), done again over the document as it is now.
    calculation: CalculationQuery | None = None


class RecheckRequest(BaseModel):
    """A saved answer and the passages it cited, checked against the documents now."""

    answer: str = Field(min_length=1, max_length=VERIFY_MAX_CHARS)
    sources: list[RecheckSource] = Field(min_length=1, max_length=RECHECK_MAX_SOURCES)


class RecheckSourceResponse(BaseModel):
    source_number: int
    filename: str
    chunk_id: str
    # "unchanged" (the passage is still indexed as it was), "changed" (its document
    # was re-indexed or uploaded again: the passage reads differently now), "deleted"
    # (the document is gone). Extensible.
    state: str = Field(json_schema_extra={"x-extensible-enum": ["unchanged", "changed", "deleted"]})


class RecheckResponse(BaseModel):
    sources: list[RecheckSourceResponse]
    # Each sentence against the cited passages as they are now (a changed document's
    # closest passages, searched within it).
    sentences: list[VerifySentenceResponse]
    # No cited document is gone and no sentence is unsupported or states other numbers
    # (false when the answer had more sentences than were checked, or a cited passage
    # changed and the answer is in another language than it).
    still_holds: bool
    # The answer had more sentences than one recheck looks at (MAX_VERIFY_SENTENCES).
    more: bool = False


class SearchResultResponse(BaseModel):
    """One passage, best first, with the scores that ranked it."""

    rank: int
    filename: str
    page: int
    section: str
    chunk_id: str
    chunk_ordinal: int | None
    text: str
    # RRF-fused hybrid score, then the cross-encoder's score normalized to [0, 1].
    retrieval_score: float
    rerank_score: float
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None
    # The sentences that share the most words with the query (offsets into `text`),
    # for highlighting; empty when none shares enough.
    spans: list[CitationSpanResponse] = []
    # With `explain`: its 1-based rank on the dense and the BM25 search (null: that
    # search didn't return it).
    dense_rank: int | None = None
    sparse_rank: int | None = None
    # With `workspaces`: the workspace the passage is in ("" is the default one).
    workspace: str | None = None


class SearchExplanationResponse(BaseModel):
    """What became of the expected passage (`expect_chunk_id`, or the best passage of
    `expect_filename`): the first search stage that left it out."""

    target: str
    # returned / not_retrieved / not_scored / below_min_score / near_duplicate /
    # past_top_k (extensible).
    outcome: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "returned",
                "not_retrieved",
                "not_scored",
                "below_min_score",
                "near_duplicate",
                "past_top_k",
            ]
        }
    )
    detail: str
    chunk_id: str | None = None
    dense_rank: int | None = None
    sparse_rank: int | None = None
    fused_rank: int | None = None
    rerank_rank: int | None = None
    rerank_score: float | None = None
    returned_rank: int | None = None


class SearchTimingsResponse(BaseModel):
    embed_ms: float
    search_ms: float
    rerank_ms: float


class SearchResponse(BaseModel):
    results: list[SearchResultResponse]
    timings: SearchTimingsResponse
    # No passage cleared RERANK_MIN_SCORE (the bar an answer's sources must clear); the
    # results are the closest ones, best first. Typical of a one- or two-word search,
    # which the cross-encoder scores low even against a passage containing the words.
    weak_matches: bool = False
    # With `explain` and an expected passage: where it was lost.
    explanation: SearchExplanationResponse | None = None
    # With `history`: the standalone query the follow-up was rewritten into.
    searched_as: str | None = None


class ArchiveSkipResponse(BaseModel):
    name: str
    reason: str


class ArchiveUploadResponse(BaseModel):
    """POST /documents/archive: a zip's documents, each queued as its own upload."""

    jobs: list[DocumentJobAcceptedResponse]
    # Members not indexed, and why (an unsupported type, a duplicate name, too large).
    skipped: list[ArchiveSkipResponse]
    # Not queued: the indexing queue was full. Upload the zip again later; the ones
    # already indexed are left as they are.
    deferred: list[str]
    # background=true: the import's id (GET /documents/imports/{id}); the lists above
    # are empty, and the documents are queued as room frees.
    import_id: str | None = None


class BackupFileResponse(BaseModel):
    """One backup in BACKUP_DIR (GET /backups)."""

    name: str
    size: int
    created_at: float
    # Checked when it was written: true, false (``problems`` says why), or null when
    # it wasn't checked in this process (written before a restart, or by hand).
    verified: bool | None = None
    problems: list[str] = Field(default_factory=list)


class BackupListResponse(BaseModel):
    """GET /backups: this workspace's scheduled backups, newest first."""

    backups: list[BackupFileResponse]
    interval_hours: float
    keep: int


class BackupRunResponse(BaseModel):
    """POST /backups/run: a backup of this workspace was asked for; it is written on a
    pass that starts now (GET /backups lists it once written)."""

    workspace: str


class BackupDeleteResponse(BaseModel):
    """DELETE /backups/{name}: the stored backup that was deleted."""

    name: str


class DrillDocumentResponse(BaseModel):
    filename: str
    ok: bool
    # Passages its original makes now; as many as the backup says it had (null if not).
    chunks: int = 0
    chunks_then: int | None = None
    error: str | None = None


class BackupDrillResponse(BaseModel):
    """POST /backups/{name}/drill: a restore rehearsed — originals read, parsed and
    chunked, nothing indexed."""

    name: str
    # Documents the backup lists, and those the drill read (a sample, or all).
    listed: int
    checked: int
    failed: int
    documents: list[DrillDocumentResponse]
    problems: list[str] = []
    ok: bool


class BackupCheckResponse(BaseModel):
    """POST /backups/verify, /backups/{name}/verify: a backup read through without
    restoring anything."""

    ok: bool
    documents: int
    originals: int
    originals_missing: int
    versions: int
    feedback: bool
    problems: list[str]
    # By restore's own rules: documents it would queue, and those it would refuse
    # ("name: why"). Reported only: ok is about damage.
    would_restore: int = 0
    rejected: list[str] = []


class ConsistencyRepairRequest(BaseModel):
    """POST /admin/consistency/repair: which of the report's findings to put right
    (each off unless asked for)."""

    delete_orphan_originals: bool = False
    delete_orphan_versions: bool = False
    reindex_incomplete: bool = False
    # Delete orphan originals even when most originals are orphans (which is what a
    # lost index looks like, and then they are the only copies): 409 without it.
    delete_despite_lost_index: bool = False


class ConsistencyRepairResponse(BaseModel):
    originals_deleted: list[str]
    versions_deleted: list[str]
    reindex_jobs: list[DocumentJobAcceptedResponse]
    # Not touched: indexed again meanwhile, in flight, couldn't be removed, or couldn't
    # be queued for a re-index now (a full queue: try again).
    left: list[str]


class MigrateExportStartedResponse(BaseModel):
    """A migration bundle being written in the background: follow it with GET
    /documents/imports/{import_id}, then download it from GET
    /admin/migrate/export/{import_id}."""

    import_id: str


class MigrateImportResponse(BaseModel):
    """POST /admin/migrate/import: the bundle is being unpacked in the background."""

    # Follow it with GET /documents/imports/{import_id} (in the default workspace).
    import_id: str
    # The workspaces the bundle holds, in the order they are unpacked.
    workspaces: list[str]


class NotifyTestResponse(BaseModel):
    """POST /admin/notify-test: whether the test notification was delivered."""

    sent: bool
    # Why not, when it wasn't (never the webhook's path, which is its secret).
    error: str | None = None


class RebuildRequest(BaseModel):
    """POST /admin/rebuild's optional body."""

    # The workspace to rebuild, in place of X-Workspace's ("default" for the default
    # one). The way back for one whose collection is gone: the header can't name it.
    workspace: str | None = Field(default=None, max_length=64)


class RebuildResponse(BaseModel):
    """POST /admin/rebuild: stored originals with no document, being indexed again."""

    # Follow it with GET /documents/imports/{import_id}; None when there was nothing
    # to rebuild.
    import_id: str | None = None
    originals: int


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


class ConsistencyResponse(BaseModel):
    """GET /admin/consistency: how the index and the stored originals agree. A report
    only: nothing is changed."""

    documents: int
    originals_kept: bool
    problems: int
    originals_without_document: list[str]
    documents_without_original: list[str]
    versions_without_document: list[str]
    incomplete: list[str]
    stale: list[str]
    duplicate_groups: list[list[str]]
    in_flight: list[str]
    # The stored original isn't the version that is indexed (an older one): upload the
    # current file again before re-indexing.
    originals_outdated: list[str] = []


class ImportResponse(BaseModel):
    """What POST /import did with each document in the backup."""

    # Indexing jobs started, one per restored document (poll like an upload's).
    jobs: list[DocumentJobAcceptedResponse]
    # Not started because the indexing queue was full; import the same file again later.
    deferred: list[str]
    # Already indexed here, so left as they are.
    skipped: list[str]
    # Listed in the manifest without a stored original (RAW_DOCUMENT_DIR was off).
    missing_originals: list[str]
    # Unusable entries: an invalid name, or an original over MAX_UPLOAD_BYTES.
    rejected: list[str]
    feedback_imported: int
    feedback_skipped: int
    # Earlier versions of the restored documents put back (a backup exported with
    # include_versions, restored where RAW_DOCUMENT_VERSIONS keeps versions).
    versions_restored: int = 0
    # Of `skipped`: how many had no original kept here and got the backup's (the same file
    # as the one indexed).
    originals_added: int = 0
    # The workspace's own settings and the terms of its word list put back, where it had
    # none here.
    settings_restored: bool = False
    glossary_restored: int = 0
    # background=true: the restore's id (GET /documents/imports/{id}); the lists above
    # are empty, and the documents are queued as room frees.
    import_id: str | None = None
    # dry_run=true: the documents it would restore (nothing was queued or changed).
    would_restore: list[str] = []
    dry_run: bool = False


class WatchRetry(BaseModel):
    """A watched file waiting to be tried again after a failure."""

    filename: str
    attempts: int
    next_attempt_at: float
    error: str


class WatchScanRequest(BaseModel):
    """POST /watch/scan: what the pass it starts may do."""

    # Let that one pass delete the documents in ``held_deletions`` now.
    allow_deletions: bool = False
    # Only the folder that indexes into this workspace ("default" for the default one);
    # needed with ``allow_deletions`` when several folders hold deletions.
    workspace: str | None = None


class WatchFolderStatusResponse(BaseModel):
    """One watched folder as of its last pass."""

    folder: str
    workspace: str
    last_scan_at: float | None = None
    files: int = 0
    problems: list[str] = []
    deferred: list[str] = []
    retrying: list[WatchRetry] = []
    gave_up: list[str] = []
    held_deletions: list[str] = []
    held_reason: str | None = None


class WatchStatusResponse(BaseModel):
    """The watched folder (WATCH_DIR) as of the watcher's last pass."""

    folder: str
    # Unix time of the last pass; None before the first.
    last_scan_at: float | None = None
    files: int = 0
    problems: list[str] = []
    deferred: list[str] = []
    retrying: list[WatchRetry] = []
    # Refused for good, or out of retries: tried again when the file changes.
    gave_up: list[str] = []
    # Documents whose files are gone but which are kept, since the files may not have been
    # deleted (``held_reason``): POST /watch/scan with ``allow_deletions`` deletes them.
    held_deletions: list[str] = []
    held_reason: str | None = None
    # Every watched folder (WATCH_DIR, then WATCH_DIRS), each as above, with the
    # workspace it indexes into; the fields above are the first one's.
    folders: list[WatchFolderStatusResponse] = []


SHARE_MAX_TURNS = 100
SHARE_TITLE_MAX_CHARS = 200


class SharedTurn(BaseModel):
    """One question and its answer as it was shown: the answer text, its sources with
    the passages' text, and how it was answered."""

    question: str = Field(max_length=20_000)
    answer: str = Field(max_length=200_000)
    sources: list[CitationResponse] = Field(default=[], max_length=100)
    # The answer's answer_status (extensible), the model that wrote it, when it was asked.
    answer_status: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=200)
    asked_at: float | None = None
    truncated: bool = False
    # Set by the server, whatever the request says: each source's page, section and
    # text were read from the index when it was shared, and how many it didn't hold
    # (re-indexed or deleted since the answer) were left out. False on older shares.
    sources_checked: bool = False
    sources_dropped: int = 0


class ShareCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=SHARE_TITLE_MAX_CHARS)
    turns: list[SharedTurn] = Field(min_length=1, max_length=SHARE_MAX_TURNS)


class ShareSummaryResponse(BaseModel):
    id: str
    title: str
    workspace: str
    created_at: float
    # Null: kept until deleted (SHARE_TTL_DAYS=0).
    expires_at: float | None = None
    # The name of the key that shared it (API_KEYS_FILE), "full"/"read", or "open".
    created_by: str
    turns: int


# A scheduled question is asked at least this often: every 90 days.
SCHEDULE_MAX_HOURS = 24 * 90


class ScheduleCreateRequest(BaseModel):
    """POST /schedules: a question to ask again every so often."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    every_hours: int = Field(default=24, ge=1, le=SCHEDULE_MAX_HOURS)
    # As a question's own: only these documents, or documents with any of these tags.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


class ScheduledAnswerResponse(BaseModel):
    answer: str
    answer_status: str
    sources: list[CitationResponse]


class ScheduledChangeResponse(BaseModel):
    """One time the answer changed."""

    at: float
    # answered_now, no_longer_answered, other_figures or other_facts; others may come.
    why: str
    before: str
    after: str


class ScheduleResponse(BaseModel):
    id: str
    question: str
    every_hours: int
    filenames: list[str] = []
    tags: list[str] = []
    created_at: float
    # The name of the key that made it.
    created_by: str
    next_run_at: float
    # It is that time already: being asked, or within a minute. By the server's clock, for
    # clients whose own is off.
    due: bool = False
    # Last looked at; last put to the model (not again while nothing it could be
    # answered from changed).
    checked_at: float | None = None
    asked_at: float | None = None
    # The answer later ones are compared with; null before the first run.
    answer: ScheduledAnswerResponse | None = None
    # Newest first, the last few.
    changes: list[ScheduledChangeResponse] = []
    # Why the last run gave no answer; it is tried again at ``next_run_at``.
    error: str | None = None


class ScheduleListResponse(BaseModel):
    schedules: list[ScheduleResponse]


class ChatSaveRequest(BaseModel):
    """PUT /chats/{id}: a whole conversation, as the UI keeps it."""

    # The revision this copy was made from; 0 when the server had none.
    base_revision: int = Field(default=0, ge=0)
    conversation: dict[str, Any]


class ChatRevisionResponse(BaseModel):
    revision: int


class ChatRecordResponse(BaseModel):
    """One conversation as the server has it; ``conversation`` is null once deleted."""

    id: str
    revision: int
    # When it was deleted, in the client's milliseconds.
    deleted_at: float | None = None
    conversation: dict[str, Any] | None = None


class ChatChangesResponse(BaseModel):
    """GET /chats: what changed since a revision, oldest change first."""

    # Whose history this is (the key's name), and whether everyone who uses this server
    # shares it (one key for all, or none).
    owner: str
    shared: bool
    # Names this history. Another one than last time (another key, or the server's file
    # was lost), or a ``revision`` below the one asked from: start over from 0.
    history: str
    # Ask again from here; ``more``: at once, this was one page of it.
    revision: int
    more: bool = False
    # How long a delete is remembered. A client away for longer can't tell a deleted
    # conversation from one the server never had.
    tombstone_days: int
    chats: list[ChatRecordResponse]


class ShareListResponse(BaseModel):
    shares: list[ShareSummaryResponse]


class SharedConversationResponse(ShareSummaryResponse):
    """GET /shares/{id}: the frozen conversation."""

    conversation: list[SharedTurn]

"""Traces, the score report, the question log and usage."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from api.schemas.answers import CitedCalculation, RegisterUseResponse
from api.schemas.limits import REQUEST_RERANK_TOP_K_MAX
from api.tracing import TRACE_DROP_REASONS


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
    register_answers: bool | None = None
    rerank_max_passage_chars: int | None = None
    rerank_passage_window: str | None = None


class TraceRegisterRow(BaseModel):
    """A register's row that fit the question, as the prompt said it."""

    values: str
    fits: str
    excerpt: str | None = None
    name: str = ""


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
    # Its row of a register; with an excerpt, the register alone brought it.
    register_row: TraceRegisterRow | None = None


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
    # What a register said on the question (REGISTER_ANSWERS).
    register_use: RegisterUseResponse | None = None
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

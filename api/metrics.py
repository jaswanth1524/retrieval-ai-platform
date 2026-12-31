"""Prometheus metrics for latency and error observability."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable, Sequence

from prometheus_client import Counter, Gauge, Histogram, Info

# Buckets tuned for a local-Ollama RAG pipeline: sub-second retrieval/rerank stages,
# multi-second-to-70s+ generation, and a total that can span both regimes.
STAGE_LATENCY_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 120)

question_stage_seconds = Histogram(
    "docrag_question_stage_seconds",
    "Wall-clock time spent in each question-answering stage.",
    labelnames=("stage",),
    buckets=STAGE_LATENCY_BUCKETS,
)

questions_total = Counter(
    "docrag_questions_total",
    "Total questions answered, labeled by outcome and (for outcome=error) error_type.",
    labelnames=("outcome", "error_type"),
)

http_request_seconds = Histogram(
    "docrag_http_request_seconds",
    "Time to the start of each HTTP response, by method, route template and status class.",
    labelnames=("method", "route", "status"),
    buckets=STAGE_LATENCY_BUCKETS,
)

auth_failures_total = Counter(
    "docrag_auth_failures_total",
    "Requests refused for their key: reason=missing, invalid (wrong, expired or "
    "disabled), read_only (a read key on a route that changes things), workspace "
    "(a key not allowed there) or unlisted (signed in, but not a [[user]] of API_KEYS_FILE).",
    labelnames=("reason",),
)

rate_limited_total = Counter(
    "docrag_rate_limited_total",
    "Requests refused with 429 by RATE_LIMIT_PER_MINUTE.",
)

answer_cache_hits_total = Counter(
    "docrag_answer_cache_hits_total",
    "Questions answered from the answer cache (not counted in the stage histograms).",
)

answer_inflight_joins_total = Counter(
    "docrag_answer_inflight_joins_total",
    "Questions and summaries that waited for an identical one already running: "
    "outcome=replayed (its answer was reused), ran (it left none; asked again) or failed "
    "(it failed in a way asking again would repeat: the same error).",
    ["outcome"],
)

ingest_jobs_total = Counter(
    "docrag_ingest_jobs_total",
    "Total background ingestion jobs, labeled by outcome and (for outcome=failed) error_type.",
    labelnames=("outcome", "error_type"),
)

ingest_job_failures_total = Counter(
    "docrag_ingest_job_failures_total",
    "Failed ingestion jobs (cancelled ones left out), by what started them: upload, "
    "url, reindex, restore, import, watch.",
    ["kind"],
)

# Whole-job wall clock (parse through the last upsert), successful or not. Ingest of a
# large PDF on CPU runs minutes, so the buckets reach well past the question ones.
INGEST_LATENCY_BUCKETS = (0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1200)

ingest_job_seconds = Histogram(
    "docrag_ingest_job_seconds",
    "Wall-clock time of each background ingestion job, labeled by outcome.",
    labelnames=("outcome",),
    buckets=INGEST_LATENCY_BUCKETS,
)

# Where an ingest's time goes. "write" is everything under the filename lock:
# snapshot, upserts, storing the original and stale cleanup.
ingest_vectors_reused_total = Counter(
    "docrag_ingest_vectors_reused_total",
    "Chunks indexed with their stored vectors instead of being embedded again "
    "(INGEST_REUSE_VECTORS): unchanged chunks of a re-indexed document.",
)

stale_documents = Gauge(
    "docrag_stale_documents",
    "Documents with a stored original that are indexed with older chunking, as of the "
    "last AUTO_REINDEX_STALE pass (all workspaces).",
)

ingest_stage_seconds = Histogram(
    "docrag_ingest_stage_seconds",
    "Wall-clock time of each ingestion stage (parse, chunk, reuse, embed, write).",
    labelnames=("stage",),
    buckets=INGEST_LATENCY_BUCKETS,
)

ingest_chunks_total = Counter(
    "docrag_ingest_chunks_total",
    "Total document chunks successfully indexed.",
)

# error_type is "" for non-error outcomes — sum(...) by (outcome) still aggregates
# cleanly across it, and a scraper only cares about the breakdown on the error path.
NO_ERROR_TYPE = ""

ingest_jobs_evicted_total = Counter(
    "docrag_ingest_jobs_evicted_total",
    "Ingest jobs silently dropped from the in-memory store past its retention cap.",
)

traces_evicted_total = Counter(
    "docrag_traces_evicted_total",
    "Query traces silently dropped from the in-memory ring buffer past its retention cap.",
)


build_info = Info("docrag_build", "The running DocRAG version.")

# How answers were grounded (citations.answer_status), cache hits included: the share of
# "uncited" and "insufficient_context" is the quality signal to watch.
answers_total = Counter(
    "docrag_answers_total",
    "Answers returned, labeled by grounding status (answered, uncited, ...).",
    labelnames=("status",),
)

answers_truncated_total = Counter(
    "docrag_answers_truncated_total",
    "Answers the provider cut off at the token limit (LLM_MAX_TOKENS).",
)

summaries_total = Counter(
    "docrag_summaries_total",
    "Document summaries and comparisons, labeled by mode and outcome (ok, error).",
    labelnames=("mode", "outcome"),
)

citation_retries_total = Counter(
    "docrag_citation_retries_total",
    "Answers that cited nothing and were regenerated once to add citations.",
)

prompt_cuts_total = Counter(
    "docrag_prompt_cuts_total",
    "LLM calls whose prompt the provider read far less of than was sent: cut to fit "
    "its context window (OLLAMA_NUM_CTX too small).",
)
prompt_cache_hits_total = Counter(
    "docrag_prompt_cache_hits_total",
    "Answers whose LLM reply came from the prompt cache (PROMPT_CACHE_SIZE).",
)
unsupported_claims_total = Counter(
    "docrag_unsupported_claims_total",
    "Citing sentences of generated answers that no passage of their cited sources "
    "supports (no span matched).",
)

unsupported_numbers_total = Counter(
    "docrag_unsupported_numbers_total",
    "Citing sentences of generated answers stating a number none of their cited passages contains.",
)
citation_backfills_total = Counter(
    "docrag_citation_backfills_total",
    "Answers that cited nothing and had citations added by matching their sentences "
    "to the sources (CITATION_RETRY_MODE backfill/auto), without an LLM call.",
)

feedback_total = Counter(
    "docrag_feedback_total",
    "Answer ratings recorded through POST /feedback, labeled by rating.",
    labelnames=("rating",),
)

llm_tokens_total = Counter(
    "docrag_llm_tokens_total",
    "Tokens the LLM provider reported using, labeled by provider and kind.",
    labelnames=("provider", "kind"),
)

llm_cost_usd_total = Counter(
    "docrag_llm_cost_usd_total",
    "Estimated cost in US dollars of the tokens hosted LLM providers reported, from "
    "LiteLLM's bundled price table (local providers and unlisted models count nothing).",
    labelnames=("provider", "model"),
)

question_slots_in_use = Gauge(
    "docrag_question_slots_in_use",
    "Questions and searches running now (bounded by MAX_CONCURRENT_QUESTIONS).",
)

ingest_backlog_bytes = Gauge(
    "docrag_ingest_backlog_bytes",
    "Bytes of uploads admitted and not yet indexed (bounded by INGEST_MAX_PENDING_BYTES).",
)

ingest_backlog_jobs = Gauge(
    "docrag_ingest_backlog_jobs",
    "Ingest jobs admitted and not yet finished.",
)

url_refresh_total = Counter(
    "docrag_url_refresh_total",
    "Scheduled refreshes of URL-fetched documents (URL_REFRESH_INTERVAL_MINUTES), by "
    "outcome: unchanged (the server said 304), queued (a job; the same bytes are left "
    "as indexed), failed, deferred (no fetch slot or backlog room this pass).",
    ["outcome"],
)

url_refresh_overdue = Gauge(
    "docrag_url_refresh_overdue",
    "URL-fetched documents due a refresh that the last pass left unchecked (its batch "
    "was spent, a fetch was deferred, or its own jobs were still indexing).",
)

corpus_documents = Gauge(
    "docrag_corpus_documents",
    "Indexed documents per workspace, as of that workspace's last document listing.",
    ["workspace"],
)


# Ops gauges: what the shipped alert rules (docs/observability/) watch.
backup_last_success_timestamp = Gauge(
    "docrag_backup_last_success_timestamp_seconds",
    "When the workspace's last scheduled backup was written and verified (Unix seconds).",
    ["workspace"],
)
backup_enabled = Gauge(
    "docrag_backup_enabled",
    "1 while scheduled backups (BACKUP_DIR) run in this process: lets an alert tell "
    "'no backup ever recorded' from 'backups are off'.",
)
backup_last_ok = Gauge(
    "docrag_backup_last_ok",
    "1 when the workspace's last scheduled backup attempt succeeded, 0 when it failed.",
    ["workspace"],
)
storage_free_bytes = Gauge(
    "docrag_storage_free_bytes",
    "Free bytes on the disk each enabled store writes to (read at scrape time).",
    ["setting"],
)
watch_files = Gauge(
    "docrag_watch_files",
    "Files in a watched folder as of its last pass, by state.",
    ["folder", "state"],
)


index_points = Gauge(
    "docrag_index_points",
    "Passages in the default workspace's collection (read at scrape time).",
)
index_vector_bytes = Gauge(
    "docrag_index_vector_bytes",
    "Estimated bytes of the default collection's dense vectors (points x vector size).",
)


def watch_index(read: Callable[[], tuple[int, int] | None]) -> None:
    """Report the index's size — ``read()`` gives (points, vector bytes), or None when
    it can't be read — whenever /metrics is scraped, read at most every 30 seconds."""

    read_at = 0.0
    found: tuple[int, int] | None = None

    def value(position: int) -> float:
        nonlocal read_at, found
        now = time.monotonic()
        if not read_at or now - read_at > 30.0:
            read_at = now
            try:
                found = read()
            except Exception:  # noqa: BLE001 - a gauge must not fail the scrape
                found = None
        return float(found[position]) if found is not None else float("nan")

    index_points.set_function(lambda: value(0))
    index_vector_bytes.set_function(lambda: value(1))


def watch_storage(directories: Sequence[tuple[str, str]]) -> None:
    """Report free disk for each (setting, directory) whenever /metrics is scraped."""

    for setting, directory in directories:

        def free(path: str = directory) -> float:
            try:
                return float(shutil.disk_usage(path).free)
            except OSError:
                return float("nan")

        storage_free_bytes.labels(setting=setting).set_function(free)


def forget_workspace_metrics(workspace: str) -> None:
    """Drop a deleted workspace's per-workspace series, or its last value stays exported."""

    for gauge in (corpus_documents, backup_last_success_timestamp, backup_last_ok):
        try:
            gauge.remove(workspace)
        except KeyError:
            pass  # never set since the process started


def observe_question_timings(timings: dict[str, float], *, prompt_cached: bool = False) -> None:
    """Record one question's per-stage timings (input in milliseconds) as seconds.

    ``prompt_cached``: the reply came from the prompt cache, so no model ran — its
    near-zero generate, first-token and total times would read as a fast model."""

    question_stage_seconds.labels(stage="condense").observe(timings.get("condense_ms", 0.0) / 1000)
    # Two distinct stages at opposite ends of retrieval — query-variant generation runs
    # before embedding, neighbour expansion after rerank. They used to share one
    # "expand" label, which made the series unreadable.
    question_stage_seconds.labels(stage="query_expansion").observe(
        timings.get("query_expansion_ms", 0.0) / 1000
    )
    question_stage_seconds.labels(stage="context_expansion").observe(
        timings.get("context_expansion_ms", 0.0) / 1000
    )
    question_stage_seconds.labels(stage="embed").observe(timings["embed_ms"] / 1000)
    question_stage_seconds.labels(stage="search").observe(timings["search_ms"] / 1000)
    question_stage_seconds.labels(stage="rerank").observe(timings["rerank_ms"] / 1000)
    if not prompt_cached:
        question_stage_seconds.labels(stage="generate").observe(timings["generate_ms"] / 1000)
    # Its own series, not folded into "generate": it is a second LLM round trip that
    # fires on a minority of questions, so averaging it into generate would smear a
    # bimodal distribution into one meaningless number.
    question_stage_seconds.labels(stage="citation_retry").observe(
        timings.get("citation_retry_ms", 0.0) / 1000
    )
    # Queueing behind another question's rerank, a slice of "rerank" above.
    question_stage_seconds.labels(stage="rerank_wait").observe(
        timings.get("rerank_wait_ms", 0.0) / 1000
    )
    # Streamed questions only: /questions has no first token, and a 0 there would
    # drag the series toward an instant answer nobody saw.
    if prompt_cached:
        prompt_cache_hits_total.inc()
        return
    if timings.get("first_token_ms", 0.0) > 0:
        question_stage_seconds.labels(stage="first_token").observe(timings["first_token_ms"] / 1000)
    question_stage_seconds.labels(stage="total").observe(timings["total_ms"] / 1000)

"""Per-query debug traces: retrieval candidates, rerank decisions, the full generation
prompt, and stage timings for one answered question.

Traces are process-local and lost on restart — the same tradeoff as ``api.jobs``'
``IngestJobStore`` — unless TRACE_STORE_PATH also keeps them on disk
(``api.trace_archive``).
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Any, Literal, Protocol, get_args

from api.generation import ChatMessage
from api.metrics import traces_evicted_total
from api.reranking import RerankedChunk
from api.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)

TraceStatus = Literal["ok", "insufficient_context", "error"]
TraceMode = Literal["sync", "stream"]
# context_budget: kept by the reranker but left out of the prompt so it would fit the
# model's context window (api.generation.fit_prompt_to_context_window).
DropReason = Literal[
    "below_min_score",
    "near_duplicate",
    "top_k_cut",
    "not_scored",
    "context_budget",
    "context_limit",
    # Over the floor, but far below the best passage (RERANK_RELATIVE_FLOOR).
    "relative_cut",
]
TRACE_DROP_REASONS: tuple[str, ...] = get_args(DropReason)


class TraceNotFoundError(RuntimeError):
    """Raised when a trace id has no known trace (never existed, evicted, or restart)."""


@dataclass(frozen=True)
class TraceCandidate:
    """One fused retrieval candidate's journey through rerank and context selection."""

    point_id: str
    filename: str
    page: int
    section: str
    chunk_id: str
    retrieval_score: float
    # None means the candidate was never sent to the cross-encoder (beyond
    # rerank_candidates' cutoff of the fused list).
    rerank_score: float | None
    kept: bool
    drop_reason: DropReason | None
    selected_for_context: bool
    neighbor_expanded: bool
    # Its [n] in the prompt (None: not in the prompt), and whether the answer cited it.
    source_number: int | None = None
    cited: bool = False
    # Its rank on the dense and the BM25 leg before fusion (None: that leg didn't return
    # it, or ranks weren't recorded — TRACE_LEG_RANKS with Qdrant's own fusion).
    dense_rank: int | None = None
    sparse_rank: int | None = None
    # An answer across workspaces: the workspace it was found in ("" the default).
    workspace: str | None = None
    # What was worked out over its whole sheet for the prompt, as ``Calculation``'s dict.
    calculation: dict[str, Any] | None = None
    # Its row of a register (REGISTER_ANSWERS): values, fits, excerpt. With an excerpt, the
    # register alone brought it: no search found it.
    register_row: dict[str, Any] | None = None


@dataclass(frozen=True)
class TraceConfig:
    """Effective per-request settings a trace was generated under, after override folding."""

    llm_provider: str
    rerank_top_k: int
    max_context_chunks: int
    llm_temperature: float
    rerank_min_score: float
    fused_top_n: int
    filenames: list[str] | None
    tags: list[str] | None = None
    # The cross-encoder that scored the candidates: rerank_min_score was tuned for one.
    reranker_model: str | None = None
    answer_format: str = "default"
    answer_language: str = ""
    # The model the provider was asked for (LiteLLM's name, e.g. "ollama_chat/qwen2.5").
    llm_model: str | None = None
    # The question's passage narrowing (page range, section, picked passages,
    # documents left out), only the parts given; None when it had none.
    narrowing: dict[str, Any] | None = None
    # PASSAGES_ONLY sets the radius to 0, STRONG_MATCHES_ONLY the fallback count.
    context_neighbor_radius: int | None = None
    rerank_fallback_count: int | None = None
    # Ranking settings that move scores or order (None on older traces).
    rerank_candidates: int | None = None
    rerank_relative_floor: float | None = None
    recency_boost_weight: float | None = None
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


@dataclass
class QueryTrace:
    """A single answered (or failed) question, captured end to end."""

    trace_id: str
    created_at: float
    question: str
    mode: TraceMode
    status: TraceStatus
    config: TraceConfig | None
    candidates: list[TraceCandidate]
    prompt_messages: list[ChatMessage] | None
    answer: str | None
    cited_source_numbers: list[int]
    timings: dict[str, float] | None
    error: str | None
    # None when no history was sent, condense was disabled, or the condense call
    # failed/returned empty and the pipeline fell back to the raw question — in the
    # error path specifically, None also covers "the failure preceded condense."
    condensed_question: str | None = None
    # Why the condense step did not produce condensed_question as the model returned it:
    # skipped ("standalone", "disabled"), failed, or the output was cleaned or rejected.
    condense_note: str | None = None
    # Nothing cleared rerank_min_score: the kept candidates are the closest ones
    # (RERANK_FALLBACK_COUNT), sent to the model as weak matches.
    weak_matches: bool = False
    history_message_count: int = 0
    # Alternative query phrasings used for multi-query retrieval (empty when expansion
    # is disabled — the default).
    query_variants: list[str] = field(default_factory=list)
    # The workspace's word-list entries the question used ("PTO: annual leave").
    glossary_terms: list[str] = field(default_factory=list)
    # True when the answer initially lacked citations and a stricter retry supplied them.
    citation_retry_used: bool = False
    # The answer's citations were added by matching it to the sources, not by the model.
    citation_backfilled: bool = False
    unsupported_claims: int = 0
    unsupported_numbers: int = 0
    prompt_cached: bool = False
    # The provider read far less of the prompt than was sent: cut to fit its context
    # window, grounding rules first (raise OLLAMA_NUM_CTX).
    prompt_cut: bool = False
    # The trace whose cut-off answer this one continues (POST /questions/continue):
    # the same question, so it isn't logged as asked again.
    continues: str | None = None
    # (prompt, completion) tokens reported for the answer's LLM calls, when reported.
    usage: tuple[int, int] | None = None
    cost_usd: float | None = None
    # The HTTP request it came from (X-Request-ID), to find its log lines.
    request_id: str | None = None
    # The workspace it was asked in ("" = the default): GET /traces shows a workspace
    # only its own, as the prompt and candidates quote its documents.
    workspace: str = ""
    # The finished answer's ``citations.answer_status`` ("answered", "uncited",
    # "insufficient_context", "no_context", ...): finer than ``status``, which only
    # separates answered from not. None on errors and on traces from before it existed.
    answer_status: str | None = None
    # The answer stopped at the token limit (finish_reason "length").
    truncated: bool = False
    # History messages the prompt fitter left out to fit the context window.
    dropped_history_messages: int = 0
    # "question" or "summary" (a summary's ``question`` is its task line).
    kind: str = "question"
    # The name of the key that asked (api/audit.actor_name): a key without full access
    # is shown only its own traces. "" on traces from before it was kept, which only a
    # full key sees.
    key_name: str = ""
    # An answer across workspaces: every one it searched ("" the default). Its passages
    # quote them all, so only a key allowed each one sees it; it can't be rerun.
    spans: list[str] = field(default_factory=list)
    # What a register said on the question (``RegisterUse.as_dict``): Continue says it too.
    register_use: dict[str, Any] | None = None
    # LLM_FALLBACK_PROVIDER's model, when it answered one of the trace's LLM calls
    # (``config.llm_model`` is the configured one).
    fallback_model: str | None = None


@dataclass(frozen=True)
class TraceSummary:
    """One trace as the list shows it: enough to pick and filter traces without
    reading their prompts and candidates."""

    trace_id: str
    created_at: float
    question: str
    mode: str
    status: str
    llm_provider: str | None
    total_ms: float | None
    candidate_count: int
    kept_count: int
    answer_status: str | None
    top_rerank_score: float | None
    # The cross-encoder that scored it: scores from different ones don't compare.
    reranker_model: str | None = None
    # Whether RERANK_MIN_SCORE decided what reached the prompt (picked passages skip
    # the bar: their scores say nothing about where it should be).
    gated: bool = True
    kind: str = "question"
    # The relevance bar it was answered under (None on traces from before it was kept).
    rerank_min_score: float | None = None
    key_name: str = ""
    # QueryTrace.spans, comma-separated ("" for an answer from one workspace).
    spans: str = ""


def _picked_passages(trace: QueryTrace) -> bool:
    narrowing = trace.config.narrowing if trace.config is not None else None
    return bool(narrowing and narrowing.get("chunk_ids"))


def summarize_trace(trace: QueryTrace) -> TraceSummary:
    scores = [c.rerank_score for c in trace.candidates if c.rerank_score is not None]
    return TraceSummary(
        trace_id=trace.trace_id,
        created_at=trace.created_at,
        question=trace.question,
        mode=trace.mode,
        status=trace.status,
        llm_provider=trace.config.llm_provider if trace.config is not None else None,
        total_ms=trace.timings.get("total_ms") if trace.timings is not None else None,
        candidate_count=len(trace.candidates),
        kept_count=sum(1 for candidate in trace.candidates if candidate.kept),
        answer_status=trace_answer_status(trace),
        top_rerank_score=max(scores) if scores else None,
        reranker_model=trace.config.reranker_model if trace.config is not None else None,
        gated=not _picked_passages(trace),
        kind=trace.kind,
        rerank_min_score=trace.config.rerank_min_score if trace.config is not None else None,
        key_name=trace.key_name,
        # "default" for the default workspace: "" would read as no span at all.
        spans=",".join(name or "default" for name in trace.spans),
    )


def trace_answer_status(trace: QueryTrace) -> str | None:
    """The trace's answer status; for a trace from before it was recorded, what its
    status says (an "insufficient_context" trace was one), else None."""

    if trace.answer_status is not None:
        return trace.answer_status
    return "insufficient_context" if trace.status == "insufficient_context" else None


class TraceSink(Protocol):
    """Minimal surface ``RagPipeline`` needs to record a trace."""

    def add(self, trace: QueryTrace) -> None: ...


class TraceArchiveStore(Protocol):
    """Where traces are also kept on disk (``api.trace_archive.TraceArchive``)."""

    def add(self, trace: QueryTrace) -> None: ...

    def get(self, trace_id: str) -> QueryTrace | None: ...

    def get_many(self, trace_ids: Sequence[str]) -> dict[str, QueryTrace]: ...

    def recent(self, workspace: str | None, limit: int) -> list[QueryTrace]: ...

    def summaries(
        self,
        workspace: str | None,
        limit: int,
        answer_statuses: AbstractSet[str] | None,
        key_name: str | None = None,
        *,
        replayable: bool = False,
    ) -> list[TraceSummary]: ...

    def export_lines(self, workspace: str) -> Iterator[str]: ...

    def delete_workspace(self, workspace: str) -> int: ...


def trace_to_json(trace: QueryTrace) -> str:
    return json.dumps(dataclasses.asdict(trace), ensure_ascii=False)


def _known_fields[T](cls: type[T], data: dict[str, Any]) -> dict[str, Any]:
    # A row written by another version may carry a field this one doesn't know (or
    # lack one it added, which then takes its default).
    names = {field.name for field in dataclasses.fields(cls)}  # type: ignore[arg-type]
    return {key: value for key, value in data.items() if key in names}


def trace_from_json(body: str) -> QueryTrace:
    data = json.loads(body)
    config = data.get("config")
    data["config"] = TraceConfig(**_known_fields(TraceConfig, config)) if config else None
    data["candidates"] = [
        TraceCandidate(**_known_fields(TraceCandidate, candidate))
        for candidate in data.get("candidates") or []
    ]
    usage = data.get("usage")
    data["usage"] = tuple(usage) if isinstance(usage, list) and len(usage) == 2 else None
    return QueryTrace(**_known_fields(QueryTrace, data))


class TraceStore:
    """Thread-safe in-memory ring buffer of recent query traces, optionally backed by
    an on-disk archive (TRACE_STORE_PATH) that outlives the ring and restarts."""

    def __init__(self, max_retained: int, archive: TraceArchiveStore | None = None) -> None:
        self._max_retained = max_retained
        self._archive = archive
        self._lock = Lock()
        self._traces: OrderedDict[str, QueryTrace] = OrderedDict()

    def add(self, trace: QueryTrace) -> None:
        with self._lock:
            self._traces[trace.trace_id] = trace
            self._traces.move_to_end(trace.trace_id)
            while len(self._traces) > self._max_retained:
                self._traces.popitem(last=False)
                traces_evicted_total.inc()
        if self._archive is not None:
            try:
                self._archive.add(trace)
            except Exception:  # noqa: BLE001 - a full disk must not fail the answer
                logger.warning("Could not archive trace %s.", trace.trace_id, exc_info=True)

    def get(self, trace_id: str) -> QueryTrace | None:
        """Return a snapshot of a trace, or None if unknown/evicted.

        Returns a shallow copy (not the live object) so a caller can never observe a
        trace mutated after it was stored — traces are written once via ``add`` and
        never updated in place, but this keeps that guarantee explicit.
        """

        with self._lock:
            trace = self._traces.get(trace_id)
            if trace is not None:
                return replace(trace)
        if self._archive is None:
            return None
        try:
            return self._archive.get(trace_id)
        except Exception:  # noqa: BLE001 - an unreadable archive is a miss
            logger.warning("Could not read trace %s from the archive.", trace_id, exc_info=True)
            return None

    def get_many(self, trace_ids: Sequence[str]) -> dict[str, QueryTrace]:
        """Snapshots of the traces of ``trace_ids`` still known, by id (as ``get`` for
        each): memory first, the rest from the archive in one read."""

        found: dict[str, QueryTrace] = {}
        with self._lock:
            for trace_id in trace_ids:
                trace = self._traces.get(trace_id)
                if trace is not None:
                    found[trace_id] = replace(trace)
        missing = [trace_id for trace_id in trace_ids if trace_id not in found]
        if missing and self._archive is not None:
            try:
                found.update(self._archive.get_many(missing))
            except Exception:  # noqa: BLE001 - an unreadable archive is a miss
                logger.warning("Could not read traces from the archive.", exc_info=True)
        return found

    def delete_workspace(self, workspace: str) -> int:
        """Forget ``workspace``'s traces (it was deleted), in memory and archived; how
        many were held in memory."""

        with self._lock:
            gone = [key for key, trace in self._traces.items() if trace.workspace == workspace]
            for key in gone:
                del self._traces[key]
        if self._archive is not None:
            try:
                self._archive.delete_workspace(workspace)
            except Exception:  # noqa: BLE001 - logged; the workspace is gone regardless
                logger.warning("Could not remove workspace %r's archived traces.", workspace)
        return len(gone)

    def list_traces(self, workspace: str | None = None) -> list[QueryTrace]:
        """Return the retained traces, newest first; only ``workspace``'s when given.
        With an archive, its newest ``max_retained`` (they outlive a restart)."""

        if self._archive is not None:
            try:
                return self._archive.recent(workspace, self._max_retained)
            except Exception:  # noqa: BLE001 - fall back to what memory holds
                logger.warning("Could not list traces from the archive.", exc_info=True)
        with self._lock:
            return [
                replace(trace)
                for trace in reversed(self._traces.values())
                if workspace is None or trace.workspace == workspace
            ]

    def list_summaries(
        self,
        workspace: str | None = None,
        answer_statuses: AbstractSet[str] | None = None,
        *,
        limit: int | None = None,
        key_name: str | None = None,
        replayable: bool = False,
    ) -> list[TraceSummary]:
        """The trace list's rows, newest first: ``workspace``'s, and with
        ``answer_statuses`` only traces with one of them. With an archive, its newest
        ``limit`` (default ``max_retained``) matching ones, read from its summary
        columns (no prompts) — the score report reads the whole archive. With
        ``key_name``, only the traces that key asked for. ``replayable``: only those a
        what-if can ask again (``is_replayable``)."""

        if self._archive is not None:
            try:
                if replayable:
                    return self._archive.summaries(
                        workspace,
                        limit or self._max_retained,
                        answer_statuses,
                        key_name,
                        replayable=True,
                    )
                return self._archive.summaries(
                    workspace, limit or self._max_retained, answer_statuses, key_name
                )
            except Exception:  # noqa: BLE001 - fall back to what memory holds
                logger.warning("Could not list traces from the archive.", exc_info=True)
        with self._lock:
            traces = [
                trace
                for trace in reversed(self._traces.values())
                if (workspace is None or trace.workspace == workspace)
                and (key_name is None or trace.key_name == key_name)
            ]
        summaries = [summarize_trace(trace) for trace in traces]
        if answer_statuses is not None:
            summaries = [s for s in summaries if s.answer_status in answer_statuses]
        if replayable:
            summaries = [s for s in summaries if is_replayable(s)]
        return summaries[:limit] if replayable and limit else summaries

    def export_lines(self, workspace: str) -> Iterator[str]:
        """``workspace``'s traces as JSON Lines, oldest first: every archived one, or
        the ring's without an archive."""

        if self._archive is not None:
            yield from self._archive.export_lines(workspace)
            return
        for trace in reversed(self.list_traces(workspace)):
            yield trace_to_json(trace) + "\n"


def is_replayable(summary: TraceSummary) -> bool:
    """A trace a what-if can ask again: a question's, gated, with an answer status,
    asked of one workspace (one across workspaces would be searched in one only)."""

    return (
        summary.kind == "question"
        and bool(summary.gated)
        and bool(summary.answer_status)
        and not summary.spans
    )


def build_trace_candidates(
    fused_candidates: Sequence[RetrievedChunk],
    scored_chunks: Sequence[RerankedChunk],
    kept_chunks: Sequence[RerankedChunk],
    selected_chunks: Sequence[RerankedChunk],
    *,
    min_score: float,
    diversity_dropped_ids: AbstractSet[str] = frozenset(),
    context_budget_dropped_ids: AbstractSet[str] = frozenset(),
    relative_cut_ids: AbstractSet[str] = frozenset(),
    cited_source_numbers: AbstractSet[int] = frozenset(),
    leg_ranks: Mapping[str, Sequence[int | None]] | None = None,
) -> list[TraceCandidate]:
    """Join the fused, scored, kept, and context-selected candidate lists by point id.

    ``fused_candidates`` is the full RRF-fused list (before any candidate is dropped
    for exceeding ``rerank_candidates``); ``scored_chunks`` is everything the
    cross-encoder actually scored (``RerankOutcome.scored``); ``kept_chunks`` is what
    survived the ``min_score``/``rerank_top_k`` cut; ``selected_chunks`` is the
    ``max_context_chunks`` prefix of ``kept_chunks`` that actually reached generation.
    """

    scored_by_id = {chunk.point_id: chunk for chunk in scored_chunks}
    kept_ids = {chunk.point_id for chunk in kept_chunks}
    selected_ids = {chunk.point_id for chunk in selected_chunks}
    expanded_ids = {chunk.point_id for chunk in selected_chunks if chunk.expanded_text is not None}
    # The prompt numbers its passages from 1 in this order; the fitter drops from the
    # end, so the ones it dropped have no number and the rest keep theirs.
    numbers = {
        chunk.point_id: number
        for number, chunk in enumerate(
            (c for c in selected_chunks if c.point_id not in context_budget_dropped_ids), start=1
        )
    }

    worked_out = {
        chunk.point_id: dataclasses.asdict(chunk.calculation)
        for chunk in selected_chunks
        if chunk.calculation is not None
    }

    rows = {
        chunk.point_id: dataclasses.asdict(chunk.register_row)
        for chunk in selected_chunks
        if chunk.register_row is not None
    }

    result: list[TraceCandidate] = []
    for candidate in fused_candidates:
        scored = scored_by_id.get(candidate.point_id)
        kept = candidate.point_id in kept_ids
        rerank_score = scored.rerank_score if scored is not None else None
        drop_reason: DropReason | None = None
        if not kept:
            if scored is None:
                drop_reason = "not_scored"
            elif scored.rerank_score < min_score:
                drop_reason = "below_min_score"
            elif candidate.point_id in diversity_dropped_ids:
                drop_reason = "near_duplicate"
            elif candidate.point_id in relative_cut_ids:
                drop_reason = "relative_cut"
            else:
                drop_reason = "top_k_cut"
        elif candidate.point_id in context_budget_dropped_ids:
            drop_reason = "context_budget"
        elif candidate.point_id not in selected_ids:
            # Kept by rerank, but past the max_context_chunks prefix the prompt takes.
            drop_reason = "context_limit"
        result.append(
            TraceCandidate(
                point_id=candidate.point_id,
                workspace=candidate.workspace,
                filename=candidate.filename,
                page=candidate.page,
                section=candidate.section,
                chunk_id=candidate.chunk_id,
                retrieval_score=candidate.score,
                rerank_score=rerank_score,
                kept=kept,
                drop_reason=drop_reason,
                selected_for_context=candidate.point_id in selected_ids,
                neighbor_expanded=candidate.point_id in expanded_ids,
                source_number=numbers.get(candidate.point_id),
                cited=numbers.get(candidate.point_id) in cited_source_numbers,
                dense_rank=(leg_ranks or {}).get(candidate.point_id, (None, None))[0],
                sparse_rank=(leg_ranks or {}).get(candidate.point_id, (None, None))[1],
                calculation=worked_out.get(candidate.point_id),
                register_row=rows.get(candidate.point_id),
            )
        )
    result.extend(
        TraceCandidate(
            point_id=chunk.point_id,
            filename=chunk.filename,
            page=chunk.page,
            section=chunk.section,
            chunk_id=chunk.chunk_id,
            retrieval_score=0.0,
            rerank_score=None,
            kept=True,
            drop_reason=None,
            selected_for_context=True,
            neighbor_expanded=False,
            source_number=numbers.get(chunk.point_id),
            cited=numbers.get(chunk.point_id) in cited_source_numbers,
            register_row=rows[chunk.point_id],
        )
        for chunk in selected_chunks
        if not chunk.searched
    )
    return result

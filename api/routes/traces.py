"""Query trace routes."""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import StringConstraints

from api.answer_cache import AnswerCache
from api.audit import audit
from api.corpus import bump_corpus_generation
from api.dependencies import (
    get_answer_cache,
    get_workspace_settings_store,
    require_api_key,
    require_full_key,
)
from api.feedback import FeedbackStore
from api.keys import KeyGrant
from api.pipeline import RagPipeline, RetrievalPhase, filter_from_record
from api.query_log import LoggedQuery
from api.relevance import UNANSWERED_STATUSES, TraceDiff, score_report, trace_diff
from api.reranking import RerankedChunk
from api.routes.deps import (
    FeedbackStoreDep,
    QueryLogDep,
    QuestionSlotsDep,
    RagPipelineDep,
    SettingsDep,
    TraceGrantDep,
    TraceOwnerDep,
    TraceStoreDep,
    charge_runs,
)
from api.routes.questions import question_slot
from api.routes.responses import trace_detail_response, trace_summary_response
from api.schemas import (
    REQUEST_FILENAME_MAX_CHARS,
    AnswerCacheClearResponse,
    AnswerCacheResponse,
    CachedQuestionResponse,
    CalibrateRequest,
    QueryLogEntryResponse,
    QueryLogResponse,
    QueryRecheckItemResponse,
    QueryRecheckResponse,
    ScoreReportResponse,
    TraceCandidateChangeResponse,
    TraceCandidateResponse,
    TraceDetailResponse,
    TraceDiffResponse,
    TraceListResponse,
    TraceRerunRequest,
    TraceRerunResponse,
    TraceSettingChangeResponse,
    TraceWhatIfItemResponse,
    TraceWhatIfRequest,
    TraceWhatIfResponse,
)
from api.settings import AppSettings
from api.streaming import ClosingStreamingResponse
from api.tracing import (
    QueryTrace,
    TraceNotFoundError,
    TraceStore,
    TraceSummary,
    is_replayable,
)
from api.workspace_settings import WorkspaceSettingsStore
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)

# The most rows one GET /query-log returns.
QUERY_LOG_LIST_MAX = 1000
# The most unanswered questions one POST /query-log/recheck searches again.
RECHECK_MAX = 100
# One re-check at a time: each searches up to RECHECK_MAX questions in a row.
_recheck_running = threading.Lock()


def _may_read(spans: str | list[str], grant: KeyGrant | None) -> bool:
    """Whether ``grant`` may see a trace that spans ``spans`` (an answer across
    workspaces quotes each one's passages): every one must be allowed it."""

    # A summary's column names the default "default" (an empty string would read as
    # "spans nothing"); a trace's list keeps it as "".
    names = [name for name in spans.split(",") if name] if isinstance(spans, str) else spans
    if grant is None or not names:
        return True
    return all(grant.can_use(name) for name in names)


def _own_trace(
    trace_store: TraceStore,
    settings: AppSettings,
    trace_id: str,
    owner: str | None = None,
    grant: KeyGrant | None = None,
) -> QueryTrace:
    trace = trace_store.get(trace_id)
    # Another workspace's or key's trace is "not found" here, the same as an unknown id;
    # so is one across workspaces this key isn't allowed every one of.
    if (
        trace is None
        or trace.workspace != workspace_of(settings)
        or (owner is not None and trace.key_name != owner)
        or not _may_read(trace.spans, grant)
    ):
        raise TraceNotFoundError(f"No trace found with id '{trace_id}'.")
    return trace


# Ratings read for labels=feedback, newest first (the store keeps at most FEEDBACK_MAX_ROWS).
FEEDBACK_LABEL_ROWS = 50_000


# A score this much above the logged one counts as the documents having moved on.
RECHECK_SCORE_GAIN = 0.02


def _recheck_rows(
    rows: Sequence[LoggedQuery], pipeline: RagPipeline, budget_seconds: float
) -> tuple[list[QueryRecheckItemResponse], bool]:
    """Search each unanswered question again (what was searched for it: a follow-up's
    rewrite), over what it was asked over (its documents, tags and narrowing, when the
    log has them; the whole workspace for an older row). Summaries are left out: their
    "question" is a task line. Each question is on its own (an error is that item's),
    and the whole stops after ``budget_seconds`` (0 = no limit): a proxy times a long
    request out."""

    deadline = time.monotonic() + budget_seconds if budget_seconds > 0 else None
    items: list[QueryRecheckItemResponse] = []
    seen: set[str] = set()
    for row in rows:
        if row.kind == "summary":
            continue
        query = row.retrieval_query or row.question
        # Asked several times (over the same scope): searched once.
        folded = " ".join(query.split()).casefold() + json.dumps(row.scope, sort_keys=True)
        if folded in seen or not query.strip():
            continue
        if deadline is not None and time.monotonic() >= deadline:
            return items, True
        seen.add(folded)
        scope = row.scope or {}
        try:
            narrowing = scope.get("narrowing")
            phase = pipeline.retrieve(
                query,
                filenames=scope.get("filenames") or None,
                tags=scope.get("tags") or None,
                for_generation=False,
                narrow=filter_from_record(narrowing) if isinstance(narrowing, dict) else None,
            )
        except Exception as exc:  # noqa: BLE001 - one question's failure is its own
            logger.warning("Re-checking %r failed: %s", query[:80], exc)
            items.append(
                QueryRecheckItemResponse(
                    question=row.question,
                    status=row.status,
                    covered_now=False,
                    error="The search failed; see the server log.",
                )
            )
            continue
        # By score, not position: RERANK_DENSE_BLEND can put a lower-scored passage first.
        top = max(phase.scored_chunks, key=lambda chunk: chunk.rerank_score, default=None)
        items.append(
            QueryRecheckItemResponse(
                question=row.question,
                status=row.status,
                covered_now=_covered_now(row, phase, top),
                top_score=top.rerank_score if top is not None else None,
                top_filename=top.filename if top is not None else None,
                top_chunk_id=top.chunk_id if top is not None else None,
            )
        )
    return items, False


def _covered_now(row: LoggedQuery, phase: RetrievalPhase, top: RerankedChunk | None) -> bool:
    """A passage clears the bar now, and something changed since it went unanswered:
    a model that declined over passages that already cleared the bar would decline
    again, so the same top passage at the same score is not "covered now"."""

    if top is None or not phase.context_chunks or phase.below_min_score:
        return False
    if row.top_score is None:
        return True
    if top.rerank_score > row.top_score + RECHECK_SCORE_GAIN:
        return True
    return row.top_filename is not None and top.filename != row.top_filename


def _what_if_rows(
    summaries: Sequence[TraceSummary],
    trace_store: TraceStore,
    pipeline: RagPipeline,
    update: dict[str, float | int],
    budget_seconds: float,
) -> tuple[list[TraceWhatIfItemResponse], bool]:
    """Each traced question's retrieval run again under ``update`` (as
    ``rerun_retrieval`` does: its rewrite, scope and narrowing); each on its own, and
    the whole stops after ``budget_seconds`` (0 = no limit)."""

    deadline = time.monotonic() + budget_seconds if budget_seconds > 0 else None
    items: list[TraceWhatIfItemResponse] = []
    traces = trace_store.get_many([summary.trace_id for summary in summaries])
    for summary in summaries:
        if deadline is not None and time.monotonic() >= deadline:
            return items, True
        trace = traces.get(summary.trace_id)
        if trace is None or trace.config is None:
            continue
        answered_before = summary.answer_status not in UNANSWERED_STATUSES
        try:
            phase, _ = pipeline.rerun_retrieval(trace, update)
        except Exception as exc:  # noqa: BLE001 - one question's failure is its own
            logger.warning("What-if for trace %s failed: %s", summary.trace_id, exc)
            items.append(
                TraceWhatIfItemResponse(
                    trace_id=summary.trace_id,
                    question=summary.question,
                    answered_before=answered_before,
                    would_answer=False,
                    error="The search failed; see the server log.",
                )
            )
            continue
        # By score, not position: RERANK_DENSE_BLEND can put a lower-scored passage first.
        top = max(phase.scored_chunks, key=lambda chunk: chunk.rerank_score, default=None)
        items.append(
            TraceWhatIfItemResponse(
                trace_id=summary.trace_id,
                question=summary.question,
                answered_before=answered_before,
                # Passages cleared the bar (as POST /traces/{id}/rerun says it): the
                # weak-match fallback's closest passages don't count — a model told
                # they match weakly mostly declines.
                would_answer=bool(phase.context_chunks) and not phase.below_min_score,
                weak_matches=phase.below_min_score,
                top_score=top.rerank_score if top is not None else None,
            )
        )
    return items, False


def _diff_response(diff: TraceDiff) -> TraceDiffResponse:
    return TraceDiffResponse(
        question_a=diff.question_a,
        question_b=diff.question_b,
        same_answer=diff.same_answer,
        settings=[TraceSettingChangeResponse(name=c.name, a=c.a, b=c.b) for c in diff.settings],
        candidates=[TraceCandidateChangeResponse(**dataclasses.asdict(c)) for c in diff.candidates],
    )


router = APIRouter()


# What was asked, newest first (QUERY_LOG_ENABLED). Operator data — what users
# typed — so the full key only, and only the request's workspace's.
@router.get(
    "/query-log",
    response_model=QueryLogResponse,
    dependencies=[Depends(require_full_key)],
    responses={404: {"description": "The query log is off (QUERY_LOG_ENABLED)."}},
)
def list_query_log(
    query_log: QueryLogDep,
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=QUERY_LOG_LIST_MAX)] = 200,
    uncovered: bool = False,
    filename: Annotated[str | None, Query(max_length=REQUEST_FILENAME_MAX_CHARS)] = None,
) -> QueryLogResponse:
    if query_log is None:
        raise HTTPException(status_code=404, detail="The query log is not enabled.")
    rows = query_log.recent(
        workspace_of(settings), limit=limit, uncovered=uncovered, filename=filename
    )
    return QueryLogResponse(
        queries=[
            QueryLogEntryResponse(
                created_at=row.created_at,
                question=row.question,
                status=row.status,
                top_score=row.top_score,
                mode=row.mode,
                trace_id=row.trace_id,
                filenames=list(row.filenames),
                kind=row.kind,
                cached=row.cached,
                filenames_cited=row.cited,
                retrieval_query=row.retrieval_query,
                scope=row.scope,
                key_name=row.key_name,
            )
            for row in rows
        ]
    )


# The questions that went unanswered, searched again now (after an upload, say):
# retrieval only, no LLM call. One at a time, taking a question slot while it runs;
# the full key, as the query log itself.
@router.post(
    "/query-log/recheck",
    response_model=QueryRecheckResponse,
    dependencies=[Depends(require_full_key)],
    responses={
        404: {"description": "The query log is off (QUERY_LOG_ENABLED)."},
        409: {"description": "A re-check is already running."},
        429: {"description": "Every question slot is busy."},
    },
)
def recheck_query_log(
    query_log: QueryLogDep,
    settings: SettingsDep,
    pipeline: RagPipelineDep,
    slots: QuestionSlotsDep,
    http_request: Request,
    limit: Annotated[int, Query(ge=1, le=RECHECK_MAX)] = 20,
) -> QueryRecheckResponse:
    if query_log is None:
        raise HTTPException(status_code=404, detail="The query log is not enabled.")
    if not _recheck_running.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A re-check is already running.")
    try:
        rows = query_log.recent(workspace_of(settings), limit=limit, uncovered=True)
        # A search per row, counted as a what-if counts its re-runs.
        charge_runs(http_request, len(rows), "a re-check counts each question it searches")
        release = question_slot(slots, count_metric=False)
        try:
            items, stopped_early = _recheck_rows(
                rows, pipeline, float(settings.recheck_time_budget_seconds)
            )
        finally:
            release()
    finally:
        _recheck_running.release()
    return QueryRecheckResponse(
        checked=len(items),
        covered_now=sum(item.covered_now for item in items),
        items=items,
        stopped_early=stopped_early,
    )


# The best rerank score of each traced question, answered against not: what a
# RERANK_MIN_SCORE for this corpus would be. Scores and counts only (no text), so
# the read key, as the trace list. Before /traces/{trace_id}.
@router.get(
    "/traces/score-report",
    response_model=ScoreReportResponse,
    dependencies=[Depends(require_api_key)],
)
def trace_score_report(
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    feedback: FeedbackStoreDep,
    since: Annotated[
        float | None, Query(ge=0, description="Only traces asked since (epoch seconds).")
    ] = None,
    bar: Annotated[
        float | None,
        Query(ge=0, le=1, description="Only traces answered under this RERANK_MIN_SCORE."),
    ] = None,
    labels: Annotated[
        Literal["model", "feedback"],
        Query(
            description="What decides each side: the answer's status (model), or "
            "people's ratings of the answers (feedback; FEEDBACK_ENABLED)."
        ),
    ] = "model",
) -> ScoreReportResponse:
    # The ratings are the full key's to read (GET /feedback); counts made from them too.
    if labels == "feedback" and grant.level == "read":
        raise HTTPException(status_code=403, detail=READ_ONLY_FEEDBACK_ERROR)
    return _score_report(trace_store, settings, feedback, labels, since=since, bar=bar, owner=owner)


READ_ONLY_FEEDBACK_ERROR = (
    "A report decided by people's ratings needs the full API key, as the ratings do."
)


def _score_report(
    trace_store: TraceStore,
    settings: AppSettings,
    feedback: FeedbackStore | None,
    labels: str,
    *,
    since: float | None = None,
    bar: float | None = None,
    owner: str | None = None,
) -> ScoreReportResponse:
    # Every archived trace, not the list's newest hundred: 20 a side is the floor
    # for a suggestion, and a thin sample makes a noisy one.
    ratings: dict[str, str] | None = None
    if labels == "feedback":
        if feedback is None:
            raise HTTPException(
                status_code=404, detail="Feedback is not enabled (FEEDBACK_ENABLED)."
            )
        ratings = {}
        # Newest first: a trace's latest answer-level rating stands.
        for row in feedback.list_recent(
            limit=FEEDBACK_LABEL_ROWS, workspace=workspace_of(settings)
        ):
            if row.trace_id and row.citation_source_number is None and row.kind == "question":
                ratings.setdefault(row.trace_id, row.rating)
    report = score_report(
        # A named key's own traces only, as the trace list (``owner``).
        trace_store.list_summaries(
            workspace_of(settings), limit=int(settings.trace_store_max_rows), key_name=owner
        ),
        float(settings.rerank_min_score),
        reranker_model=settings.reranker_model,
        since=since,
        bar=bar,
        ratings=ratings,
    )
    return ScoreReportResponse(**dataclasses.asdict(report))


# Every trace of the request's workspace as JSON Lines, oldest first: all archived
# ones with TRACE_STORE_PATH, else the in-memory ring's. Prompts quote documents and
# what users asked, so the full key only (and rate-limited like /export). Registered
# before /traces/{trace_id}, which would otherwise take "export" as an id.
@router.get(
    "/traces/export",
    dependencies=[Depends(require_full_key)],
    response_class=StreamingResponse,
    responses={200: {"content": {"application/x-ndjson": {}}}},
)
def export_traces(
    trace_store: TraceStoreDep, settings: SettingsDep, grant: TraceGrantDep
) -> StreamingResponse:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())

    def readable() -> Iterator[str]:
        for line in trace_store.export_lines(workspace_of(settings)):
            # Answers across workspaces only for a key allowed every one of them.
            if '"spans": []' in line or _may_read(json.loads(line).get("spans") or [], grant):
                yield line

    return ClosingStreamingResponse(
        readable(),
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="docrag-traces-{stamp}.jsonl"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/traces", response_model=TraceListResponse, dependencies=[Depends(require_api_key)])
def list_traces(
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    answer_status: Annotated[
        list[Annotated[str, StringConstraints(max_length=40)]] | None,
        Query(
            max_length=10,
            description="Only traces with one of these answer statuses (repeatable): "
            "answered, uncited, insufficient_context, no_context.",
        ),
    ] = None,
) -> TraceListResponse:
    # Only the request's workspace's (X-Workspace): a trace quotes its documents.
    return TraceListResponse(
        traces=[
            trace_summary_response(summary)
            for summary in trace_store.list_summaries(
                workspace_of(settings),
                frozenset(answer_status) if answer_status else None,
                key_name=owner,
            )
            if _may_read(summary.spans, grant)
        ]
    )


@router.get(
    "/traces/{trace_id}",
    response_model=TraceDetailResponse,
    dependencies=[Depends(require_api_key)],
)
def get_trace(
    trace_id: str,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
) -> TraceDetailResponse:
    return trace_detail_response(_own_trace(trace_store, settings, trace_id, owner, grant))


# This workspace's cached answers (ANSWER_CACHE_SIZE): what was asked and how old the
# answer is. Clearing them is the way out after a bad answer or a provider change,
# short of waiting out ANSWER_CACHE_TTL_SECONDS. Questions users asked: full key.
@router.get(
    "/answer-cache",
    response_model=AnswerCacheResponse,
    dependencies=[Depends(require_full_key)],
)
def answer_cache_entries(
    settings: SettingsDep,
    cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
    grant: TraceGrantDep,
) -> AnswerCacheResponse:
    if cache is None:
        return AnswerCacheResponse(
            enabled=False,
            entries=[],
            total_entries=0,
            max_entries=0,
            ttl_seconds=0.0,
            in_flight=0,
        )
    return AnswerCacheResponse(
        enabled=True,
        entries=[
            CachedQuestionResponse(question=question, age_seconds=round(age, 1))
            for question, age in cache.entries_for(settings.qdrant_collection)
        ],
        # A key limited to some workspaces counts only this one's: the server's
        # totals would show question activity in workspaces it can't use.
        total_entries=len(cache)
        if grant.everywhere
        else cache.count_for(settings.qdrant_collection),
        max_entries=cache.max_entries,
        ttl_seconds=cache.ttl_seconds,
        in_flight=len(cache.inflight)
        if grant.everywhere
        else cache.inflight.count_for(settings.qdrant_collection),
    )


@router.delete(
    "/answer-cache",
    response_model=AnswerCacheClearResponse,
    dependencies=[Depends(require_full_key)],
)
def clear_answer_cache(
    settings: SettingsDep,
    cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
) -> AnswerCacheClearResponse:
    removed = cache.drop_collection(settings.qdrant_collection) if cache is not None else 0
    audit("answer_cache.clear", workspace=workspace_of(settings), removed=removed)
    return AnswerCacheClearResponse(removed=removed)


# A traced question searched again under other ranking settings — "would a lower
# bar have answered it?" — compared with the trace. Retrieval only: no LLM call,
# nothing stored. Takes a question slot, as a search does; the read key, as traces.
@router.post(
    "/traces/{trace_id}/rerun",
    response_model=TraceRerunResponse,
    dependencies=[Depends(require_api_key)],
    responses={429: {"description": "Every question slot is busy."}},
)
def rerun_trace(
    trace_id: str,
    request: TraceRerunRequest,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    pipeline: RagPipelineDep,
    slots: QuestionSlotsDep,
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
) -> TraceRerunResponse:
    original = _own_trace(trace_store, settings, trace_id, owner, grant)
    if original.kind != "question" or original.config is None:
        raise HTTPException(status_code=400, detail="Only a question's trace can be run again.")
    if original.spans:
        raise HTTPException(
            status_code=409,
            detail="An answer across workspaces can't be run again (a rerun searches one).",
        )
    update = request.model_dump(exclude_none=True)
    if int(update.get("rerank_top_k", settings.rerank_top_k)) > int(settings.fused_top_n):
        raise HTTPException(status_code=400, detail="rerank_top_k can't exceed FUSED_TOP_N.")
    release = question_slot(slots, count_metric=False)
    try:
        phase, rerun = pipeline.rerun_retrieval(original, update)
    finally:
        release()
    return TraceRerunResponse(
        query=original.condensed_question or original.question,
        settings=update,
        would_answer=bool(phase.context_chunks) and not phase.below_min_score,
        weak_matches=phase.below_min_score,
        diff=_diff_response(trace_diff(original, rerun)),
        candidates=[
            TraceCandidateResponse.model_validate(dataclasses.asdict(candidate))
            for candidate in rerun.candidates
        ],
    )


# The latest traced questions searched again under a proposed bar (or floor, or
# fallback): how many would be answered — what changing the setting would do, before
# it is changed. Retrieval only; one question slot for the whole run, the read key
# as a single re-run.
@router.post(
    "/traces/what-if",
    response_model=TraceWhatIfResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        409: {"description": "A re-check is already running."},
        429: {"description": "Every question slot is busy."},
    },
)
def what_if(
    request: TraceWhatIfRequest,
    http_request: Request,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    pipeline: RagPipelineDep,
    slots: QuestionSlotsDep,
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
) -> TraceWhatIfResponse:
    update = request.model_dump(exclude_none=True, exclude={"limit", "only_unanswered"})
    statuses = UNANSWERED_STATUSES if request.only_unanswered else None
    # Chosen in the archive's query: it read up to TRACE_STORE_MAX_ROWS rows to keep 100.
    summaries = [
        summary
        for summary in trace_store.list_summaries(
            workspace_of(settings),
            statuses,
            limit=request.limit,
            key_name=owner,
            replayable=True,
        )
        if is_replayable(summary)
    ][: request.limit]
    # A retrieval and rerank per saved question: counted as a batch counts its questions.
    if not _recheck_running.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A re-check is already running.")
    try:
        # After the 409: one refused because a re-check runs costs no tokens.
        charge_runs(http_request, len(summaries), "a what-if counts each question it re-runs")
        release = question_slot(slots, count_metric=False)
        try:
            items, stopped_early = _what_if_rows(
                summaries,
                trace_store,
                pipeline,
                update,
                float(settings.recheck_time_budget_seconds),
            )
        finally:
            release()
    finally:
        _recheck_running.release()
    counted = [item for item in items if item.error is None]
    gained = [item for item in counted if item.would_answer and not item.answered_before]
    lost = [item for item in counted if item.answered_before and not item.would_answer]
    return TraceWhatIfResponse(
        settings=update,
        checked=len(counted),
        would_answer=sum(item.would_answer for item in counted),
        newly_answered=len(gained),
        newly_unanswered=len(lost),
        items=items,
        stopped_early=stopped_early,
    )


# Why two runs of a question went differently: the settings that differ, and the
# candidates whose rank, selection or drop reason moved.
@router.get(
    "/traces/{trace_id}/diff/{other_id}",
    response_model=TraceDiffResponse,
    dependencies=[Depends(require_api_key)],
)
def diff_traces(
    trace_id: str,
    other_id: str,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    owner: TraceOwnerDep,
    grant: TraceGrantDep,
) -> TraceDiffResponse:
    return _diff_response(
        trace_diff(
            _own_trace(trace_store, settings, trace_id, owner, grant),
            _own_trace(trace_store, settings, other_id, owner, grant),
        )
    )


def register(app: FastAPI) -> None:
    """Register the trace routes."""

    app.include_router(router)


# The request's workspace's RERANK_MIN_SCORE worked out from its own traces (the
# score report's suggestion) and, with ``apply``, written into its settings: each
# corpus gets the bar its questions call for, where calibrating meant reading the
# report and setting it by hand. Full key (an /admin/ route).
@router.post(
    "/admin/calibrate",
    response_model=ScoreReportResponse,
    dependencies=[Depends(require_full_key)],
    responses={
        404: {"description": "Feedback labels asked for with feedback off."},
        409: {"description": "No suggestion to apply (too few traces)."},
    },
)
def calibrate(
    request: CalibrateRequest,
    trace_store: TraceStoreDep,
    settings: SettingsDep,
    feedback: FeedbackStoreDep,
    store: Annotated[WorkspaceSettingsStore, Depends(get_workspace_settings_store)],
    cache: Annotated[AnswerCache | None, Depends(get_answer_cache)],
) -> ScoreReportResponse:
    report = _score_report(trace_store, settings, feedback, request.labels)
    if not request.apply:
        return report
    if report.suggested_min_score is None:
        raise HTTPException(status_code=409, detail=f"Nothing to apply: {report.note}")
    workspace = workspace_of(settings)
    store.update(workspace, rerank_min_score=report.suggested_min_score)
    # Answers cached under the old bar would be served as if given under this one.
    if cache is not None:
        cache.drop_collection(settings.qdrant_collection)
    bump_corpus_generation((), collection=settings.qdrant_collection)
    audit(
        "workspace.calibrate",
        workspace=workspace,
        rerank_min_score=report.suggested_min_score,
        labels=request.labels,
    )
    return report.model_copy(update={"applied": True})

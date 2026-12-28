"""Search route: ranked passages for a query, with no LLM call."""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from api.citations import query_spans
from api.dependencies import (
    require_api_key,
)
from api.explain import explain
from api.parsers.common import clean_text
from api.passage_selection import recency_ordered, without_recency_for_the_past
from api.pipeline import AnswerOverrides, RagPipeline
from api.qdrant_schema import EmbeddingModelMismatchError
from api.reranking import RerankedChunk
from api.routes.deps import QuestionSlotsDep, RagPipelineDep, WorkspaceSpannerDep
from api.routes.questions import (
    _watch_disconnect,
    charge_runs,
    check_question_text,
    passage_narrowing,
    question_slot,
)
from api.routes.responses import history_messages, table_query
from api.schemas import (
    CitationSpanResponse,
    RecheckRequest,
    RecheckResponse,
    RecheckSourceResponse,
    SearchExplanationResponse,
    SearchRequest,
    SearchResponse,
    SearchResultResponse,
    SearchTimingsResponse,
    VerifyRequest,
    VerifyResponse,
    VerifySentenceResponse,
)
from api.settings import AppSettings
from api.verify import (
    MAX_VERIFY_SENTENCES,
    SentenceCheck,
    VerifyAbandoned,
    recheck,
    sentences_of,
    verify_text,
    with_calculation,
)

# Changed documents a recheck searches one by one; past this many, one search over all
# of them per sentence (each search is an embed, a hybrid search and a rerank).
RECHECK_SEARCHED_ONE_BY_ONE = 4


def _search_within(pipeline: Any, filenames: list[str]) -> Any:
    """For each changed document, its passages closest to a sentence (the passage an
    answer cited reads differently now). Each search is kept for the sentence: every
    source in a changed document used to search again, up to RECHECK_MAX_SOURCES
    searches and reranks for every sentence under one slot."""

    found: dict[tuple[str | None, str], list[RerankedChunk]] = {}
    together = len(filenames) > RECHECK_SEARCHED_ONE_BY_ONE

    def closest(scope: str | None, sentence: str) -> list[RerankedChunk]:
        key = (scope, sentence)
        if key not in found:
            found[key] = list(
                pipeline.retrieve(
                    sentence,
                    AnswerOverrides(),
                    filenames=filenames if scope is None else [scope],
                    for_generation=False,
                ).context_chunks
            )
        return found[key]

    def within(filename: str) -> Any:
        def search(sentence: str) -> list[RerankedChunk]:
            hits = closest(None if together else filename, sentence)
            return [chunk for chunk in hits if chunk.filename == filename][:3]

        return search

    return within


def _sentence_response(check: SentenceCheck) -> VerifySentenceResponse:
    chunk = check.chunk
    return VerifySentenceResponse(
        sentence=check.sentence,
        status=check.status,
        filename=chunk.filename if chunk else None,
        page=chunk.page if chunk else None,
        section=chunk.section if chunk else None,
        chunk_id=chunk.chunk_id if chunk else None,
        quote=check.quote,
        rerank_score=chunk.rerank_score if chunk else None,
        missing_numbers=list(check.missing_numbers),
    )


def _search_across(
    request: SearchRequest,
    pipeline: RagPipeline,
    spanned: list[tuple[str, AppSettings]],
    also_search: str | None = None,
) -> SearchResponse:
    """One query searched in each workspace, the passages merged by rerank score (the
    same cross-encoder scored them all, so the scores compare; no fusion across
    collections is needed) and cut to the asked number. ``also_search``: a rewritten
    follow-up's original wording, searched beside it as in one workspace."""

    overrides = AnswerOverrides(rerank_top_k=request.rerank_top_k)
    found: list[tuple[str, RerankedChunk, bool]] = []
    embed_ms = search_ms = rerank_ms = 0.0
    top_k = 0
    weak = True
    for name, settings in spanned:
        scoped = pipeline.for_settings(settings)
        try:
            phase = scoped.retrieve(
                request.query,
                overrides,
                filenames=request.filenames,
                tags=request.tags,
                for_generation=False,
                narrow=passage_narrowing(request),
                also_search=also_search,
            )
        except EmbeddingModelMismatchError as exc:
            raise HTTPException(
                status_code=409, detail=f"Workspace '{name or 'default'}': {exc}"
            ) from exc
        top_k = max(top_k, int(scoped.effective_settings(overrides).rerank_top_k))
        embed_ms += phase.embed_ms or 0.0
        search_ms += phase.search_ms or 0.0
        rerank_ms += phase.rerank_ms or 0.0
        if phase.context_chunks:  # one that found nothing says nothing about the others
            weak = weak and bool(phase.below_min_score)
        found.extend((name, chunk, bool(phase.below_min_score)) for chunk in phase.context_chunks)
    weak = weak and bool(found)
    # As an answer across workspaces chooses: a workspace that found only its closest
    # (below its bar) gives none while another's clear theirs.
    kept = [(name, chunk) for name, chunk, below in found if weak or not below]
    kept.sort(key=lambda item: item[1].rerank_score, reverse=True)
    query_text = clean_text(request.query)
    return SearchResponse(
        results=[
            SearchResultResponse(
                rank=rank,
                filename=chunk.filename,
                page=chunk.page,
                section=chunk.section,
                chunk_id=chunk.chunk_id,
                chunk_ordinal=chunk.chunk_ordinal,
                text=chunk.text,
                retrieval_score=chunk.retrieval_score,
                rerank_score=chunk.rerank_score,
                page_end=chunk.page_end,
                workspace=name,
                spans=[
                    CitationSpanResponse(start=span.start, end=span.end, quote=span.quote)
                    for span in query_spans(query_text, chunk.text, chunk.section)
                ],
            )
            for rank, (name, chunk) in enumerate(kept[: request.rerank_top_k or top_k], start=1)
        ],
        timings=SearchTimingsResponse(embed_ms=embed_ms, search_ms=search_ms, rerank_ms=rerank_ms),
        weak_matches=weak,
    )


def register(app: FastAPI) -> None:
    """Register the search and verify routes."""

    # A text (a draft answer, an email) checked against the documents a sentence at a
    # time: the passage and words that support each, or that none does. The search a
    # question uses and the span and number checks its citations get; no LLM call. Read
    # key allowed, as for /search; one question slot for the whole check.
    @app.post(
        "/questions/verify",
        response_model=VerifyResponse,
        dependencies=[Depends(require_api_key)],
    )
    async def verify(
        request: VerifyRequest,
        http_request: Request,
        pipeline: RagPipelineDep,
        slots: QuestionSlotsDep,
    ) -> VerifyResponse:
        check_question_text(request.text)
        if request.filenames or request.tags:

            def scope_empty() -> bool:
                return pipeline.scope_matches_nothing(request.filenames, request.tags)

            if await run_in_threadpool(scope_empty):
                return VerifyResponse(sentences=[], empty_scope=True)
        # A search and rerank per sentence: counted as a batch counts its questions.
        sentences = min(len(sentences_of(clean_text(request.text))), MAX_VERIFY_SENTENCES)
        # The slot first: a check refused as busy (429) must not use up the rate limit.
        release = question_slot(slots, count_metric=False)
        try:
            charge_runs(http_request, sentences, "a check counts each of its sentences")
        except BaseException:
            release()
            raise
        # A client that leaves stops the check before the next sentence's search,
        # freeing its slot (up to 20 searches and reranks otherwise ran for nobody).
        stop = threading.Event()
        watcher = asyncio.create_task(_watch_disconnect(http_request, stop))

        def search(sentence: str) -> list[RerankedChunk]:
            return list(
                pipeline.retrieve(
                    sentence,
                    AnswerOverrides(),
                    filenames=request.filenames,
                    tags=request.tags,
                    for_generation=False,
                ).context_chunks
            )

        try:
            checks, more = await run_in_threadpool(
                verify_text,
                clean_text(request.text),
                search,
                stop.is_set,
                # A passage found for several sentences is widened once (a Qdrant read).
                pipeline.remembered_neighbour_text(),
            )
        except VerifyAbandoned:
            raise HTTPException(status_code=499, detail="The client left.") from None
        finally:
            watcher.cancel()
            release()
        return VerifyResponse(
            sentences=[_sentence_response(check) for check in checks],
            more=more,
        )

    # A saved answer against the documents now: is each passage it cited still there as
    # it was, and does each sentence still hold (a changed document is searched for the
    # sentence instead)? No LLM. Read key allowed; one question slot.
    @app.post(
        "/questions/recheck",
        response_model=RecheckResponse,
        dependencies=[Depends(require_api_key)],
    )
    async def recheck_answer(
        request: RecheckRequest,
        http_request: Request,
        pipeline: RagPipelineDep,
        slots: QuestionSlotsDep,
    ) -> RecheckResponse:
        release = question_slot(slots, count_metric=False)
        stop = threading.Event()
        watcher = asyncio.create_task(_watch_disconnect(http_request, stop))

        def check() -> tuple[list[RecheckSourceResponse], list[SentenceCheck], bool]:
            states: list[RecheckSourceResponse] = []
            cited: dict[int, Any] = {}
            by_file: dict[str, list[str]] = {}
            for source in request.sources:
                by_file.setdefault(source.filename, []).append(source.chunk_id)
            now = pipeline.passages_now_of(by_file)
            # Only documents a cited passage went from: every indexed one counted made
            # an answer citing five documents search them all together once one changed,
            # and the others crowded out its passages.
            changed = sorted(
                name
                for name, (indexed, found) in now.items()
                if indexed and any(chunk_id not in found for chunk_id in by_file[name])
            )
            within = _search_within(pipeline, changed)
            for source in request.sources:
                indexed, found = now[source.filename]
                passage = found.get(source.chunk_id)
                state = "unchanged" if passage else "changed" if indexed else "deleted"
                states.append(
                    RecheckSourceResponse(
                        source_number=source.source_number,
                        filename=source.filename,
                        chunk_id=source.chunk_id,
                        state=state,
                    )
                )
                # A number given twice keeps its first passage (it names one source).
                if source.source_number in cited:
                    continue
                if passage is not None:
                    cited[source.source_number] = [passage]
                elif indexed:
                    cited[source.source_number] = within(source.filename)
                else:
                    cited[source.source_number] = []
                # A figure worked out over the sheet is in no passage: worked out again.
                if source.calculation is not None and indexed:
                    again = pipeline.recalculated(source.filename, table_query(source.calculation))
                    if again is not None:
                        cited[source.source_number] = with_calculation(
                            cited[source.source_number], again, source.filename, source.chunk_id
                        )
            checks, more = recheck(
                clean_text(request.answer),
                cited,
                pipeline.remembered_neighbour_text(),
                stop.is_set,
            )
            return states, checks, more

        try:
            states, checks, more = await run_in_threadpool(check)
        except VerifyAbandoned:
            raise HTTPException(status_code=499, detail="The client left.") from None
        finally:
            watcher.cancel()
            release()
        sentences = [_sentence_response(check) for check in checks]
        return RecheckResponse(
            sources=states,
            sentences=sentences,
            # Sentences past the checked ones are unknown: the answer isn't said to hold.
            still_holds=not more
            and all(s.state != "deleted" for s in states)
            and all(s.status not in ("unsupported", "numbers_differ") for s in sentences)
            # An answer in another language than its passages holds while they are what
            # they were; once one changed, its sentences can't be held against it.
            and not (
                any(s.state != "unchanged" for s in states)
                and any(s.status == "other_language" for s in sentences)
            ),
            more=more,
        )

    # The same hybrid search, RRF (k=60) and cross-encoder rerank a question uses
    # (RagPipeline.retrieve, which the eval harness also scores), so "find in my
    # documents" works even when the LLM is down. Read key allowed, like asking. It
    # takes a question slot: the rerank is the stage that bounds memory.
    @app.post(
        "/search",
        response_model=SearchResponse,
        dependencies=[Depends(require_api_key)],
        responses={404: {"description": "No passage has the like_chunk_id given."}},
    )
    def search(
        request: SearchRequest,
        pipeline: RagPipelineDep,
        slots: QuestionSlotsDep,
        spanner: WorkspaceSpannerDep,
    ) -> SearchResponse:
        # Workspaces are checked before the slot is taken: a refused name costs no search
        # (and no follow-up rewrite, which is an LLM call).
        spanned = spanner(request.workspaces) if request.workspaces else None
        release = question_slot(slots, count_metric=False)
        try:
            searched_as = None
            if request.history and request.like_chunk_id is None:
                # A follow-up: rewritten with its conversation, as an answer's retrieval
                # is. Inside the slot: the rewrite waits for the LLM like an answer does.
                rewritten = pipeline.retrieval_query(
                    request.query, history_messages(request.history)
                )
                if rewritten != request.query.strip():
                    searched_as = rewritten
            if spanned is not None:
                across = request.model_copy(update={"query": searched_as or request.query})
                return _search_across(
                    across, pipeline, spanned, request.query if searched_as else None
                ).model_copy(update={"searched_as": searched_as})
            overrides = AnswerOverrides(rerank_top_k=request.rerank_top_k)
            if request.like_chunk_id is not None:
                similar = pipeline.retrieve_similar(
                    request.like_chunk_id,
                    overrides,
                    filenames=request.filenames,
                    tags=request.tags,
                    narrow=passage_narrowing(request),
                )
                if similar is None:
                    raise HTTPException(
                        status_code=404, detail=f"No passage with id '{request.like_chunk_id}'."
                    )
                phase = similar
            else:
                phase = pipeline.retrieve(
                    searched_as or request.query,
                    overrides,
                    filenames=request.filenames,
                    tags=request.tags,
                    for_generation=False,
                    narrow=passage_narrowing(request),
                    also_search=request.query if searched_as else None,
                    explain=request.explain,
                )
        finally:
            release()
        # Highlighted as it was searched: retrieval cleans the query first (ligatures,
        # soft hyphens), so the raw one found the passage but marked nothing in it. A
        # passage search has no query words to mark.
        query_text = (
            clean_text(searched_as or request.query) if request.like_chunk_id is None else ""
        )
        explanation = None
        if request.explain and (request.expect_chunk_id or request.expect_filename):
            found = explain(
                phase,
                pipeline.effective_settings(overrides),
                chunk_id=request.expect_chunk_id,
                filename=request.expect_filename,
                narrowed=bool(request.filenames or request.tags)
                or passage_narrowing(request) is not None,
            )
            explanation = SearchExplanationResponse(**dataclasses.asdict(found))
        ranks = phase.leg_ranks if request.explain else {}
        chunks = list(phase.context_chunks)
        if request.order == "answer":
            # As _select_passages orders an answer's passages, with its past-question
            # guard: "the 2019 fee" keeps the archived schedule first.
            ordering = without_recency_for_the_past(
                pipeline.effective_settings(overrides), searched_as or request.query
            )
            chunks = recency_ordered(
                chunks,
                float(ordering.recency_boost_weight),
                float(ordering.archived_document_penalty),
            )
        return SearchResponse(
            results=[
                SearchResultResponse(
                    rank=rank,
                    filename=chunk.filename,
                    page=chunk.page,
                    section=chunk.section,
                    chunk_id=chunk.chunk_id,
                    chunk_ordinal=chunk.chunk_ordinal,
                    text=chunk.text,
                    retrieval_score=chunk.retrieval_score,
                    rerank_score=chunk.rerank_score,
                    page_end=chunk.page_end,
                    dense_rank=ranks.get(chunk.point_id, [None, None])[0],
                    sparse_rank=ranks.get(chunk.point_id, [None, None])[1],
                    spans=[
                        CitationSpanResponse(start=span.start, end=span.end, quote=span.quote)
                        for span in query_spans(query_text, chunk.text, chunk.section)
                    ],
                )
                for rank, chunk in enumerate(chunks, start=1)
            ],
            timings=SearchTimingsResponse(
                embed_ms=phase.embed_ms, search_ms=phase.search_ms, rerank_ms=phase.rerank_ms
            ),
            weak_matches=phase.below_min_score,
            explanation=explanation,
            searched_as=searched_as,
        )

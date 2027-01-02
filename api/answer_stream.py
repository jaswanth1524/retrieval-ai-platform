"""The streamed answer (``POST /questions/stream``) and continuing a cut-off one: the
top layer of ``RagPipeline``, over ``api/pipeline_core.py``.
"""

from __future__ import annotations

import itertools
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import replace

from api.answer_cache import CachedAnswer
from api.answer_events import (
    DoneEvent,
    StageEvent,
    StreamEvent,
)
from api.answer_run import (
    AnswerOverrides,
    AnswerRun,
    RetrievalPhase,
    _citation_dict,
    _cited_chunks,
    _int_or_none,
    _picked_left_out,
    _reply_known,
    _Streamed,
    _top_rerank_score,
    filter_from_record,
    replay_cached,
    status_of,
    timings_dict,
    trace_status,
    usage_dict,
    with_rows,
)
from api.audit import actor_name
from api.calculation import Calculation
from api.citations import (
    normalize_citation_markers,
)
from api.context_expansion import expand_with_neighbors
from api.continuation import (
    ContinuePlan,
    ContinueRefused,
    base_prompt,
    continuation_messages,
    continue_text,
    continued_from_own_words,
    put_marker_back,
    split_marker_at_cut,
)
from api.errors import public_error_message
from api.generation import (
    ChatGenerator,
    ChatMessage,
    GenerationError,
    StageTimings,
    answer_messages,
    finish_answer,
    generate_followups,
    insufficient_context_answer,
    source_citations,
    will_call_llm_for_citations,
)
from api.llm import (
    GenerationSlot,
    answer_cost_usd,
    begin_usage,
    expected_prefill_ms,
    fallback_model_used,
    note_degraded,
    reset_finish_reason,
    someone_is_waiting,
    stopped_at_token_limit,
    usage_totals,
    was_prompt_cut,
)
from api.pipeline_core import PipelineCore, _is_split
from api.prompting import (
    FittedPrompt,
    estimate_prompt_tokens,
    might_be_compound,
)
from api.repository import VectorRepository
from api.request_id import current_request_id
from api.reranking import (
    RegisterRowText,
    RerankedChunk,
)
from api.run_coordination import QuestionAbandoned, cached_run, follow_only, wait_for_model
from api.settings import AppSettings
from api.tracing import (
    QueryTrace,
)
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)


class StreamingAnswers(PipelineCore):
    """The streamed answer and its continuation (see ``RagPipeline``)."""

    def answer_stream(
        self,
        question: str,
        overrides: AnswerOverrides | None = None,
        filenames: Sequence[str] | None = None,
        history: Sequence[ChatMessage] | None = None,
        *,
        tags: Sequence[str] | None = None,
        use_cache: bool = True,
        should_stop: Callable[[], bool] | None = None,
        cached: CachedAnswer | None = None,
        follow: threading.Event | None = None,
        claimed: threading.Event | None = None,
        take_slot: Callable[[], bool] | None = None,
    ) -> Iterator[StreamEvent]:
        """``_answer_stream_uncached``, replayed from the answer cache on a hit
        (``cached``: the hit already looked up, replayed as it is).

        ``should_stop`` (the client has gone) is polled between stages, so an
        abandoned question stops before the rerank or the LLM call instead of
        finishing work nobody will read.
        """

        started = time.monotonic()
        # A batch asks one pipeline many questions: a cached answer's self-check must
        # not read the previous question's prompt passages.
        self._remember_prompt_passages(())

        def replay(hit: CachedAnswer) -> Iterator[StreamEvent]:
            return replay_cached(
                hit,
                started,
                top_rerank_score=hit.top_rerank_score,
                # In the cache key: the bar it was answered under is today's.
                rerank_min_score=float(self._settings.rerank_min_score),
                weak_matches=hit.weak_matches,
            )

        if cached is not None:
            self._log_hit(cached, question, "stream", filenames, tags, overrides)
            yield from replay(cached)
            return
        key = self._cache_key(question, overrides, filenames, tags, history)
        if follow is not None and key is not None and self._answer_cache is not None:
            # Admitted without a slot to wait for the identical run: its answer; when it
            # left none, a slot of this request's own to run it, or the error frame of a
            # full server (NoSlotForRun: the 200 is already sent).
            followed = yield from follow_only(
                self._answer_cache, key, follow, should_stop, take_slot
            )
            if followed is None:
                return
            if isinstance(followed, CachedAnswer):
                self._log_hit(followed, question, "stream", filenames, tags, overrides)
                yield from replay(followed)
                return
            # This request leads the run now (it claimed it and took a slot).
            claimed = followed
        yield from cached_run(
            self._answer_cache,
            key,
            use_cache=use_cache,
            should_stop=should_stop,
            replay=replay,
            run=lambda: self._answer_stream_uncached(
                question, overrides, filenames, history, tags, should_stop, use_memo=use_cache
            ),
            # A cut-off answer isn't kept: asked again, it may come out whole.
            # Nor one whose prompt the provider cut short (its grounding rules gone).
            keep=lambda done: not done.get("truncated") and not done.get("prompt_cut"),
            on_hit=lambda hit: self._log_hit(hit, question, "stream", filenames, tags, overrides),
            claimed=claimed,
        )

    def continuable(
        self,
        trace_id: str,
        trace: QueryTrace | None,
        settings: AppSettings,
        owner: str | None = None,
    ) -> ContinuePlan:
        """What continuing the cut-off answer of trace ``trace_id`` (``trace``, as the
        trace store has it) needs: its prompt, its answer so far and its passages in
        source order. ``ContinueRefused`` (with the HTTP status to give) when it can't
        be continued — checked before the question slot and the 200. ``owner``: only
        a trace that key asked for (a read key's), as ``GET /traces/{id}`` shows it."""

        if self._trace_store is None:
            raise ContinueRefused(
                404, "Traces are off (TRACE_ENABLED), so answers can't be continued."
            )
        if (
            trace is None
            or trace.workspace != workspace_of(settings)
            or (owner is not None and trace.key_name != owner)
        ):
            raise ContinueRefused(404, f"No trace found with id '{trace_id}'.")
        if trace.kind != "question":
            # A summary's trace holds no passages to check citations against.
            raise ContinueRefused(409, "Only a question's answer can be continued.")
        # Cut off at the output limit, or stopped (or broken off) part-way: either way an
        # answer begun from a prompt the trace kept.
        if trace.spans:
            raise ContinueRefused(
                409, "An answer across workspaces can't be continued; ask it again."
            )
        cut_short = trace.truncated or trace.status == "error"
        if not cut_short or not trace.answer or not trace.prompt_messages:
            raise ContinueRefused(409, "That answer wasn't cut off; there is nothing to continue.")
        prompt_sources = sorted(
            (c for c in trace.candidates if c.source_number is not None),
            key=lambda c: c.source_number or 0,
        )
        # One read for every passage, whichever documents they are in (it was one
        # scroll per document).
        payloads = self._repository.passages_by_chunk_id(
            settings, [candidate.chunk_id for candidate in prompt_sources]
        )
        chunks: list[RerankedChunk] = []
        for candidate in prompt_sources:
            found = payloads.get((candidate.filename, candidate.chunk_id))
            if found is None:
                # Numbered sources the answer cites by number: one gone shifts them all.
                raise ContinueRefused(
                    409,
                    "A passage that answer was written from has changed or been deleted "
                    "since; ask the question again instead.",
                )
            chunks.append(
                RerankedChunk(
                    point_id=candidate.point_id,
                    filename=candidate.filename,
                    page=candidate.page,
                    section=candidate.section,
                    chunk_id=candidate.chunk_id,
                    text=str(found.get("text", "")),
                    retrieval_score=candidate.retrieval_score,
                    rerank_score=candidate.rerank_score or 0.0,
                    page_end=_int_or_none(found.get("page_end")),
                    chunk_ordinal=_int_or_none(found.get("chunk_ordinal")),
                    calculation=(
                        Calculation.from_dict(candidate.calculation)
                        if candidate.calculation
                        else None
                    ),
                    register_row=(
                        RegisterRowText(**candidate.register_row)
                        if candidate.register_row
                        else None
                    ),
                )
            )
        return ContinuePlan(trace, _with_neighbour_text(chunks, trace, self._repository, settings))

    def continue_stream(
        self,
        plan: ContinuePlan,
        settings: AppSettings,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[StreamEvent]:
        """The rest of a cut-off answer: the model is shown its prompt and its answer so
        far, asked to go on, and the two are joined. Citations and spans are worked out
        again over the whole answer (the sources are the same, in the same order). A new
        trace is stored; nothing is cached."""

        trace = plan.trace
        assert trace.answer is not None and trace.prompt_messages is not None
        # As a new answer's stream does: the self-check holds the answer to what its
        # prompt held, not to neighbours the question left out.
        self._remember_prompt_passages(plan.chunks)
        started = time.monotonic()
        config = trace.config
        if config is not None:
            settings = settings.model_copy(
                update={
                    "llm_provider": config.llm_provider,
                    "llm_temperature": config.llm_temperature,
                }
            )
        begin_usage()
        base = base_prompt(trace.prompt_messages)
        so_far, marker = (
            split_marker_at_cut(trace.answer) if trace.citation_backfilled else (trace.answer, "")
        )
        messages = continuation_messages(base, so_far, settings)
        all_sources = source_citations(plan.chunks)
        new_trace_id = str(uuid.uuid4())
        yield {
            "type": "sources",
            "sources": [_citation_dict(source) for source in all_sources],
            "trace_id": new_trace_id,
        }
        try:
            slot = yield from wait_for_model(settings, should_stop)
        except QuestionAbandoned:
            return  # the client left while waiting for the model: nothing was generated
        if should_stop is not None and should_stop():
            slot.release()
            return
        parts: list[str] = []
        finished = False
        streamed_all = False
        before = normalize_citation_markers(so_far or "")
        try:
            yield {
                "type": "stage",
                "stage": "reading",
                "prompt_tokens": estimate_prompt_tokens(messages),
            }
            generate_start = time.monotonic()
            reset_finish_reason()
            for delta in self._generator.stream(messages, settings):
                parts.append(delta)
                yield {"type": "delta", "text": delta}
            streamed_all = True
            generate_ms = (time.monotonic() - generate_start) * 1000
            # Nothing came: the answer is still cut off where it was, whatever the
            # empty reply's own finish reason says.
            answer, added = continue_text(
                before,
                normalize_citation_markers("".join(parts)),
                prefilled=continued_from_own_words(messages),
                check_restart=True,
            )
            answer = put_marker_back(before, answer, marker)
            # Nothing new: empty (a reasoning model's budget spent thinking) or only
            # what the answer already says (gpt-4o-mini at a small LLM_MAX_TOKENS sent
            # its cut-off words again, twice). Asking again would most likely do the
            # same, so the client is told and stops offering Continue.
            nothing_added = not added.strip()
            # Nothing new: the answer is still cut off where it was, whatever the reply's
            # own finish reason says (a repeat that ends in "stop" finishes nothing).
            cut_off = stopped_at_token_limit() or nothing_added
            outcome, cited = finish_answer(
                base,
                answer,
                plan.chunks,
                self._generator,
                settings,
                weak_matches=trace.weak_matches,
                question=self._prompt_question(trace.question, trace.condensed_question),
            )
            # Read before that: a citation retry is a call of its own, with its own
            # finish, which counts only when its answer is the one kept.
            truncated = stopped_at_token_limit() if outcome.retry_used else cut_off
            finished = True
        except Exception as exc:
            self._store_continue_error(
                trace,
                settings,
                new_trace_id,
                messages,
                parts,
                public_error_message(exc),
                before=before,
                marker=marker,
                cut_off=not streamed_all or stopped_at_token_limit(),
            )
            finished = True
            raise
        finally:
            slot.release()
            if not finished:
                # The client left mid-stream (GeneratorExit): recorded as the stream's
                # own early end is, with what came so far.
                self._store_continue_error(
                    trace,
                    settings,
                    new_trace_id,
                    messages,
                    parts,
                    "Stream closed before completion.",
                    before=before,
                    marker=marker,
                    cut_off=not streamed_all or stopped_at_token_limit(),
                )
        status = status_of(outcome.answer, cited, plan.chunks)
        usage = usage_totals()
        cited_numbers = {source.source_number for source in cited}
        timings = StageTimings(
            embed_ms=0.0,
            search_ms=0.0,
            rerank_ms=0.0,
            generate_ms=generate_ms,
            total_ms=(time.monotonic() - started) * 1000,
        )
        if self._trace_store is not None:
            self._trace_store.add(
                replace(
                    trace,
                    trace_id=new_trace_id,
                    created_at=time.time(),
                    request_id=current_request_id(),
                    mode="stream",
                    continues=trace.trace_id,
                    # Whoever continued it: the parent's asker may be another key.
                    key_name=actor_name(),
                    candidates=[
                        replace(c, cited=c.source_number in cited_numbers) for c in trace.candidates
                    ],
                    prompt_messages=messages,
                    answer=outcome.answer,
                    cited_source_numbers=sorted(cited_numbers),
                    timings=timings_dict(timings),
                    status=trace_status(status),
                    answer_status=status,
                    truncated=truncated,
                    citation_retry_used=outcome.retry_used,
                    citation_backfilled=outcome.backfilled,
                    unsupported_claims=outcome.unsupported_claims,
                    unsupported_numbers=outcome.unsupported_numbers,
                    prompt_cached=False,
                    prompt_cut=was_prompt_cut(),
                    fallback_model=fallback_model_used(),
                    usage=usage,
                    cost_usd=answer_cost_usd(settings, usage),
                    error=None,
                )
            )
        done: DoneEvent = {
            "type": "done",
            "answer": outcome.answer,
            "sources": [_citation_dict(source) for source in cited],
            "timings": timings_dict(timings),
            "trace_id": new_trace_id,
            "answer_status": status,
            "top_rerank_score": max(
                (c.rerank_score for c in trace.candidates if c.rerank_score is not None),
                default=None,
            ),
            "rerank_min_score": float(settings.rerank_min_score),
            "weak_matches": trace.weak_matches,
            "truncated": truncated,
            "nothing_added": nothing_added,
            "citation_backfilled": outcome.backfilled,
            "unsupported_claims": outcome.unsupported_claims,
            "unsupported_numbers": outcome.unsupported_numbers,
            "prompt_cut": was_prompt_cut(),
            "usage": usage_dict(usage, answer_cost_usd(settings, usage)),
        }
        if trace.register_use is not None:
            done["register_use"] = trace.register_use
        yield done

    def _store_continue_error(
        self,
        trace: QueryTrace,
        settings: AppSettings,
        trace_id: str,
        messages: list[ChatMessage],
        parts: list[str],
        error: str,
        *,
        before: str,
        marker: str,
        cut_off: bool,
    ) -> None:
        """Record a Continue that failed or was left part way, as an answer's stream
        is: under the id its sources frame gave, with the answer as far as it got. Only
        an answer still cut off keeps its prompt, to be continued again (one the model
        finished, then a later step failed, has nothing to continue). Nothing of the
        parent's outcome is carried over: its citations, checks, timings and usage are
        its own. ``before`` and ``marker``: the parent's words and the citation added
        where they were cut (``split_marker_at_cut``)."""

        if self._trace_store is None:
            return
        answer, _ = continue_text(
            before,
            normalize_citation_markers("".join(parts)),
            prefilled=continued_from_own_words(messages),
            check_restart=True,
        )
        answer = put_marker_back(before, answer, marker)
        usage = usage_totals()
        self._trace_store.add(
            replace(
                trace,
                trace_id=trace_id,
                created_at=time.time(),
                request_id=current_request_id(),
                mode="stream",
                continues=trace.trace_id,
                key_name=actor_name(),
                candidates=[replace(c, cited=False) for c in trace.candidates],
                prompt_messages=messages if cut_off else None,
                answer=answer,
                cited_source_numbers=[],
                timings=None,
                status="error",
                answer_status=None,
                truncated=cut_off,
                citation_retry_used=False,
                # Still at the cut: the next Continue takes it off again.
                citation_backfilled=bool(marker) and answer.endswith(marker),
                unsupported_claims=0,
                unsupported_numbers=0,
                prompt_cached=False,
                prompt_cut=False,
                fallback_model=fallback_model_used(),
                usage=usage,
                cost_usd=answer_cost_usd(settings, usage),
                error=error,
            )
        )

    def _answer_stream_uncached(
        self,
        question: str,
        overrides: AnswerOverrides | None = None,
        filenames: Sequence[str] | None = None,
        history: Sequence[ChatMessage] | None = None,
        tags: Sequence[str] | None = None,
        should_stop: Callable[[], bool] | None = None,
        *,
        use_memo: bool = True,
    ) -> Generator[StreamEvent]:
        """Stream a grounded answer as SSE-ready events: sources, deltas, then done.

        Sources are emitted immediately after rerank (before the LLM call starts) so
        the UI can render citations while the answer is still generating. ``done``
        carries the final answer, the citation-filtered source list, and timings.
        ``history``, when given, drives the same condense step as ``answer``.

        In three steps — ``_stream_retrieve`` (condense, expansion, retrieval),
        ``_stream_generate`` (the streamed answer), ``_stream_finish`` (citations, the
        trace, ``done``, follow-ups) — sharing one ``AnswerRun``. Only this method
        records a trace for an error or an early end, and releases the model slot.
        """

        run = self._start_run(question, overrides, filenames, tags, "stream")
        run.use_memo = use_memo
        try:
            # Everything this answer calls the LLM for, from the condense on (the
            # follow-ups come after `done` and aren't in its usage).
            begin_usage()
            retrieved = yield from self._stream_retrieve(run, history, should_stop)
            settings, phase, condense_ms, prompt_question, fitted = retrieved
            if not fitted.context_chunks:
                yield from self._stream_no_context(run, settings, phase, condense_ms)
                return
            generated = yield from self._stream_generate(
                run, settings, phase, prompt_question, fitted, should_stop
            )
            if generated is None:
                return  # the finally below records the trace as closed early
            run.answer_complete = not stopped_at_token_limit()
            yield from self._stream_finish(
                run,
                settings,
                phase,
                prompt_question,
                fitted,
                condense_ms,
                generated,
                should_stop,
            )
        except QuestionAbandoned:
            return  # the finally below records the trace as closed early
        except Exception as exc:
            if not run.finalized:
                self._store_error_trace(run, public_error_message(exc))
                run.finalized = True
            raise
        finally:
            if not run.finalized:
                # Reached via GeneratorExit (the client disconnected, or the generator
                # was otherwise closed mid-stream without completing or raising an
                # `Exception`) — `finally` re-raises it automatically once this block
                # returns, so no explicit `raise` is needed here — or via an early
                # return once `should_stop` reported the client gone.
                self._store_error_trace(run, "Stream closed before completion.")
                run.finalized = True
            if run.slot is not None:
                run.slot.release()

    def _stream_retrieve(
        self,
        run: AnswerRun,
        history: Sequence[ChatMessage] | None,
        should_stop: Callable[[], bool] | None,
    ) -> Generator[StreamEvent, None, tuple[AppSettings, RetrievalPhase, float, str, FittedPrompt]]:
        """Settings, history, the condense call, opt-in query expansion and retrieval,
        with their stage frames; what the answer is written from."""

        effective_settings = run.settings = self._effective_settings(run.overrides)
        run.history = self._truncate_history(history, effective_settings)
        # Announced before the call, and only when it will actually happen — an
        # unconditional frame would report a stage that never ran for the majority of
        # questions, which is worse than no frame. The rewrite is an LLM call: it waits
        # its turn at a local model like the answer does (announced, and given up if
        # the reader leaves), and gives the place back for retrieval.
        condense_slot: GenerationSlot | None = None
        try:
            if self._will_condense(run.question, run.history, effective_settings, run.use_memo):
                condense_slot = yield from wait_for_model(effective_settings, should_stop)
                yield {"type": "stage", "stage": "condensing"}
            retrieval_query, condense_ms, run.condensed_question, run.condense_note = (
                self._condense_query(run.question, run.history, effective_settings, run.use_memo)
            )
        finally:
            if condense_slot is not None:
                condense_slot.release()
        # A compound question's parts (QUERY_DECOMPOSITION_ENABLED): an LLM call that
        # waits its turn at a local model like the condense call, and gives the place
        # back for retrieval.
        decomposition: tuple[list[str], float] | None = None
        searching_announced = False
        if (
            effective_settings.query_decomposition_enabled
            and might_be_compound(retrieval_query)
            and not (run.narrow is not None and run.narrow.chunk_ids)
        ):
            decompose_slot = yield from wait_for_model(effective_settings, should_stop)
            try:
                searching_announced = True
                yield {"type": "stage", "stage": "searching"}
                decomposition = self._decomposition(retrieval_query, effective_settings)
            finally:
                decompose_slot.release()
        # Query expansion (opt-in) is an LLM call too. A split question is searched
        # part by part, without it.
        expansion: tuple[list[str], float] | None = None
        if (
            effective_settings.query_expansion_enabled
            and retrieval_query.strip()
            and not _is_split(decomposition)
        ):
            expansion_slot = yield from wait_for_model(effective_settings, should_stop)
            try:
                if not searching_announced:
                    searching_announced = True
                    yield {"type": "stage", "stage": "searching"}
                expansion = self._expand_query(retrieval_query, effective_settings)
            finally:
                expansion_slot.release()
        if not searching_announced:
            yield {"type": "stage", "stage": "searching"}
        phase = self._retrieve_for_answer(
            retrieval_query,
            effective_settings,
            run.overrides,
            run.filenames,
            run.tags,
            should_stop,
            narrow=run.narrow,
            also_search=run.question if run.condensed_question else None,
            expansion=expansion,
            parts=decomposition,
        )
        yield from self._with_calculation(run, effective_settings, phase, should_stop)
        yield from self._with_register(run, effective_settings, should_stop)
        phase = with_rows(phase, run.register, effective_settings)
        prompt_question, fitted = self._fit_prompt(run, effective_settings, phase)
        return effective_settings, phase, condense_ms, prompt_question, fitted

    def _stream_no_context(
        self, run: AnswerRun, settings: AppSettings, phase: RetrievalPhase, condense_ms: float
    ) -> Iterator[StreamEvent]:
        """Nothing to answer from: the canned answer, with no LLM call."""

        yield {"type": "sources", "sources": [], "trace_id": run.trace_id}
        timings = self._phase_timings(phase, total_start=run.started, condense_ms=condense_ms)
        # The condense and query-expansion calls were still made.
        usage = usage_totals()
        status = self._scoped_status("no_context", run, settings)
        self._store_finished_trace(
            run,
            settings,
            phase,
            status="insufficient_context",
            selected=[],
            prompt_messages=None,
            answer=insufficient_context_answer(settings),
            cited_source_numbers=[],
            timings=timings,
            usage=usage,
            answer_status=status,
        )
        run.finalized = True
        done: DoneEvent = {
            "type": "done",
            "answer": insufficient_context_answer(settings),
            "sources": [],
            "timings": timings_dict(timings),
            "trace_id": run.trace_id,
            "answer_status": status,
            "top_rerank_score": _top_rerank_score(phase),
            "rerank_min_score": float(settings.rerank_min_score),
            "weak_matches": phase.below_min_score,
            "passages_left_out": _picked_left_out(run.narrow, []),
            "usage": usage_dict(usage, answer_cost_usd(settings, usage)),
        }
        # As on an answered question (and the sync route): what the follow-up was
        # searched as, so "nothing found" can be checked against the rewrite.
        if (said := run.register_use) is not None:
            done["register_use"] = said.as_dict()
        if run.condensed_question:
            done["retrieval_query"] = run.condensed_question
        yield done

    def _stream_generate(
        self,
        run: AnswerRun,
        settings: AppSettings,
        phase: RetrievalPhase,
        prompt_question: str,
        fitted: FittedPrompt,
        should_stop: Callable[[], bool] | None,
    ) -> Generator[StreamEvent, None, _Streamed | None]:
        """The sources frame, the wait for the model, and the streamed answer; None when
        the reader left before generation."""

        selected = fitted.context_chunks
        self._remember_prompt_passages(selected)
        all_sources = source_citations(selected)
        yield {
            "type": "sources",
            "sources": [_citation_dict(source) for source in all_sources],
            "trace_id": run.trace_id,
        }
        messages = answer_messages(
            prompt_question,
            selected,
            fitted.history or None,
            settings,
            weak_matches=phase.below_min_score,
        )
        run.prompt_messages = list(messages)
        if should_stop is not None and should_stop():
            return None
        generator = self._answer_generator(run, settings)
        # An answer the prompt cache holds needs neither the model nor a wait for it.
        if not _reply_known(generator, messages, settings):
            # Held until the answer, its citation retry and follow-ups are done, so
            # another question's call can't slip in between them; released by the
            # caller. Waiting inside Ollama ran this request's timeout; waiting here
            # doesn't.
            run.slot = yield from wait_for_model(settings, should_stop)
            reading: StageEvent = {
                "type": "stage",
                "stage": "reading",
                "prompt_tokens": estimate_prompt_tokens(messages),
            }
            eta_ms = expected_prefill_ms(messages, settings)
            if eta_ms is not None:
                reading["eta_ms"] = round(eta_ms)
            yield reading
        generate_start = time.monotonic()
        first_token_ms = 0.0
        reset_finish_reason()
        for delta in generator.stream(messages, settings):
            if not run.parts:
                first_token_ms = (time.monotonic() - run.started) * 1000
            run.parts.append(delta)
            yield {"type": "delta", "text": delta}
        yield from self._auto_continue(run, settings, generator, messages, should_stop)
        generate_ms = (time.monotonic() - generate_start) * 1000
        answer = "".join(run.parts).strip()
        if not answer:
            raise GenerationError("Generation provider returned an empty answer.")
        return _Streamed(messages, all_sources, answer, generate_ms, first_token_ms)

    def _auto_continue(
        self,
        run: AnswerRun,
        settings: AppSettings,
        generator: ChatGenerator,
        messages: Sequence[ChatMessage],
        should_stop: Callable[[], bool] | None,
    ) -> Iterator[StreamEvent]:
        """AUTO_CONTINUE_MAX: an answer cut off at the output limit is continued in the
        same stream, as a Continue would, up to that many times. A provider that takes a
        prefill streams the rest live; one asked in words is read whole first, so a
        restart from the top can be dropped before anything is sent."""

        for _ in range(int(settings.auto_continue_max)):
            if not run.parts or not stopped_at_token_limit():
                return
            if should_stop is not None and should_stop():
                return
            so_far = "".join(run.parts)
            follow = continuation_messages(messages, so_far, settings)
            yield {"type": "stage", "stage": "continuing"}
            reset_finish_reason()
            stream = iter(generator.stream(follow, settings))
            # Which of the two it is shows once the reply has begun (a fallback may answer).
            begun = list(itertools.islice(stream, 1))
            if continued_from_own_words(follow):
                first = True
                added = False
                for delta in itertools.chain(begun, stream):
                    if first and so_far[-1:].isspace():
                        # The prefill was sent without its trailing space; the model
                        # writes its own (join_continuation's rule).
                        delta = delta.lstrip()
                    first = False
                    if delta:
                        added = True
                        run.parts.append(delta)
                        yield {"type": "delta", "text": delta}
                if not added:
                    # Nothing came: the answer is still cut off where it was (the
                    # empty reply's own "stop" said it was whole, and it was cached).
                    reset_finish_reason("length")
                    return
                continue
            so_far = normalize_citation_markers(so_far)
            reply: list[str] = []
            try:
                for delta in itertools.chain(begun, stream):
                    reply.append(delta)
                    if should_stop is not None and should_stop():
                        # Read whole before anything is sent, so a reader who left
                        # would otherwise hold the model for one more full reply. The
                        # answer is still cut off where it was (the reset above
                        # cleared that).
                        reset_finish_reason("length")
                        return
            finally:
                close = getattr(stream, "close", None)
                if close is not None:
                    close()
            joined, more = continue_text(
                so_far, normalize_citation_markers("".join(reply)), prefilled=False
            )
            if not more.strip():
                reset_finish_reason("length")
                return
            if joined.startswith(so_far):
                addition = joined[len(so_far) :]
                run.parts.append(addition)
            else:
                # A marker cut part way was dropped: the answer is what was joined. Only
                # the new text is streamed; ``done`` replaces what the reader was shown.
                addition = joined[len(os.path.commonprefix([so_far, joined])) :]
                run.parts[:] = [joined]
            yield {"type": "delta", "text": addition}

    def _stream_finish(
        self,
        run: AnswerRun,
        settings: AppSettings,
        phase: RetrievalPhase,
        prompt_question: str,
        fitted: FittedPrompt,
        condense_ms: float,
        generated: _Streamed,
        should_stop: Callable[[], bool] | None,
    ) -> Iterator[StreamEvent]:
        """Citations (retry or backfill), the trace, ``done``, then any follow-ups."""

        selected = fitted.context_chunks
        # Streaming can't retry before the deltas already sent, and buffering would
        # destroy the streaming UX for the common case. Instead, if the streamed answer
        # carries no citations, run one non-streaming retry and swap the corrected
        # answer/sources into the `done` event — the frontend replaces the streamed
        # content with `done.answer`, so it snaps to the cited version.
        # finalize_citations is the same helper generate_grounded_answer (sync path)
        # uses, so the retry-trigger condition can't drift between response modes.
        # The retry is a whole unstreamed generation after the last delta; without
        # this frame the UI sits on its streaming label with nothing moving.
        if will_call_llm_for_citations(
            generated.answer,
            generated.sources,
            settings,
            weak_matches=phase.below_min_score,
            context_chunks=selected,
        ):
            yield {"type": "stage", "stage": "verifying_citations"}
        # Spans only now: the sources frame went out before there was an answer.
        outcome, cited = finish_answer(
            generated.messages,
            generated.answer,
            selected,
            run.generator or self._generator,
            settings,
            weak_matches=phase.below_min_score,
            question=prompt_question,
        )
        answer = outcome.answer
        # The last call made the answer: the citation retry's when it fired.
        truncated = stopped_at_token_limit()
        usage = usage_totals()
        timings = self._phase_timings(
            phase,
            total_start=run.started,
            condense_ms=condense_ms,
            generate_ms=generated.generate_ms,
            citation_retry_ms=outcome.retry_ms,
            first_token_ms=generated.first_token_ms,
        )
        status = status_of(answer, cited, selected)
        self._store_finished_trace(
            run,
            settings,
            phase,
            status=trace_status(status),
            selected=selected,
            context_budget_dropped_ids=fitted.dropped_point_ids,
            # outcome.prompt_messages, not the `messages` that were streamed: when the
            # citation retry fired, the streamed answer was replaced by the retry's, and
            # the retry's continuation is what produced the text stored just below.
            prompt_messages=list(outcome.prompt_messages),
            answer=answer,
            cited_source_numbers=[source.source_number for source in cited],
            timings=timings,
            citation_retry_used=outcome.retry_used,
            citation_backfilled=outcome.backfilled,
            unsupported_claims=outcome.unsupported_claims,
            unsupported_numbers=outcome.unsupported_numbers,
            prompt_cached=self._prompt_cached(run),
            prompt_cut=was_prompt_cut(),
            usage=usage,
            answer_status=status,
            truncated=truncated,
            dropped_history_messages=fitted.dropped_history_messages,
        )
        run.finalized = True
        done: DoneEvent = {
            "type": "done",
            "answer": answer,
            "sources": [_citation_dict(source) for source in cited],
            "timings": timings_dict(timings),
            "trace_id": run.trace_id,
            "answer_status": status,
            "top_rerank_score": _top_rerank_score(phase),
            "rerank_min_score": float(settings.rerank_min_score),
            "weak_matches": phase.below_min_score,
            "truncated": truncated,
            "citation_backfilled": outcome.backfilled,
            "unsupported_claims": outcome.unsupported_claims,
            "unsupported_numbers": outcome.unsupported_numbers,
            "prompt_cached": self._prompt_cached(run),
            "prompt_cut": was_prompt_cut(),
            "passages_left_out": _picked_left_out(run.narrow, selected),
            "usage": usage_dict(usage, answer_cost_usd(settings, usage)),
        }
        if (said := run.register_use) is not None:
            done["register_use"] = said.as_dict()
        if run.condensed_question:
            done["retrieval_query"] = run.condensed_question
        yield done
        wants_followups = (
            settings.followups_enabled
            and status == "answered"
            and not (should_stop is not None and should_stop())
        )
        if wants_followups and someone_is_waiting(settings):
            # Suggestions give way to a question waiting for the local model. The
            # answer isn't cached then, or it would be replayed without them.
            wants_followups = False
            note_degraded()
        if wants_followups:
            followups = generate_followups(
                run.question.strip(),
                answer,
                _cited_chunks(cited, selected),
                run.generator or self._generator,
                settings,
            )
            if followups:
                yield {"type": "followups", "questions": followups}


def _with_neighbour_text(
    chunks: list[RerankedChunk],
    trace: QueryTrace,
    repository: VectorRepository,
    settings: AppSettings,
) -> list[RerankedChunk]:
    """The passages with the neighbour text the first answer's prompt gave them: the
    citation, number and backfill checks over the continued answer read it, so a number
    the model took from a neighbour isn't flagged as unsupported. Only passages the
    trace marks ``neighbor_expanded`` get it back."""

    expanded_ids = {c.point_id for c in trace.candidates if c.neighbor_expanded}
    if not expanded_ids:
        return chunks
    # Widened within the first answer's narrowing (pages, sections): a neighbour its
    # prompt never had can't back a number.
    config = getattr(trace, "config", None)
    record = config.narrowing if config is not None else None
    try:
        widened = expand_with_neighbors(
            [chunk for chunk in chunks if chunk.point_id in expanded_ids],
            repository,
            settings,
            narrow=filter_from_record(record) if record else None,
        )
    except Exception:  # noqa: BLE001 - the checks then read the passage alone
        logger.warning("Could not read the neighbours of a continued answer.", exc_info=True)
        return chunks
    by_id = {chunk.point_id: chunk for chunk in widened}
    return [
        replace(chunk, expanded_text=by_id[chunk.point_id].expanded_text)
        if chunk.point_id in expanded_ids and chunk.point_id in by_id
        else chunk
        for chunk in chunks
    ]

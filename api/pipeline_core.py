"""``RagPipeline`` below its streaming path: construction, settings, retrieval and
reranking, the condense step, the non-streamed answer, re-runs and similar-passage
search. ``api/answer_stream.py`` adds the stream on top; ``api/pipeline.py`` defines
``RagPipeline`` itself.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Self

from api import glossary, passage_reads
from api.answer_cache import (
    AnswerCache,
    CachedAnswer,
    CacheKey,
    answer_cache_key,
)
from api.answer_events import StreamEvent
from api.answer_run import (
    AnswerOverrides,
    AnswerRun,
    RetrievalPhase,
    _cached_timings,
    _cited_chunks,
    _picked_left_out,
    _recorded_settings,
    _reply_known,
    _top_rerank_score,
    check_rerank_top_k,
    filter_from_record,
    narrowing_record,
    served_query,
    status_of,
    trace_status,
    with_rows,
)
from api.answer_traces import TraceRecording
from api.calculation import Calculation, TableQuery
from api.citations import (
    SourceCitation,
    opens_with_a_refusal,
    strip_citation_markers,
)
from api.context_expansion import (
    _TAG_LOOKUP_EXECUTOR,
    _map_concurrently,
    expand_with_neighbors,
)
from api.continuation import AutoContinuing
from api.conversation_history import (
    CondenseMemo,
    _clip_earlier_answers,
    _condense_skip_reason,
    _from_first_question,
    _with_interpretation,
    _without_unanswered_exchanges,
    condense_memo,
)
from api.documents import DocumentError, contextual_text
from api.embeddings import EmbeddedText
from api.errors import public_error_message
from api.generation import (
    ChatGenerator,
    ChatMessage,
    GenerationConfigError,
    GenerationError,
    GroundedAnswer,
    answer_messages,
    fit_prompt_to_context_window,
    generate_followups,
    generate_grounded_answer,
    generate_query_variants,
)
from api.glossary import ExpandedQuestion, GlossaryEntry
from api.llm import (
    GenerationSlot,
    answer_cost_usd,
    begin_usage,
    note_degraded,
    reset_finish_reason,
    someone_is_waiting,
    stopped_at_token_limit,
    usage_totals,
    was_degraded,
    was_prompt_cut,
)
from api.multi_hop import entity_bridge_query, model_bridge_query
from api.passage_selection import (
    _select_passages,
    recency_ordered,
    without_recency_for_the_past,
)
from api.prompt_cache import CachingGenerator, shared_prompt_cache
from api.prompting import (
    QUESTION_MARKS,
    FittedPrompt,
    condense_question_detailed,
    decompose_question,
    might_be_compound,
)
from api.qdrant_schema import check_dense_dimension
from api.query_log import log_served
from api.question_calculations import asks_for_calculation, plan_calculation
from api.question_registers import (
    answer_from,
    asks_about_several,
    find_passages,
    plan_register,
    tables_in_scope,
)
from api.raw_documents import RawDocumentStore
from api.registers import register_store
from api.repository import LegRanks, PassageFilter, VectorRepository, reciprocal_rank_fusion
from api.request_id import submit_in_context
from api.reranking import (
    RerankedChunk,
    Reranker,
    _sigmoid,
    blended_when_unsure,
    rerank_candidates_detailed,
    within_limit,
)
from api.retrieval import (
    QueryEmbeddingProvider,
    RetrievalConfigError,
    RetrievalError,
    RetrievedChunk,
    embed_query,
    points_to_chunks,
)
from api.retrieval_merge import (
    SharedSearch,
    best_across_workspaces,
    in_workspace,
    merge_leg_ranks,
    merge_parts,
    merge_workspaces,
    take_in_turn,
)
from api.run_coordination import (
    QuestionAbandoned,
    drain,
    follow_only,
    lead_or_join,
    wait_for_model,
)
from api.settings import AppSettings
from api.table_query import (
    MAX_GROUPS_ASKED,
    as_calculation,
    calculate_over,
    describe_over,
    is_spreadsheet,
)
from api.tables_kept import over_tables
from api.tracing import (
    QueryTrace,
    TraceMode,
    TraceSink,
    build_trace_candidates,
)
from api.verify import Widener
from api.workspaces import workspace_of

# Logs as api.pipeline, where this code lived, so existing log filters still match.
logger = logging.getLogger("api.pipeline")


# Bracketed numbers up to this are taken for an earlier answer's citations.
HISTORY_MARKER_MAX = 20


def _calculated(
    chunks: Sequence[RerankedChunk],
    worked_out: tuple[tuple[str | None, str, int], Calculation] | None,
) -> Sequence[RerankedChunk]:
    """``chunks`` with the question's calculation on the best passage of its sheet, or of
    its document when none is from that sheet."""

    if worked_out is None:
        return chunks
    (workspace, filename, page), calculation = worked_out
    same = [
        at
        for at, chunk in enumerate(chunks)
        if (chunk.workspace, chunk.filename) == (workspace, filename)
    ]
    if not same:
        return chunks
    chosen = next((at for at in same if chunks[at].page == page), same[0])
    return [
        replace(chunk, calculation=calculation) if at == chosen else chunk
        for at, chunk in enumerate(chunks)
    ]


def _with_prompt_date(chunk: RerankedChunk) -> RerankedChunk:
    """``chunk`` with its document's month for the source line, when it has a date."""

    if chunk.doc_date is None:
        return chunk
    month = datetime.fromtimestamp(chunk.doc_date, UTC).strftime("%Y-%m")
    return replace(chunk, prompt_date=month)


# The names and figures a first search's passages hold that the question doesn't: a
# capitalised word, or a number, outside a sentence's first word.
_HOP_TERM_RE = re.compile(r"(?<=[^.!?\s]\s)(?:[A-Z][\w'-]+|\d[\d.,:/-]*)")
SECOND_HOP_MAX_TERMS = 8


def second_hop_query(query: str, passages: Sequence[RerankedChunk]) -> str | None:
    """``query`` with the names and figures its best passages hold and it doesn't (the
    person who approved, the form's number), for INSUFFICIENT_CONTEXT_SECOND_HOP's
    second search; None when they hold none."""

    asked = {word.casefold() for word in re.findall(r"\w+", query)}
    terms: list[str] = []
    for passage in passages[:2]:
        for match in _HOP_TERM_RE.finditer(passage.text):
            term = match.group(0).rstrip(".,:/-")
            if term.casefold() not in asked and term not in terms:
                terms.append(term)
    if not terms:
        return None
    return f"{query.strip()} {' '.join(terms[:SECOND_HOP_MAX_TERMS])}"


def _is_split(parts: tuple[list[str], float] | None) -> bool:
    """Whether a decomposition split the question (it is then searched part by part)."""

    return parts is not None and len(parts[0]) >= 2


class PipelineCore(TraceRecording):
    """Everything in ``RagPipeline`` but the streamed answer (see ``RagPipeline``)."""

    def __init__(
        self,
        repository: VectorRepository,
        embedding_provider: QueryEmbeddingProvider,
        reranker: Reranker,
        generator: ChatGenerator,
        settings: AppSettings,
        trace_store: TraceSink | None = None,
        answer_cache: AnswerCache | None = None,
        raw_stores: Callable[[AppSettings], RawDocumentStore | None] | None = None,
    ) -> None:
        self._repository = repository
        # The stored originals of a workspace's settings: what a calculation over a whole
        # sheet reads. None: no calculations.
        self._raw_stores = raw_stores
        # None disables answer caching (ANSWER_CACHE_SIZE=0).
        self._answer_cache = answer_cache
        self._embedding_provider = embedding_provider
        self._reranker = reranker
        self._generator = generator
        self._settings = settings
        # None disables trace capture entirely (the default) — every trace-related
        # call below is skipped rather than merely producing an empty trace, so
        # tracing costs nothing when the operator has turned it off.
        self._trace_store = trace_store

    # An answer across workspaces (``span_workspaces``): each one searched, with the
    # settings it is searched with. Empty: this pipeline's own collection only. A class
    # default (never mutated: ``span_workspaces`` assigns its own).
    _spanned: Sequence[tuple[str, AppSettings]] = ()

    def _remember_prompt_passages(self, selected: Sequence[RerankedChunk]) -> None:
        """The passages this request's answer prompt was given (each with the neighbour
        text it had), for the self-check that runs before ``done`` goes out: it read
        each cited passage and its neighbours back from Qdrant. A pipeline serves one
        request (a batch: one question at a time, reset as each starts)."""

        self._prompt_passages = {(chunk.workspace, chunk.chunk_id): chunk for chunk in selected}

    def prompt_passages(self) -> list[RerankedChunk]:
        """Every passage the last answer's prompt was given; none after a cached one."""

        return list(getattr(self, "_prompt_passages", {}).values())

    def _prompt_passage(self, workspace: str | None, chunk_id: str) -> RerankedChunk | None:
        passages: dict[tuple[str | None, str], RerankedChunk] = getattr(
            self, "_prompt_passages", {}
        )
        return passages.get((workspace, chunk_id))

    def span_workspaces(self, spanned: Sequence[tuple[str, AppSettings]]) -> None:
        """Answer from these workspaces together (names, "" the default, each with its
        settings: its own relevance bar and limits). This pipeline's settings stay the
        answer's (model, format, prompt); its own workspace is searched only if listed."""

        self._spanned = list(spanned)

    def spanned_workspaces(self) -> list[str]:
        return [name for name, _ in self._spanned]

    def _spanned_names(self) -> list[str]:
        # Read by TraceRecording, which sits under this class (the trace's ``spans``).
        return self.spanned_workspaces()

    def _settings_in(self, workspace: str | None) -> AppSettings:
        """The settings a passage of ``workspace`` is read with (its own collection on
        an answer across workspaces), else this pipeline's."""

        if workspace is not None:
            for name, settings in self._spanned:
                if name == workspace:
                    return settings
        return self._settings

    def for_settings(self, settings: AppSettings) -> Self:
        """The same collaborators over other settings (another workspace's), with no
        trace or answer cache: a search across workspaces records nothing."""

        return type(self)(
            self._repository, self._embedding_provider, self._reranker, self._generator, settings
        )

    def effective_settings(self, overrides: AnswerOverrides) -> AppSettings:
        """The settings a question with ``overrides`` runs under (a search's explanation
        names the bar and cuts it was given)."""

        return self._effective_settings(overrides)

    def _effective_settings(self, overrides: AnswerOverrides) -> AppSettings:
        """Fold per-request overrides into a settings copy without mutating the base."""

        settings = self._settings
        check_rerank_top_k(overrides.rerank_top_k, settings)

        update: dict[str, Any] = {
            key: value
            for key, value in {
                "llm_provider": overrides.llm_provider,
                "rerank_top_k": overrides.rerank_top_k,
                "max_context_chunks": overrides.max_context_chunks,
                "llm_temperature": overrides.llm_temperature,
                "answer_format": overrides.answer_format,
                "answer_language": overrides.answer_language,
            }.items()
            if value is not None
        }
        if overrides.passages_only:
            update["context_neighbor_radius"] = 0
        if overrides.strong_matches_only:
            update["rerank_fallback_count"] = 0
        return settings.model_copy(update=update) if update else settings

    def _truncate_history(
        self, history: Sequence[ChatMessage] | None, effective_settings: AppSettings
    ) -> list[ChatMessage]:
        """Keep only the most recent history messages, per server-side config.

        Earlier answers lose their ``[n]`` markers: those numbered the previous turn's
        sources, and this turn's prompt numbers its own from 1 again, so a model
        continuing the conversation could copy a stale ``[2]`` onto an unrelated source.
        An exchange whose answer was "not enough information" is left out (see
        ``_without_unanswered_exchanges``).
        """

        if not history:
            return []
        cap = int(effective_settings.conversation_max_history_messages)
        kept = _without_unanswered_exchanges(list(history)[-cap:] if cap > 0 else [])
        # An odd cap (or a client's odd-length history) could leave an answer first,
        # with its question cut away: the model read an answer to nothing, and
        # Anthropic's API refuses a conversation that doesn't open with the user.
        kept = _from_first_question(kept)
        # The most sources an earlier answer could cite (generously: a workspace or a
        # request may have allowed more): "[2024]" past it is the answer's own text.
        most_sources = max(
            HISTORY_MARKER_MAX,
            int(effective_settings.max_context_chunks),
            int(effective_settings.rerank_top_k),
        )
        return [
            {
                "role": "assistant",
                # A bare "[1]" answer still holds its place, so the turns keep alternating.
                "content": strip_citation_markers(message["content"], most_sources)
                or "(answer omitted)",
            }
            if message["role"] == "assistant"
            else message
            for message in kept
        ]

    def _will_condense(
        self,
        question: str,
        truncated_history: Sequence[ChatMessage],
        effective_settings: AppSettings,
        use_memo: bool = True,
    ) -> bool:
        """Whether ``_condense_query`` will actually make its LLM call.

        Split out purely so ``answer_stream`` can announce the ``condensing`` stage
        *before* the call blocks it, without restating the gate — two copies of this
        condition would drift the first time either side changed.
        """

        return (
            bool(truncated_history)
            and _condense_skip_reason(question, effective_settings) is None
            and self._remembered_rewrite(question, truncated_history, effective_settings, use_memo)
            is None
        )

    @staticmethod
    def _remembered_rewrite(
        question: str,
        truncated_history: Sequence[ChatMessage],
        settings: AppSettings,
        use_memo: bool,
    ) -> str | None:
        if not use_memo or int(settings.condense_cache_size) <= 0:
            return None
        return condense_memo.get(CondenseMemo.key(question, truncated_history, settings))

    def _condense_query(
        self,
        question: str,
        truncated_history: Sequence[ChatMessage],
        effective_settings: AppSettings,
        use_memo: bool = True,
    ) -> tuple[str, float, str | None, str | None]:
        """Rewrite a follow-up into a standalone retrieval query, when history exists.

        ``truncated_history`` is expected to already be capped (see
        ``_truncate_history``) — the same truncated list is what generation sees.
        Returns ``(retrieval_query, condense_ms, condensed_question, note)`` — the third
        element is the trace-visible rewrite, or None when condense was skipped
        (no history, or disabled) or failed/returned nothing usable (falls back to the
        raw question); ``note`` says why for the trace. A condense failure must never
        fail the whole request — retrieval just proceeds on the raw question, exactly
        as it did before this feature.
        """

        if not truncated_history:
            return question, 0.0, None, None
        skip_reason = _condense_skip_reason(question, effective_settings)
        if skip_reason is not None:
            return question, 0.0, None, skip_reason
        # The same call made before: its rewrite, with no LLM call (Regenerate, which
        # passes use_memo=False, asks again — the earlier rewrite may be the problem).
        remembered = self._remembered_rewrite(
            question, truncated_history, effective_settings, use_memo
        )
        if remembered is not None:
            return remembered, 0.0, remembered, "remembered"

        condense_start = time.monotonic()
        try:
            condensed = condense_question_detailed(
                question, truncated_history, self._generator, effective_settings
            )
        except GenerationError as exc:
            logger.warning("Condense step failed, falling back to raw question: %s", exc)
            return question, (time.monotonic() - condense_start) * 1000, None, "failed"
        condense_ms = (time.monotonic() - condense_start) * 1000
        if (
            condensed.text
            and not condensed.text.rstrip().endswith(QUESTION_MARKS)
            and opens_with_a_refusal(condensed.text)
        ):
            # The model answered from the history ("The documents do not contain ...")
            # instead of rewriting; searched for, it matches nothing. A question that
            # merely uses the words ("What if a receipt does not contain a date?") is
            # a rewrite.
            condensed = replace(condensed, text="", note="rejected: not a question")
        if not condensed.text:
            logger.warning(
                "Condense step returned nothing usable (%s), falling back to raw question.",
                condensed.note,
            )
            return question, condense_ms, None, condensed.note
        condense_memo.put(
            CondenseMemo.key(question, truncated_history, effective_settings),
            condensed.text,
            int(effective_settings.condense_cache_size),
        )
        return condensed.text, condense_ms, condensed.text, condensed.note

    def retrieval_query(
        self,
        question: str,
        history: Sequence[ChatMessage] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> str:
        """The query a question is retrieved with: a follow-up rewritten into a
        standalone one, as ``answer`` does (the eval harness scores this).
        ``QuestionAbandoned`` once ``should_stop`` says the client has left."""

        settings = self._effective_settings(AnswerOverrides())
        truncated = self._truncate_history(history, settings)
        slot: GenerationSlot | None = None
        try:
            if self._will_condense(question.strip(), truncated, settings):
                slot = drain(wait_for_model(settings, should_stop))
            query, _, _, _ = self._condense_query(question.strip(), truncated, settings)
        finally:
            if slot is not None:
                slot.release()
        if should_stop is not None and should_stop():
            raise QuestionAbandoned
        return query

    def _scoped_status(self, status: str, run: AnswerRun, settings: AppSettings) -> str:
        """``empty_scope`` for a question with nothing to answer from because its scope
        (``filenames``, ``tags``) names no indexed document — a typo'd name, a tag no
        document carries — rather than ``no_context``, which reads as "the documents
        don't cover it". Else ``status``."""

        if status != "no_context" or not (run.filenames or run.tags):
            return status
        # Across workspaces: a file only one of them has is not a typo.
        searched = [spanned for _, spanned in self._spanned] or [settings]
        if all(self.scope_matches_nothing(run.filenames, run.tags, each) for each in searched):
            return "empty_scope"
        return status

    def scope_matches_nothing(
        self,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        settings: AppSettings | None = None,
    ) -> bool:
        """Whether a scope (``filenames``, ``tags``) names no indexed document — a
        typo'd name, a tag no document carries. False when there is no scope, or when
        the index can't be read (the plain outcome is still right then)."""

        settings = settings or self._settings
        try:
            if filenames:
                if not self._repository.holds_any(settings, filenames):
                    return True
            if tags:
                wanted = {" ".join(tag.split()).casefold() for tag in tags}
                stored = {tag.casefold() for tag in self._repository.stored_tags(settings)}
                if not wanted & stored:
                    return True
        except Exception:  # noqa: BLE001 - the plain status is still right
            logger.warning("Couldn't check whether the scope is empty.", exc_info=True)
            return False
        return False

    def passages_now_of(
        self, by_file: Mapping[str, Sequence[str]]
    ) -> dict[str, tuple[bool, dict[str, RerankedChunk]]]:
        """Which of the chunk ids each document still holds (``api.passage_reads``)."""

        return passage_reads.passages_now_of(self._repository, self._settings, by_file)

    def cited_passages(self, sources: Sequence[SourceCitation]) -> dict[str, RerankedChunk]:
        """The whole passages ``sources`` cite, by chunk id, as indexed now
        (``api.passage_reads.cited_passages``)."""

        return passage_reads.cited_passages(
            self._repository, sources, self._prompt_passage, self._settings_in
        )

    def meaning_scores(self, claim: str, passages: Sequence[str]) -> list[float]:
        """The reranker's score of each passage for ``claim``, on the 0-1 scale of
        ``rerank_score`` (the self-check's second look, SELF_CHECK_MEANING_BAR)."""

        return [_sigmoid(float(score)) for score in self._reranker.score(claim, list(passages))]

    def widener(self, overrides: AnswerOverrides) -> Callable[[RerankedChunk], str] | None:
        """``neighbour_text`` as a question with ``overrides`` had its prompt: none with
        no neighbouring text (``passages_only``), none from outside its narrowing."""

        if overrides.passages_only or int(self._settings.context_neighbor_radius) <= 0:
            return None
        return Widener(
            lambda chunk: self.neighbour_text(chunk, overrides.narrow),
            lambda chunks: self.neighbour_texts(chunks, overrides.narrow),
        )

    def remembered_neighbour_text(self) -> Widener:
        """``neighbour_text`` read once per passage, the passages a check needs read
        together (``Widener.prefetch``)."""

        return Widener(self.neighbour_text, self.neighbour_texts)

    def neighbour_text(self, chunk: RerankedChunk, narrow: PassageFilter | None = None) -> str:
        """``chunk``'s text with its neighbours (as a question's prompt would have it),
        or its own text when they can't be read."""

        return self.neighbour_texts([chunk], narrow)[0]

    def neighbour_texts(
        self, chunks: Sequence[RerankedChunk], narrow: PassageFilter | None = None
    ) -> list[str]:
        """``neighbour_text`` of each of ``chunks``, read together
        (``api.passage_reads.neighbour_texts``)."""

        return passage_reads.neighbour_texts(
            self._repository, chunks, narrow, self._prompt_passage, self._settings_in
        )

    def _stored_tag_variants(self, tags: Sequence[str], settings: AppSettings) -> list[str]:
        """The stored spellings of ``tags``, matched the way tags are de-duplicated.

        Tags are stored as first typed ("Finance") and de-duplicated case-insensitively,
        but the payload filter matches exactly, so asking for "finance" found nothing.
        Tags no document carries are kept as given: they still match nothing, where an
        empty list would have dropped the filter and searched every document.
        """

        wanted = {" ".join(tag.split()).casefold() for tag in tags}
        stored = self._repository.stored_tags(settings)
        return sorted(tag for tag in stored if tag.casefold() in wanted) or list(tags)

    def _expand_context(
        self,
        kept: Sequence[RerankedChunk],
        settings: AppSettings,
        for_generation: bool,
        narrow: PassageFilter | None = None,
    ) -> tuple[list[RerankedChunk], float]:
        """The kept passages with neighbour text for the prompt, and the time taken.

        Timed apart from rerank: neighbour expansion is a Qdrant round trip, not model
        scoring, and folding it into rerank_ms hid it from every latency breakdown.
        Only the max_context_chunks prefix reaches the prompt, so only it is expanded;
        the tail stays in the list unexpanded because traces report it as kept.
        """

        if not for_generation:
            return list(kept), 0.0
        start = time.monotonic()
        limit = int(settings.max_context_chunks)
        if settings.source_dates_in_prompt:
            kept = [_with_prompt_date(chunk) for chunk in kept]
        expanded = [
            # Neighbours stay inside the question's narrowing: a passage left out, or one
            # outside its pages or section, doesn't come back as neighbour text.
            *expand_with_neighbors(kept[:limit], self._repository, settings, narrow=narrow),
            *kept[limit:],
        ]
        return expanded, (time.monotonic() - start) * 1000

    def _expand_query(self, query: str, settings: AppSettings) -> tuple[list[str], float]:
        """QUERY_EXPANSION_ENABLED's variant phrasings of ``query`` and the time taken."""

        start = time.monotonic()
        variants = generate_query_variants(
            query.strip(), int(settings.query_expansion_count), self._generator, settings
        )
        return variants, (time.monotonic() - start) * 1000

    def _decompose(self, query: str, settings: AppSettings) -> tuple[list[str], float]:
        """QUERY_DECOMPOSITION_ENABLED's standalone parts of ``query`` (none when it is
        one question) and the time taken."""

        start = time.monotonic()
        parts = decompose_question(
            query.strip(), int(settings.query_decomposition_max_parts), self._generator, settings
        )
        return parts, (time.monotonic() - start) * 1000

    def _decomposition(self, query: str, settings: AppSettings) -> tuple[list[str], float] | None:
        """Whether this question gets decomposed at all (an LLM call it must wait for at a
        local model): only with the setting on and a question that looks compound."""

        if not settings.query_decomposition_enabled or not might_be_compound(query):
            return None
        return self._decompose(query, settings)

    def _search(
        self,
        queries: Sequence[str],
        settings: AppSettings,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        tag_variants: Future[list[str]] | None,
        narrow: PassageFilter | None,
        seed: EmbeddedText | None = None,
        leg_ranks: LegRanks | None = None,
        embeddings_out: list[EmbeddedText] | None = None,
        shared: SharedSearch | None = None,
    ) -> tuple[list[RetrievedChunk], float, float]:
        """Every query embedded and hybrid-searched side by side, the result lists
        RRF-fused when there are several; the candidates, embed_ms and search_ms.
        With ``seed`` (a stored passage's own vectors) that is the one query, as is.
        ``leg_ranks`` is filled for the trace (``VectorRepository.hybrid_search``)."""

        embed_start = time.monotonic()
        query_embeddings = (
            [seed]
            if seed is not None
            else _map_concurrently(
                lambda query: embed_query(query, self._embedding_provider), queries
            )
        )
        embed_ms = (time.monotonic() - embed_start) * 1000
        check_dense_dimension(len(query_embeddings[0].dense), settings)
        if embeddings_out is not None:
            embeddings_out.extend(query_embeddings)
        if tag_variants is not None:
            tags = tag_variants.result()

        search_start = time.monotonic()
        # Passed only when set, so a repository double without the parameters still works.
        extra: dict[str, Any] = {"narrow": narrow} if narrow is not None else {}
        if leg_ranks is not None:
            extra["leg_ranks"] = leg_ranks
        result_lists = _map_concurrently(
            lambda embedding: self._repository.hybrid_search(
                settings, embedding, filenames, tags, **extra
            ),
            query_embeddings,
        )
        if shared is not None:
            # In the place it would have had as a query of its own (right after the
            # question), its leg ranks and embedding with it.
            result_lists.insert(1, shared.points)
            if embeddings_out is not None:
                embeddings_out.append(shared.embedding)
            if leg_ranks is not None:
                merge_leg_ranks(leg_ranks, shared.leg_ranks)
        points = (
            result_lists[0]
            if len(result_lists) == 1
            else reciprocal_rank_fusion(
                result_lists,
                k=int(settings.rrf_k),
                limit=int(settings.fused_top_n),
            )
        )
        candidates = points_to_chunks(points)
        search_ms = (time.monotonic() - search_start) * 1000
        return candidates, embed_ms, search_ms

    def _note_leg_ranks(
        self,
        embeddings: Sequence[EmbeddedText],
        settings: AppSettings,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        narrow: PassageFilter | None,
        leg_ranks: LegRanks,
    ) -> None:
        """Each searched query's leg ranks read into ``leg_ranks`` (for RERANK_DENSE_BLEND,
        after a rerank that was unsure). A repository without the read leaves it empty."""

        read = getattr(self._repository, "record_leg_ranks", None)
        if read is None:
            return
        _map_concurrently(
            lambda embedding: read(settings, embedding, filenames, tags, narrow, leg_ranks),
            list(embeddings),
        )

    def _retrieve_and_rerank(
        self,
        question: str,
        effective_settings: AppSettings,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None = None,
        should_stop: Callable[[], bool] | None = None,
        *,
        for_generation: bool = True,
        narrow: PassageFilter | None = None,
        also_search: str | None = None,
        expansion: tuple[list[str], float] | None = None,
        seed: EmbeddedText | None = None,
        traced: bool | None = None,
        collect_leg_ranks: bool = False,
        parts: tuple[list[str], float] | None = None,
        expand_neighbours: bool = True,
        tag_lookup: Future[list[str]] | None = None,
        shared_also: SharedSearch | None = None,
        hop: bool = True,
    ) -> RetrievalPhase:
        """Run retrieve -> rerank -> neighbor-expand.

        ``hop`` (MULTI_HOP_RETRIEVAL on): a second search for what the best passage
        points to, before neighbour expansion (``_retrieve_with_hop``); false for that
        search itself.

        ``tag_lookup`` (the stored tag spellings, already asked for) and ``shared_also``
        (``also_search`` searched once already) let a compound question's parts share
        that work instead of repeating it per part.

        ``parts`` (QUERY_DECOMPOSITION_ENABLED): a compound question's standalone parts,
        each retrieved and reranked on its own (``_retrieve_parts``).

        ``traced`` says whether a trace will show this retrieval (default: when it
        feeds an answer): only then are each candidate's leg ranks collected, which
        can cost Qdrant one more query (TRACE_LEG_RANKS).

        ``expansion`` is ``_expand_query``'s result when the caller already ran it (the
        stream does, so it can wait for the local model with a frame first).

        ``also_search`` is a second query searched alongside ``question`` and fused
        with it (the raw follow-up next to its condensed rewrite); the rerank scores
        against ``question`` alone.

        ``for_generation=False`` (search without an answer) skips the two stages that
        only serve the prompt: LLM query expansion and neighbour expansion.

        Embedding and search are separate steps so each can be timed for
        observability.
        ``should_stop`` is checked before the rerank, the costliest stage, and raises
        ``QuestionAbandoned`` when the client has gone.
        """

        normalized_query = question.strip()
        if not normalized_query:
            raise RetrievalError("Query text is required.")
        picked = narrow is not None and bool(narrow.chunk_ids)
        if (
            parts is not None
            and _is_split(parts)
            and for_generation
            and not picked
            and seed is None
        ):
            return self._retrieve_parts(
                parts,
                effective_settings,
                filenames,
                tags,
                should_stop,
                narrow=narrow,
                traced=traced,
                collect_leg_ranks=collect_leg_ranks,
                also_search=also_search,
                expand_neighbours=expand_neighbours,
            )
        if (
            hop
            and effective_settings.multi_hop_retrieval != "off"
            and for_generation
            and not picked
            and seed is None
        ):
            return self._retrieve_with_hop(
                question,
                effective_settings,
                filenames,
                tags,
                should_stop,
                narrow=narrow,
                also_search=also_search,
                expansion=expansion,
                traced=traced,
                collect_leg_ranks=collect_leg_ranks,
                expand_neighbours=expand_neighbours,
                tag_lookup=tag_lookup,
                shared_also=shared_also,
            )
        self._repository.ensure_ready(effective_settings)
        # Looked up alongside embedding (and, for a sync answer, query expansion), which
        # don't depend on it; only the search below needs the stored spellings.
        tag_variants = tag_lookup or (
            submit_in_context(
                _TAG_LOOKUP_EXECUTOR,
                functools.partial(self._stored_tag_variants, tags, effective_settings),
            )
            if tags
            else None
        )

        # Multi-query expansion (opt-in): rewrite into variant phrasings, retrieve each,
        # and RRF-fuse the result lists with the same pinned rrf_k before one rerank.
        # Left un-timed (query_expansion_ms stays 0.0) when disabled, like condense_ms.
        variants: list[str] = []
        query_expansion_ms = 0.0
        if expansion is not None:
            variants, query_expansion_ms = expansion
        elif effective_settings.query_expansion_enabled and for_generation:
            variants, query_expansion_ms = self._expand_query(normalized_query, effective_settings)
        queries = [normalized_query, *variants]
        # The raw follow-up searched next to its rewrite: a rewrite that lost or changed
        # what the user asked no longer takes the raw question's matches with it.
        extra_query = (also_search or "").strip()
        shared: SharedSearch | None = None
        if extra_query and extra_query.casefold() not in {q.casefold() for q in queries}:
            if shared_also is not None and shared_also.query == extra_query:
                shared = shared_also  # searched once for every part: its results fused in
            else:
                queries.insert(1, extra_query)

        # The workspace's word list: the question also searched with each term's meaning in
        # its place, and reranked with the meaning beside it (scored on the term alone, the
        # passage the second search found fell under the bar).
        expansion_of = (
            glossary.expanded(normalized_query, effective_settings)
            if seed is None
            else ExpandedQuestion(normalized_query)
        )
        if expansion_of.matched:
            queries.append(expansion_of.reworded)
        rerank_question = expansion_of.explained if expansion_of.matched else question

        # Which leg found each candidate, for its trace (none is kept without one).
        traced = for_generation if traced is None else traced
        # RERANK_DENSE_BLEND reads each candidate's dense rank, but only when the reranker
        # is unsure (its best score under RERANK_DENSE_BLEND_BELOW): that one more Qdrant
        # query is made after the rerank, not on every search.
        blending = float(effective_settings.rerank_dense_blend) > 0 and seed is None
        leg_ranks: LegRanks | None = (
            {}
            if (traced and self._trace_store is not None) or collect_leg_ranks or blending
            else None
        )
        searched: list[EmbeddedText] = []
        candidates, embed_ms, search_ms = self._search(
            queries,
            effective_settings,
            filenames,
            tags,
            tag_variants,
            narrow,
            seed,
            leg_ranks,
            embeddings_out=searched,
            shared=shared,
        )
        if should_stop is not None and should_stop():
            raise QuestionAbandoned

        rerank_start = time.monotonic()
        outcome = rerank_candidates_detailed(
            query=rerank_question,
            candidates=candidates,
            reranker=self._reranker,
            settings=effective_settings,
        )
        if (
            blending
            and leg_ranks is not None
            and not leg_ranks
            and outcome.scored
            and max(chunk.rerank_score for chunk in outcome.scored)
            < float(effective_settings.rerank_dense_blend_below)
        ):
            self._note_leg_ranks(
                searched,
                effective_settings,
                filenames,
                tag_variants.result() if tag_variants is not None else tags,
                narrow,
                leg_ranks,
            )
        if blending and leg_ranks:
            outcome = blended_when_unsure(
                outcome,
                {point: ranks[0] for point, ranks in leg_ranks.items() if ranks[0] is not None},
                effective_settings,
            )
        # Picked passages (chunk_ids) are the context exactly: their neighbours were not
        # picked, and the question was asked about these alone.
        picked_only = for_generation and narrow is not None and bool(narrow.chunk_ids)
        selection = _select_passages(
            outcome,
            without_recency_for_the_past(effective_settings, question, extra_query),
            for_generation=for_generation,
            picked_only=picked_only,
        )
        diverse_outcome = selection.outcome
        rerank_ms = (time.monotonic() - rerank_start) * 1000
        # Read on this thread right after the call: the reranker keeps it per thread.
        rerank_wait_ms = float(getattr(self._reranker, "last_wait_ms", 0.0))
        kept = diverse_outcome.kept
        if picked_only and effective_settings.source_dates_in_prompt:
            kept = [_with_prompt_date(chunk) for chunk in kept]  # not widened, still dated
        expanded, context_expansion_ms = self._expand_context(
            kept,
            effective_settings,
            for_generation and not picked_only and expand_neighbours,
            narrow=narrow,
        )

        return RetrievalPhase(
            context_chunks=expanded,
            fused_candidates=candidates,
            scored_chunks=outcome.scored,
            embed_ms=embed_ms,
            search_ms=search_ms,
            rerank_ms=rerank_ms,
            rerank_wait_ms=rerank_wait_ms,
            query_expansion_ms=query_expansion_ms,
            context_expansion_ms=context_expansion_ms,
            diversity_dropped_ids=frozenset(selection.diversity_dropped),
            relative_cut_ids=frozenset(selection.relative_cut_ids),
            query_variants=queries[1:],
            below_min_score=selection.below_min_score,
            leg_ranks=leg_ranks or {},
        )

    def _shared_search(
        self,
        also_search: str | None,
        questions: Sequence[str],
        settings: AppSettings,
        filenames: Sequence[str] | None,
        tag_lookup: Future[list[str]] | None,
        tags: Sequence[str] | None,
        narrow: PassageFilter | None,
    ) -> SharedSearch | None:
        """``also_search`` embedded and hybrid-searched once, for parts that would each
        have searched it beside themselves; None when no part would."""

        query = (also_search or "").strip()
        if not query or all(query.casefold() == part.strip().casefold() for part in questions):
            return None
        embedding = embed_query(query, self._embedding_provider)
        check_dense_dimension(len(embedding.dense), settings)
        extra: dict[str, Any] = {"narrow": narrow} if narrow is not None else {}
        ranks: LegRanks = {}
        extra["leg_ranks"] = ranks
        points = self._repository.hybrid_search(
            settings,
            embedding,
            filenames,
            tag_lookup.result() if tag_lookup is not None else tags,
            **extra,
        )
        return SharedSearch(query, embedding, list(points), ranks)

    def _retrieve_parts(
        self,
        parts: tuple[list[str], float],
        effective_settings: AppSettings,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        should_stop: Callable[[], bool] | None,
        *,
        narrow: PassageFilter | None,
        traced: bool | None,
        collect_leg_ranks: bool,
        also_search: str | None,
        expand_neighbours: bool = True,
    ) -> RetrievalPhase:
        """A compound question's parts each retrieved and reranked on its own (scored
        against the whole question, a part's passages fell under the bar: the cross-
        encoder spreads one passage's relevance over every topic asked), then their kept
        passages taken in turn — each part's best first — so the prompt's first
        ``max_context_chunks`` cover every part. Neighbour expansion runs once, over the
        merged list. ``also_search`` (the raw follow-up) is searched beside every part,
        as it is beside an unsplit rewrite."""

        questions, decompose_ms = parts
        # Asked once for every part: the stored tag spellings, and the raw follow-up's
        # search (it was looked up and searched again beside each part).
        tag_lookup = (
            submit_in_context(
                _TAG_LOOKUP_EXECUTOR,
                functools.partial(self._stored_tag_variants, tags, effective_settings),
            )
            if tags
            else None
        )
        shared_also = self._shared_search(
            also_search, questions, effective_settings, filenames, tag_lookup, tags, narrow
        )
        phases = [
            self._retrieve_and_rerank(
                part,
                effective_settings,
                filenames,
                tags,
                should_stop,
                narrow=narrow,
                # Selected as for an answer (fallback, relative cut); no expansion call
                # per part, and neighbours added once, over the merged list.
                expansion=([], 0.0),
                also_search=also_search,
                traced=traced,
                collect_leg_ranks=collect_leg_ranks,
                expand_neighbours=False,
                tag_lookup=tag_lookup,
                shared_also=shared_also,
                # A split question (or INSUFFICIENT_CONTEXT_SECOND_HOP's pair) is its
                # own multi-search: no bridge per part (a model call each in "model").
                hop=False,
            )
            for part in questions
        ]
        merged = take_in_turn(phases, int(effective_settings.rerank_top_k))
        expanded, context_expansion_ms = self._expand_context(
            merged, effective_settings, expand_neighbours, narrow=narrow
        )
        return merge_parts(phases, questions, decompose_ms, expanded, context_expansion_ms)

    def _bridge_query(
        self,
        question: str,
        passages: Sequence[RerankedChunk],
        settings: AppSettings,
        should_stop: Callable[[], bool] | None,
    ) -> tuple[str | None, float]:
        """MULTI_HOP_RETRIEVAL's second search, and the milliseconds it took to write."""

        started = time.monotonic()
        if settings.multi_hop_retrieval == "model":
            slot = drain(wait_for_model(settings, should_stop))
            try:
                query = model_bridge_query(question, passages, self._generator, settings)
            finally:
                slot.release()
        else:
            query = entity_bridge_query(question, passages)
        return query, (time.monotonic() - started) * 1000

    def _retrieve_with_hop(
        self,
        question: str,
        effective_settings: AppSettings,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        should_stop: Callable[[], bool] | None,
        *,
        expand_neighbours: bool,
        narrow: PassageFilter | None,
        also_search: str | None,
        **options: Any,
    ) -> RetrievalPhase:
        """MULTI_HOP_RETRIEVAL: the question's retrieval, then a search for what its best
        passage points to (``api.multi_hop``), reranked against that search; the two
        kept lists taken in turn (as a compound question's parts), then widened with
        neighbours once. The second search counts only when its passages clear the bar
        (a weak fallback would push the question's own passages down); without a bridge
        query, or with none clearing it, the question's retrieval alone."""

        first = self._retrieve_and_rerank(
            question,
            effective_settings,
            filenames,
            tags,
            should_stop,
            narrow=narrow,
            also_search=also_search,
            expand_neighbours=False,
            hop=False,
            **options,
        )
        bridge: str | None = None
        bridge_ms = 0.0
        if first.context_chunks and not first.below_min_score:
            bridge, bridge_ms = self._bridge_query(
                question, first.context_chunks, effective_settings, should_stop
            )
        phases = [first]
        if bridge is not None:
            second = self._retrieve_and_rerank(
                bridge,
                effective_settings,
                filenames,
                tags,
                should_stop,
                narrow=narrow,
                expansion=([], 0.0),
                traced=options.get("traced"),
                collect_leg_ranks=bool(options.get("collect_leg_ranks", False)),
                expand_neighbours=False,
                hop=False,
            )
            if second.context_chunks and not second.below_min_score:
                phases.append(second)
        if len(phases) == 1:
            expanded, expansion_ms = self._expand_context(
                first.context_chunks, effective_settings, expand_neighbours, narrow=narrow
            )
            return dataclasses.replace(
                first,
                context_chunks=expanded,
                context_expansion_ms=expansion_ms,
                query_expansion_ms=first.query_expansion_ms + bridge_ms,
            )
        merged = take_in_turn(phases, int(effective_settings.rerank_top_k))
        expanded, expansion_ms = self._expand_context(
            merged, effective_settings, expand_neighbours, narrow=narrow
        )
        # The trace lists the question (or its QUERY_EXPANSION variants), then the bridge.
        merged_phase = merge_parts(
            phases,
            [question, str(bridge)],
            first.query_expansion_ms + bridge_ms,
            expanded,
            expansion_ms,
        )
        return dataclasses.replace(
            merged_phase, query_variants=[*(first.query_variants or [question]), str(bridge)]
        )

    def _retrieve_for_answer(
        self,
        question: str,
        effective_settings: AppSettings,
        overrides: AnswerOverrides,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        should_stop: Callable[[], bool] | None,
        **options: Any,
    ) -> RetrievalPhase:
        """An answer's retrieval: ``_retrieve_and_rerank`` — or, across workspaces
        (``span_workspaces``), that in each workspace with its own settings (bar,
        limits, neighbours from its own collection), merged.

        The merge, as ``_retrieve_parts``'s: each workspace's passages are tagged with
        it, and those of a workspace past the first get their point ids prefixed (the
        same file in two workspaces has the same ids), so drop sets, leg ranks and the
        trace keep them apart. A workspace whose passages only clear a weak fallback
        gives none when another's clear its bar; best rerank score first (one cross-
        encoder scored them all), cut at this answer's ``rerank_top_k``."""

        if not self._spanned:
            return self._retrieve_and_rerank(
                question, effective_settings, filenames, tags, should_stop, **options
            )
        first = self._spanned[0][0]
        phases: list[RetrievalPhase] = []
        scopes: dict[str, tuple[PipelineCore, AppSettings]] = {}
        # Neighbours are read once, after the merge, for the passages it keeps: each
        # workspace widened its own whole list before, and the merge then cut some.
        expand = bool(options.get("expand_neighbours", True))
        inner = {**options, "expand_neighbours": False}
        for name, settings in self._spanned:
            scoped = self.for_settings(settings)
            scoped_settings = scoped._effective_settings(overrides)
            scopes[name] = (scoped, scoped_settings)
            phase = scoped._retrieve_and_rerank(
                question,
                scoped_settings,
                filenames,
                tags,
                should_stop,
                **inner,
            )
            phases.append(in_workspace(phase, name, prefixed=name != first))
        merged, strong = best_across_workspaces(phases, int(effective_settings.rerank_top_k))
        narrow = options.get("narrow")
        if not (narrow is not None and narrow.chunk_ids):
            # Merged by score alone, an archived document came back ahead of the one that
            # replaced it: each workspace's own order, applied again to the whole.
            ordering = without_recency_for_the_past(
                effective_settings, question, options.get("also_search")
            )
            merged = recency_ordered(
                merged,
                float(ordering.recency_boost_weight),
                float(ordering.archived_document_penalty),
            )
        merged, expansion_ms = self._expand_spanned(merged, scopes, expand, options)
        return merge_workspaces(phases, merged, expansion_ms, strong=strong)

    @staticmethod
    def _expand_spanned(
        merged: list[RerankedChunk],
        scopes: Mapping[str, tuple[PipelineCore, AppSettings]],
        expand: bool,
        options: Mapping[str, Any],
    ) -> tuple[list[RerankedChunk], float]:
        """An answer across workspaces' merged passages widened with their neighbours,
        each from its own workspace's collection, as ``_retrieve_and_rerank`` would have
        (the same rule: for an answer, not for picked passages, within the narrowing)."""

        for_generation = bool(options.get("for_generation", True))
        narrow = options.get("narrow")
        picked_only = for_generation and narrow is not None and bool(narrow.chunk_ids)
        widen = for_generation and not picked_only and expand
        if not widen:
            return merged, 0.0
        by_point: dict[str, RerankedChunk] = {}
        total_ms = 0.0
        for name, (scoped, settings) in scopes.items():
            group = [chunk for chunk in merged if chunk.workspace == name]
            if not group:
                continue
            widened, took_ms = scoped._expand_context(group, settings, True, narrow=narrow)
            total_ms += took_ms
            by_point.update((chunk.point_id, chunk) for chunk in widened)
        return [by_point.get(chunk.point_id, chunk) for chunk in merged], total_ms

    def retrieve(
        self,
        question: str,
        overrides: AnswerOverrides | None = None,
        filenames: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        *,
        for_generation: bool = True,
        narrow: PassageFilter | None = None,
        also_search: str | None = None,
        explain: bool = False,
    ) -> RetrievalPhase:
        """Retrieval exactly as ``answer`` runs it — query expansion, hybrid search,
        rerank, diversity filter, neighbour expansion — without generating. The eval
        harness scores this, so it measures the pipeline users actually get.
        ``for_generation=False`` is ``POST /search``: the same hybrid search, RRF and
        rerank, minus the LLM query expansion and the neighbour expansion that only
        feed a prompt. ``explain`` (``POST /search``'s): each candidate's rank on the
        dense and the BM25 search is recorded too (``phase.leg_ranks``)."""

        effective_settings = self._effective_settings(overrides or AnswerOverrides())
        if explain:
            # With Qdrant's own fusion the leg ranks cost one more query; asked for here.
            effective_settings = effective_settings.model_copy(update={"trace_leg_ranks": True})
        # QUERY_DECOMPOSITION_ENABLED, as ``answer`` does it (an LLM call): the eval
        # measured retrieval without it, so turning it on moved nothing it scored.
        # ``POST /search`` (``for_generation=False``) makes no LLM call.
        decomposition: tuple[list[str], float] | None = None
        if (
            for_generation
            and effective_settings.query_decomposition_enabled
            and might_be_compound(question)
            and not (narrow is not None and narrow.chunk_ids)
        ):
            slot = drain(wait_for_model(effective_settings, None))
            try:
                decomposition = self._decomposition(question, effective_settings)
            finally:
                slot.release()
        return self._retrieve_and_rerank(
            question,
            effective_settings,
            filenames,
            tags,
            for_generation=for_generation,
            narrow=narrow,
            also_search=also_search,
            # Search, re-check and the eval harness keep no trace of it.
            traced=False,
            collect_leg_ranks=explain,
            parts=decomposition,
        )

    def rerun_retrieval(
        self, trace: QueryTrace, settings_update: Mapping[str, Any]
    ) -> tuple[RetrievalPhase, QueryTrace]:
        """``trace``'s question searched again — what it searched (a follow-up's
        rewrite, next to the question as asked), in its scope and narrowing — under the
        settings it was asked with (``_RERUN_FROM_TRACE``; the server's where the trace
        has none) with ``settings_update`` (ranking settings only), and the
        trace that retrieval would have left: ``POST /traces/{id}/rerun``. No LLM call:
        query expansion is left out (its variants came from the model)."""

        config = trace.config
        settings = self._effective_settings(AnswerOverrides()).model_copy(
            update={
                **_recorded_settings(config),
                **settings_update,
                "query_expansion_enabled": False,
            }
        )
        record = config.narrowing if config is not None else None
        narrow = filter_from_record(record) if record else None
        query = trace.condensed_question or trace.question
        phase = self._retrieve_and_rerank(
            query,
            settings,
            config.filenames if config is not None else None,
            config.tags if config is not None else None,
            for_generation=True,
            narrow=narrow,
            also_search=trace.question if query != trace.question else None,
            # No LLM call here (MULTI_HOP_RETRIEVAL=model would make one); the trace
            # doesn't record the bridge either.
            hop=False,
        )
        # What reached the prompt, fitted as the answer was (without its history, which
        # a trace doesn't keep): passages the window left out are left out again.
        fitted = fit_prompt_to_context_window(
            query,
            phase.context_chunks[: int(settings.max_context_chunks)],
            None,
            settings,
            weak_matches=phase.below_min_score,
        )
        selected = fitted.context_chunks
        rerun = dataclasses.replace(
            trace,
            config=self._trace_config(
                settings,
                config.filenames if config is not None else None,
                config.tags if config is not None else None,
                narrow,
            ),
            candidates=build_trace_candidates(
                phase.fused_candidates,
                phase.scored_chunks,
                phase.context_chunks,
                selected,
                min_score=float(settings.rerank_min_score),
                diversity_dropped_ids=phase.diversity_dropped_ids,
                relative_cut_ids=phase.relative_cut_ids,
                context_budget_dropped_ids=fitted.dropped_point_ids,
                leg_ranks=phase.leg_ranks,
            ),
            answer=None,
            weak_matches=phase.below_min_score,
        )
        return phase, rerun

    def retrieve_similar(
        self,
        chunk_id: str,
        overrides: AnswerOverrides | None = None,
        filenames: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        *,
        narrow: PassageFilter | None = None,
    ) -> RetrievalPhase | None:
        """``POST /search`` from a passage ("more like this"), or None when no passage
        has ``chunk_id``.

        The same hybrid search, RRF and rerank as a search: both legs are queried with
        the passage's stored dense and sparse vectors, and the cross-encoder scores
        each candidate against the passage as it was embedded. The passage itself is
        left out; the request's narrowing still applies.
        """

        effective_settings = self._effective_settings(overrides or AnswerOverrides())
        seed = self._repository.seed_passage(effective_settings, chunk_id)
        if seed is None:
            return None
        without_seed = dataclasses.replace(
            narrow or PassageFilter(),
            exclude_chunk_ids=tuple(
                sorted({*(narrow.exclude_chunk_ids if narrow else ()), chunk_id})
            ),
        )
        return self._retrieve_and_rerank(
            contextual_text(seed.filename, seed.section, seed.text),
            effective_settings,
            filenames,
            tags,
            for_generation=False,
            narrow=without_seed,
            seed=seed.embedding,
        )

    def _cache_key(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        history: Sequence[ChatMessage] | None,
    ) -> CacheKey | None:
        """The answer-cache key for this request, or None when it must not be cached."""

        # Across workspaces: never cached. The cache is emptied per collection, so an
        # upload to another spanned workspace would leave the answer stale, and a key
        # without every grant could be served it.
        if self._answer_cache is None or history or not question.strip() or self._spanned:
            return None
        try:
            overrides = overrides or AnswerOverrides()
            settings = self._effective_settings(overrides)
            return answer_cache_key(question, settings, filenames, tags, overrides.narrow)
        except (RetrievalConfigError, GenerationConfigError):
            # The uncached path raises it with its proper handling, error trace
            # included (a provider without its key failed here, before the trace).
            return None

    def cached_answer(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        history: Sequence[ChatMessage] | None,
    ) -> CachedAnswer | None:
        """The answer cache's answer to this question now, if it has one: a full server
        still replays it (no question slot is needed for that), passed back as
        ``answer(cached=)`` so it can't expire between the check and the replay."""

        key = self._cache_key(question, overrides, filenames, tags, history)
        if key is None or self._answer_cache is None:
            return None
        return self._answer_cache.get(key)

    def joinable(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        history: Sequence[ChatMessage] | None,
    ) -> bool:
        """Whether this question could join (or lead) an identical run: it has a cache
        key and there is a cache. Admission skips waiting for a run otherwise."""

        if self._answer_cache is None:
            return False
        return self._cache_key(question, overrides, filenames, tags, history) is not None

    def identical_run(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        history: Sequence[ChatMessage] | None,
    ) -> threading.Event | None:
        """The event of an identical question being answered right now, if there is
        one: a full server lets a request wait for its answer without a slot
        (``answer(follow=)``)."""

        key = self._cache_key(question, overrides, filenames, tags, history)
        if key is None or self._answer_cache is None:
            return None
        return self._answer_cache.inflight.running(key)

    def claim_run(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        history: Sequence[ChatMessage] | None,
    ) -> tuple[threading.Event, bool, Callable[[], None]] | None:
        """Claim this question's run as it is admitted: (its event, whether the caller
        now leads it, a finish that releases its followers — idempotent, so the
        request's own end can call it however the run went). None when it isn't
        cached. Claimed at admission, an identical question sent at the same moment
        finds the run already registered and waits for it, never a 429."""

        key = self._cache_key(question, overrides, filenames, tags, history)
        cache = self._answer_cache
        if key is None or cache is None:
            return None
        event, leading = cache.inflight.claim(key)
        return event, leading, (lambda: cache.inflight.finish(key, event))

    def answer(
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
    ) -> GroundedAnswer:
        """``_answer_uncached``, served from the answer cache when it has this question
        (``cached``: the hit already looked up, replayed as it is).

        ``use_cache=False`` (Regenerate) skips the lookup but still stores the new
        answer, so the next plain ask gets the regenerated one. ``should_stop`` (the
        client has gone) is checked between stages, as on the stream: ``QuestionAbandoned``
        is raised instead of finishing work nobody will read.
        """

        started = time.monotonic()
        # A batch asks one pipeline many questions: a cached answer's self-check must
        # not read the previous question's prompt passages.
        self._remember_prompt_passages(())
        if cached is not None:
            self._log_hit(cached, question, "sync", filenames, tags, overrides)
            return cached.as_grounded(_cached_timings(started))
        key = self._cache_key(question, overrides, filenames, tags, history)
        if follow is not None and key is not None and self._answer_cache is not None:
            # Admitted without a slot to wait for the identical run: its answer, or — when
            # it left none — a slot of this request's own to run it (else a 429).
            followed = drain(follow_only(self._answer_cache, key, follow, should_stop, take_slot))
            if followed is None:
                raise QuestionAbandoned
            if isinstance(followed, CachedAnswer):
                self._log_hit(followed, question, "sync", filenames, tags, overrides)
                return followed.as_grounded(_cached_timings(started))
            # This request leads the run now (it claimed it and took a slot).
            claimed = followed
        # ``claimed``: this request leads the run already (claimed as it was admitted).
        lead: threading.Event | None = claimed
        if claimed is None and key is not None and use_cache and self._answer_cache is not None:
            hit = self._answer_cache.get(key)
            if hit is None:
                joined = drain(lead_or_join(self._answer_cache, key, should_stop))
                if joined is None:
                    raise QuestionAbandoned
                if isinstance(joined, CachedAnswer):
                    hit = joined
                elif joined is not None:
                    lead = joined
            if hit is not None:
                self._log_hit(hit, question, "sync", filenames, tags, overrides)
                return hit.as_grounded(_cached_timings(started))
        failure: BaseException | None = None
        try:
            grounded = self._answer_uncached(
                question, overrides, filenames, history, tags, should_stop, use_memo=use_cache
            )
            # A cut-off answer isn't kept: asked again, it may come out whole.
            if (
                key is not None
                and self._answer_cache is not None
                and not was_degraded()
                and not grounded.truncated
                and not grounded.prompt_cut
            ):
                self._answer_cache.put(key, CachedAnswer.from_grounded(grounded))
        except BaseException as exc:
            failure = exc
            raise
        finally:
            # After the store, so followers find the answer; on a failure they find
            # none and ask themselves — unless asking again would fail the same way.
            if lead is not None and key is not None and self._answer_cache is not None:
                self._answer_cache.inflight.finish(key, lead, failure)
        return grounded

    def _answer_uncached(
        self,
        question: str,
        overrides: AnswerOverrides | None = None,
        filenames: Sequence[str] | None = None,
        history: Sequence[ChatMessage] | None = None,
        tags: Sequence[str] | None = None,
        should_stop: Callable[[], bool] | None = None,
        *,
        use_memo: bool = True,
    ) -> GroundedAnswer:
        """Retrieve, rerank, and generate a grounded, cited answer.

        ``overrides`` are folded into a single ``model_copy`` of the shared settings
        (``_effective_settings``) — the singleton is never mutated, so concurrent
        requests with different overrides stay isolated. The dense/sparse retrieval
        limits, ``fused_top_n``, and ``rrf_k`` always come from the base settings
        (embeddings and hybrid fusion stay fixed regardless). ``filenames``, when given,
        restricts retrieval to those documents. ``history``, when given, drives one
        extra condense call that rewrites ``question`` into a standalone retrieval
        query — the server itself stores no conversation state.
        """

        run = self._start_run(question, overrides, filenames, tags, "sync")
        run.use_memo = use_memo
        # Held from the answer through its citation retry and follow-ups, as the stream
        # does, so another question's call can't slip in between them at a local model.
        slot: GenerationSlot | None = None
        # Every LLM call this question makes counts: the condense, query expansion,
        # the answer, its citation retry and the follow-ups.
        begin_usage()

        try:
            effective_settings = run.settings = self._effective_settings(run.overrides)
            run.history = self._truncate_history(history, effective_settings)
            # The condense and query-expansion calls wait their turn at a local model
            # like the answer does, and give the place back for retrieval (as the
            # stream does): sent unguarded, they queued inside Ollama with their
            # timeout running behind another question's generation.
            condense_slot: GenerationSlot | None = None
            try:
                if self._will_condense(question, run.history, effective_settings, run.use_memo):
                    condense_slot = drain(wait_for_model(effective_settings, should_stop))
                retrieval_query, condense_ms, run.condensed_question, run.condense_note = (
                    self._condense_query(question, run.history, effective_settings, run.use_memo)
                )
            finally:
                if condense_slot is not None:
                    condense_slot.release()
            # A compound question's parts (QUERY_DECOMPOSITION_ENABLED): an LLM call too.
            decomposition: tuple[list[str], float] | None = None
            if (
                effective_settings.query_decomposition_enabled
                and might_be_compound(retrieval_query)
                and not (run.narrow is not None and run.narrow.chunk_ids)
            ):
                decompose_slot = drain(wait_for_model(effective_settings, should_stop))
                try:
                    decomposition = self._decomposition(retrieval_query, effective_settings)
                finally:
                    decompose_slot.release()
            expansion: tuple[list[str], float] | None = None
            # A split question is searched part by part, without expansion: not asked for.
            if (
                effective_settings.query_expansion_enabled
                and retrieval_query.strip()
                and not _is_split(decomposition)
            ):
                expansion_slot = drain(wait_for_model(effective_settings, should_stop))
                try:
                    expansion = self._expand_query(retrieval_query, effective_settings)
                finally:
                    expansion_slot.release()
            phase = self._retrieve_for_answer(
                retrieval_query,
                effective_settings,
                run.overrides,
                filenames,
                tags,
                should_stop,
                narrow=run.narrow,
                also_search=question if run.condensed_question else None,
                expansion=expansion,
                parts=decomposition,
            )
            drain(self._with_calculation(run, effective_settings, phase, should_stop))
            drain(self._with_register(run, effective_settings, should_stop))
            phase = with_rows(phase, run.register, effective_settings)
            prompt_question, fitted = self._fit_prompt(run, effective_settings, phase)
            selected = fitted.context_chunks
            self._remember_prompt_passages(selected)
            generator = self._answer_generator(run, effective_settings)

            # Nothing to answer from: the canned answer makes no LLM call, so it must not
            # queue behind another question's generation at a local model — nor must an
            # answer the prompt cache already holds.
            if selected and not _reply_known(
                generator,
                answer_messages(
                    prompt_question.strip(),
                    within_limit(selected, int(effective_settings.max_context_chunks)),
                    fitted.history or None,
                    effective_settings,
                    weak_matches=phase.below_min_score,
                ),
                effective_settings,
            ):
                slot = drain(wait_for_model(effective_settings, should_stop))
                if should_stop is not None and should_stop():
                    raise QuestionAbandoned
            generate_start = time.monotonic()
            reset_finish_reason()
            grounded = generate_grounded_answer(
                query=prompt_question,
                context_chunks=selected,
                # AUTO_CONTINUE_MAX, as on the stream: a cut-off answer is continued.
                generator=(
                    AutoContinuing(generator, int(effective_settings.auto_continue_max))
                    if effective_settings.auto_continue_max
                    else generator
                ),
                settings=effective_settings,
                history=fitted.history or None,
                weak_matches=phase.below_min_score,
            )
            # generate_grounded_answer runs the zero-citation retry internally, so the
            # block just timed covers two LLM calls when it fired. Split it back out so
            # generate_ms means the same thing here as it does on the streaming path.
            generate_ms = (time.monotonic() - generate_start) * 1000 - grounded.citation_retry_ms
            # The last call made the answer: the citation retry's when it fired.
            truncated = stopped_at_token_limit()
            hop_query = (
                second_hop_query(retrieval_query, selected)
                if effective_settings.insufficient_context_second_hop
                and selected
                and not (run.narrow is not None and run.narrow.chunk_ids)
                and status_of(grounded.answer, grounded.sources, selected) == "insufficient_context"
                else None
            )
            if hop_query is not None:
                try:
                    hop_phase = self._retrieve_for_answer(
                        retrieval_query,
                        effective_settings,
                        run.overrides,
                        filenames,
                        tags,
                        should_stop,
                        narrow=run.narrow,
                        expansion=([], 0.0),
                        parts=([retrieval_query, hop_query], 0.0),
                    )
                    hop_phase = with_rows(hop_phase, run.register, effective_settings)
                    hop_question, hop_fitted = self._fit_prompt(run, effective_settings, hop_phase)
                    seen = {chunk.point_id for chunk in selected}
                    if any(chunk.point_id not in seen for chunk in hop_fitted.context_chunks):
                        if slot is None:
                            slot = drain(wait_for_model(effective_settings, should_stop))
                        hop_start = time.monotonic()
                        reset_finish_reason()
                        hop = generate_grounded_answer(
                            query=hop_question,
                            context_chunks=hop_fitted.context_chunks,
                            generator=generator,
                            settings=effective_settings,
                            history=hop_fitted.history or None,
                            weak_matches=hop_phase.below_min_score,
                        )
                        hop_status = status_of(hop.answer, hop.sources, hop_fitted.context_chunks)
                        logger.info("Second hop for an uncovered question: %s", hop_status)
                        if hop_status == "answered":
                            phase, fitted, selected, grounded = (
                                hop_phase,
                                hop_fitted,
                                hop_fitted.context_chunks,
                                hop,
                            )
                            # The answer returned is the hop's: its call's time and finish.
                            generate_ms = (
                                time.monotonic() - hop_start
                            ) * 1000 - hop.citation_retry_ms
                            truncated = stopped_at_token_limit()
                except QuestionAbandoned:
                    raise
                except Exception as exc:  # noqa: BLE001
                    # Best effort: the first answer is finished, and stands, whether the
                    # model failed or the search did.
                    logger.warning("Second hop failed; the first answer is kept: %r", exc)
                    note_degraded()
                # _fit_prompt recorded the hop's passages on the run: the trace (and an
                # error's) describes the answer returned.
                run.phase, run.fitted = phase, fitted
            timings = self._phase_timings(
                phase,
                total_start=run.started,
                condense_ms=condense_ms,
                generate_ms=generate_ms,
                citation_retry_ms=grounded.citation_retry_ms,
            )
        except Exception as exc:
            if slot is not None:
                slot.release()
            # Traces are readable with the read-only key: the same rule as a response
            # body, so no internal detail.
            self._store_error_trace(run, public_error_message(exc))
            raise

        # The answer's usage: everything up to it (condense, expansion, the answer and
        # its citation retry), as the stream's `done` reports it. Follow-up tokens are
        # still counted in the token and cost metrics.
        usage = usage_totals()
        cost_usd = answer_cost_usd(effective_settings, usage)
        try:
            status = self._scoped_status(
                status_of(grounded.answer, grounded.sources, selected),
                run,
                effective_settings,
            )
            wants_followups = effective_settings.followups_enabled and status == "answered"
            if wants_followups and someone_is_waiting(effective_settings):
                # Suggestions give way to a question waiting for the local model. The
                # answer isn't cached then, or it would be replayed without them.
                wants_followups = False
                note_degraded()
            followups = (
                generate_followups(
                    question.strip(),
                    grounded.answer,
                    _cited_chunks(grounded.sources, selected),
                    generator,
                    effective_settings,
                )
                if wants_followups
                else []
            )
        finally:
            if slot is not None:
                slot.release()
        if wants_followups:
            # The response waited for them (even when none came back), so the total does.
            timings = replace(timings, total_ms=(time.monotonic() - run.started) * 1000)
        # The prompt is the one captured from generation, not rebuilt here: a second
        # build_grounded_messages call would agree today but is a re-derivation that
        # can drift, and it could never reproduce the citation-retry continuation that
        # actually produced the answer when grounded.citation_retry_used is set.
        self._store_finished_trace(
            run,
            effective_settings,
            phase,
            status=trace_status(status),
            selected=selected,
            context_budget_dropped_ids=fitted.dropped_point_ids,
            prompt_messages=grounded.prompt_messages or None,
            answer=grounded.answer,
            cited_source_numbers=[source.source_number for source in grounded.sources],
            timings=timings,
            citation_retry_used=grounded.citation_retry_used,
            citation_backfilled=grounded.citation_backfilled,
            unsupported_claims=grounded.unsupported_claims,
            unsupported_numbers=grounded.unsupported_numbers,
            prompt_cached=self._prompt_cached(run),
            prompt_cut=was_prompt_cut(),
            usage=usage,
            answer_status=status,
            truncated=truncated,
            dropped_history_messages=fitted.dropped_history_messages,
        )
        return replace(
            grounded,
            timings=timings,
            trace_id=run.trace_id,
            answer_status=status,
            top_rerank_score=_top_rerank_score(phase),
            weak_matches=phase.below_min_score,
            truncated=truncated,
            passages_left_out=_picked_left_out(run.narrow, selected),
            register=run.register_use,
            followups=followups,
            usage=usage,
            cost_usd=cost_usd,
            prompt_cached=self._prompt_cached(run),
            prompt_cut=was_prompt_cut(),
            retrieval_query=run.condensed_question or None,
        )

    def _log_hit(
        self,
        hit: CachedAnswer,
        question: str,
        mode: TraceMode,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        overrides: AnswerOverrides | None,
    ) -> None:
        log_served(
            self._trace_store,
            served_query(
                hit,
                question=question,
                mode=mode,
                workspace=workspace_of(self._settings),
                filenames=filenames,
                tags=tags,
                narrowing=narrowing_record((overrides or AnswerOverrides()).narrow),
            ),
        )

    def _answer_generator(self, run: AnswerRun, settings: AppSettings) -> ChatGenerator:
        """The generator for ``run``'s answer, citation retry and follow-ups: through the
        prompt cache (PROMPT_CACHE_SIZE) unless it is off. A Regenerate reuses nothing
        but stores its reply over the one it replaces."""

        cache = shared_prompt_cache(settings)
        run.generator = (
            CachingGenerator(self._generator, cache, lookup=run.use_memo)
            if cache is not None
            else self._generator
        )
        return run.generator

    @staticmethod
    def _prompt_cached(run: AnswerRun) -> bool:
        return isinstance(run.generator, CachingGenerator) and run.generator.answer_reused

    def _start_run(
        self,
        question: str,
        overrides: AnswerOverrides | None,
        filenames: Sequence[str] | None,
        tags: Sequence[str] | None,
        mode: TraceMode,
    ) -> AnswerRun:
        return AnswerRun(
            question=question,
            overrides=overrides or AnswerOverrides(),
            filenames=filenames,
            tags=tags,
            mode=mode,
            trace_id=str(uuid.uuid4()) if self._trace_store is not None else None,
            started=time.monotonic(),
        )

    def _word_list(self, question: str, condensed: str | None = None) -> ExpandedQuestion:
        """The word-list entries a question (or its rewrite) uses: this workspace's, or
        those of every workspace an answer spans."""

        text = f"{question}\n{condensed}" if condensed else question
        found: dict[str, GlossaryEntry] = {}
        for settings in [spanned for _, spanned in self._spanned] or [self._settings]:
            for entry in glossary.expanded(text, settings).matched:
                found.setdefault(entry.term.casefold(), entry)
        return ExpandedQuestion(text, tuple(found.values()))

    def _word_list_note(self, question: str, condensed: str | None) -> str:
        return self._word_list(question, condensed).note

    def _word_list_terms(self, question: str, condensed: str | None) -> list[str]:
        # Read by TraceRecording, which sits under this class.
        matched = self._word_list(question, condensed).matched
        return [f"{entry.term}: {entry.meaning}" for entry in matched]

    def _with_calculation(
        self,
        run: AnswerRun,
        settings: AppSettings,
        phase: RetrievalPhase,
        should_stop: Callable[[], bool] | None,
    ) -> Generator[StreamEvent, None, None]:
        """SPREADSHEET_CALCULATIONS: the figure the question asks for, worked out over
        the whole sheet its best spreadsheet passage is from, left on ``run`` for
        ``_fit_prompt``. Whatever goes wrong, the question gets its normal answer."""

        question = run.condensed_question or run.question
        if (
            not settings.spreadsheet_calculations
            or self._raw_stores is None
            # Pages or passages picked: a whole sheet is more than was asked about.
            or run.narrow is not None
            or not asks_for_calculation(question)
        ):
            return
        chunk = next(
            (
                chunk
                for chunk in phase.context_chunks[: int(settings.max_context_chunks)]
                if is_spreadsheet(chunk.filename)
            ),
            None,
        )
        if chunk is None:
            return
        try:
            content = self._original_now(chunk.workspace, chunk.filename)
            if content is None:
                return
            yield {"type": "stage", "stage": "calculating"}
            sheets = over_tables(describe_over, chunk.filename, content, settings)
            slot = yield from wait_for_model(settings, should_stop)
            try:
                query = plan_calculation(
                    question, chunk.filename, sheets, self._generator, settings
                )
            finally:
                slot.release()
            if query is None:
                return
            work_out = partial(calculate_over, query, max_groups=MAX_GROUPS_ASKED)
            result = over_tables(work_out, chunk.filename, content, settings)
        except QuestionAbandoned:
            raise
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, (DocumentError, OSError)) and not isinstance(
                exc, (ConnectionError, TimeoutError)
            ):
                # The file itself: the same the next time.
                logger.info("No calculation for this question: %s", exc)
                return
            # The model or the vector store: it may be back for the next question.
            logger.warning("The calculation failed; the question is answered without: %r", exc)
            note_degraded()
            return
        # Nothing matched: a condition the sheet doesn't have, not a total of zero.
        if result.rows_used == 0:
            return
        run.calculation = (
            (chunk.workspace, chunk.filename, result.page),
            as_calculation(result),
        )

    def _with_register(
        self,
        run: AnswerRun,
        settings: AppSettings,
        should_stop: Callable[[], bool] | None,
    ) -> Generator[StreamEvent, None, None]:
        """REGISTER_ANSWERS: what a register of the workspace says on a question about
        several documents, left on ``run`` for ``with_rows``. Whatever goes wrong, the
        question gets its normal answer."""

        question = run.condensed_question or run.question
        if (
            not settings.register_answers
            # Pages or passages picked, or several workspaces: not one table's documents.
            or run.narrow is not None
            or self._spanned
            or run.calculation is not None
            or not asks_about_several(question)
        ):
            return
        store = register_store(settings.register_store_path)
        if store is None:
            return
        try:
            tables = tables_in_scope(
                store,
                workspace_of(settings),
                self._repository.filename_metadata(settings),
                run.filenames,
                run.tags,
            )
            if not tables:
                return
            yield {"type": "stage", "stage": "reading_register"}
            slot = yield from wait_for_model(settings, should_stop)
            try:
                plan = plan_register(
                    question, tables, self._generator, settings, datetime.now().date()
                )
            finally:
                slot.release()
            if plan is None:
                return
            rows = next(rows for register, rows in tables if register is plan.register)
            run.register = answer_from(
                plan, rows, partial(find_passages, self._repository, settings)
            )
        except QuestionAbandoned:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("The register couldn't be asked; answered without: %r", exc)
            note_degraded()

    def _original_now(self, workspace: str | None, filename: str) -> bytes | None:
        """The stored original of a document, when it is the one indexed now."""

        settings = self._settings_in(workspace)
        store = self._raw_stores(settings) if self._raw_stores is not None else None
        content = store.read(filename) if store is not None else None
        if content is None:
            logger.info("No calculation: the original of the spreadsheet isn't kept.")
            return None
        indexed = self._repository.content_sha256_of(settings, filename)
        if indexed is not None and indexed != hashlib.sha256(content).hexdigest():
            logger.info("No calculation: the stored spreadsheet isn't the one indexed.")
            return None
        return content

    def recalculated(self, filename: str, query: TableQuery) -> Calculation | None:
        """An answer's calculation done again over the document as it is now; None when
        it can't be."""

        try:
            content = self._original_now(None, filename)
            if content is None:
                return None
            work_out = partial(calculate_over, query, max_groups=MAX_GROUPS_ASKED)
            result = over_tables(work_out, filename, content, self._settings)
        except (DocumentError, OSError) as exc:
            logger.info("The calculation can't be repeated: %s", exc)
            return None
        return as_calculation(result)

    def _prompt_question(self, question: str, condensed: str | None) -> str:
        """The question as the answering prompt puts it: with a follow-up's rewrite and
        the word list's note."""

        prompt_question = _with_interpretation(question.strip(), condensed)
        if note := self._word_list_note(question, condensed):
            prompt_question = f"{prompt_question}\n{note}"
        return prompt_question

    def _fit_prompt(
        self, run: AnswerRun, settings: AppSettings, phase: RetrievalPhase
    ) -> tuple[str, FittedPrompt]:
        """The question as the answering prompt puts it, and what of the passages and
        history fits the window."""

        prompt_question = self._prompt_question(run.question, run.condensed_question)
        fitted = fit_prompt_to_context_window(
            prompt_question,
            _calculated(
                within_limit(phase.context_chunks, int(settings.max_context_chunks)),
                run.calculation,
            ),
            _clip_earlier_answers(run.history, settings),
            settings,
            weak_matches=phase.below_min_score,
        )
        run.phase, run.fitted = phase, fitted
        return prompt_question, fitted

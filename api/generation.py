"""Grounded answer generation.

The LLM client (``api.llm``), prompt building (``api.prompting``) and citation handling
(``api.citations``) live in their own modules; their public names are re-exported here,
where callers have always imported them from.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from api.citations import (
    CITATION_EXCERPT_MAX_CHARS,
    CITATION_RETRY_REMINDER,
    CitationOutcome,
    CitationSpan,
    SourceCitation,
    attach_spans,
    citation_from_dict,
    cited_numbers,
    cited_sources,
    finalize_citations,
    needs_citation_retry,
    retry_uncited_answer,
    source_citations,
    unsupported_claims,
    unsupported_numbers,
    will_call_llm_for_citations,
    will_retry_citations,
)
from api.llm import (
    ChatGenerator,
    ChatMessage,
    CompletionClient,
    GenerationConfigError,
    GenerationError,
    LiteLLMGenerator,
    completion_model_and_kwargs,
    effective_max_tokens,
    extract_completion_text,
    extract_delta_text,
    read_value,
    redact_url,
    supports_reasoning,
)
from api.metrics import unsupported_claims_total, unsupported_numbers_total
from api.prompting import (
    CONDENSE_SYSTEM_PROMPT,
    EXPANSION_SYSTEM_PROMPT,
    INSUFFICIENT_CONTEXT_ANSWER,
    FittedPrompt,
    build_condense_messages,
    build_expansion_messages,
    build_grounded_messages,
    context_window_tokens,
    estimate_prompt_tokens,
    fit_prompt_to_context_window,
    format_context_chunk,
    generate_followups,
    generate_query_variants,
    insufficient_context_answer,
    needs_condense,
    with_answer_language,
)
from api.register_use import RegisterUse
from api.reranking import RerankedChunk, within_limit
from api.retrieval import RetrievalError
from api.settings import AppSettings

__all__ = [
    "CITATION_EXCERPT_MAX_CHARS",
    "CITATION_RETRY_REMINDER",
    "CONDENSE_SYSTEM_PROMPT",
    "ChatGenerator",
    "ChatMessage",
    "CitationOutcome",
    "CitationSpan",
    "CompletionClient",
    "EXPANSION_SYSTEM_PROMPT",
    "FittedPrompt",
    "GenerationConfigError",
    "GenerationError",
    "GroundedAnswer",
    "INSUFFICIENT_CONTEXT_ANSWER",
    "insufficient_context_answer",
    "LiteLLMGenerator",
    "SourceCitation",
    "StageTimings",
    "answer_messages",
    "attach_spans",
    "build_condense_messages",
    "build_expansion_messages",
    "build_grounded_messages",
    "citation_from_dict",
    "cited_numbers",
    "cited_sources",
    "completion_model_and_kwargs",
    "context_window_tokens",
    "effective_max_tokens",
    "estimate_prompt_tokens",
    "extract_completion_text",
    "extract_delta_text",
    "finalize_citations",
    "finish_answer",
    "fit_prompt_to_context_window",
    "format_context_chunk",
    "generate_followups",
    "generate_grounded_answer",
    "generate_query_variants",
    "needs_citation_retry",
    "needs_condense",
    "read_value",
    "redact_url",
    "retry_uncited_answer",
    "source_citations",
    "supports_reasoning",
    "will_call_llm_for_citations",
    "will_retry_citations",
]


@dataclass(frozen=True)
class StageTimings:
    """Wall-clock time spent in each pipeline stage, for latency observability."""

    embed_ms: float
    search_ms: float
    # Cross-encoder scoring plus the diversity filter. Neighbour expansion used to be
    # folded in here, which hid a per-question Qdrant round trip inside "rerank".
    rerank_ms: float
    generate_ms: float
    total_ms: float
    # 0.0 when there was no history to condense, or condense was disabled.
    condense_ms: float = 0.0
    # LLM generation of alternative query phrasings, which happens BEFORE embedding.
    # 0.0 when multi-query expansion is disabled (the default) or produced no variants.
    # Named for what it measures: the old `expand_ms` read as context expansion, which
    # is a different stage at a different point in the pipeline (below).
    query_expansion_ms: float = 0.0
    # Neighbour/context expansion after rerank (small-to-big retrieval). 0.0 when
    # context_neighbor_radius is 0.
    context_expansion_ms: float = 0.0
    # The zero-citation retry's own LLM round trip (see finalize_citations). 0.0 when
    # it didn't fire. Held apart from generate_ms because the two response modes used
    # to disagree about it: the sync path ran finalize_citations inside the block
    # generate_ms measures, while the streaming path ran it after generate_ms was
    # already stamped — so a retry silently inflated generate_ms in one mode and
    # vanished into the unaccounted total_ms remainder in the other. Now generate_ms
    # means "the first generation call" in both, and this is the retry.
    citation_retry_ms: float = 0.0
    # Part of rerank_ms spent queued behind another question's forward pass (the
    # reranker scores one question at a time). 0.0 when nothing was ahead of it.
    rerank_wait_ms: float = 0.0
    # From the start of the request to the first streamed answer token: what the user
    # actually waits for. 0.0 on /questions (nothing streams) and on cached answers.
    first_token_ms: float = 0.0


@dataclass(frozen=True)
class GroundedAnswer:
    """Generated answer and the sources made available to the model."""

    answer: str
    sources: list[SourceCitation]
    timings: StageTimings | None = None
    trace_id: str | None = None
    # Served from api.answer_cache rather than generated for this request.
    cached: bool = False
    # citations.answer_status: "answered", "uncited", "insufficient_context" or
    # "no_context".
    answer_status: str = "answered"
    # The provider stopped at the token limit (finish_reason "length"): the answer is
    # cut off mid-way. Only as reliable as the provider's finish_reason.
    truncated: bool = False
    # (prompt, completion) tokens the provider reported for the answer's calls (the
    # citation retry included); None when it reported none, and on a cache hit.
    usage: tuple[int, int] | None = None
    # What that usage cost at the hosted model's list price (llm.usage_cost_usd); None
    # for local providers, unlisted models and cache hits.
    cost_usd: float | None = None
    # The best cross-encoder score (0-1) among the candidates, kept or not. None when
    # retrieval found nothing to score.
    top_rerank_score: float | None = None
    # Nothing cleared rerank_min_score: the answer was given from the closest passages
    # (rerank_fallback_count), which the model was told match only weakly.
    weak_matches: bool = False
    # True when the answer initially lacked citations and a stricter retry supplied
    # them (see needs_citation_retry / retry_uncited_answer).
    citation_retry_used: bool = False
    # The answer cited nothing and citations were added by matching its sentences to
    # the sources (citations.backfill_citations), not by the model.
    citation_backfilled: bool = False
    unsupported_claims: int = 0
    # Citing sentences stating a number none of their cited passages contains.
    unsupported_numbers: int = 0
    # The reply came from the prompt cache (PROMPT_CACHE_SIZE): no LLM call was made.
    prompt_cached: bool = False
    # The provider read far less of the prompt than was sent: cut to fit its context
    # window, grounding rules first (raise OLLAMA_NUM_CTX).
    prompt_cut: bool = False
    # What was searched when it differs from the question: a follow-up's rewrite.
    retrieval_query: str | None = None
    # Passages the question picked (chunk_ids) that the prompt had no room for: past
    # max_context_chunks (or the reranker's candidates), or cut to fit the window.
    passages_left_out: int = 0
    # What a register said on the question (REGISTER_ANSWERS).
    register: RegisterUse | None = None
    # Wall-clock of that retry's LLM call, 0.0 when it didn't fire. Carried out so the
    # pipeline can subtract it from the block it measures as generate_ms — the retry
    # happens inside generate_grounded_answer, but it is not generation.
    citation_retry_ms: float = 0.0
    # The exact message list of the call that produced `answer` — the retry's
    # continuation when citation_retry_used is True. Carried out so tracing records what
    # was really sent instead of re-deriving a prompt that may not be the one used.
    # Never surfaced through the HTTP response (see api/schemas's QuestionResponse), only
    # through the debug trace.
    prompt_messages: list[ChatMessage] = field(default_factory=list)
    # Suggested follow-up questions (FOLLOWUPS_ENABLED); empty when off or none came.
    followups: list[str] = field(default_factory=list)


def answer_messages(
    query: str,
    context_chunks: Sequence[RerankedChunk],
    history: Sequence[ChatMessage] | None,
    settings: AppSettings,
    *,
    weak_matches: bool = False,
) -> list[ChatMessage]:
    """The answering prompt both response modes send (ANSWER_LANGUAGE applied)."""

    return with_answer_language(
        build_grounded_messages(
            query,
            context_chunks,
            history,
            weak_matches=weak_matches,
            paraphrases=bool(settings.answer_paraphrases),
        ),
        settings,
    )


def finish_answer(
    messages: Sequence[ChatMessage],
    answer: str,
    context_chunks: Sequence[RerankedChunk],
    generator: ChatGenerator,
    settings: AppSettings,
    *,
    weak_matches: bool = False,
    scored: bool = True,
    question: str = "",
) -> tuple[CitationOutcome, list[SourceCitation]]:
    """Citations for a generated ``answer``: filtered to the sources it cites, added
    when it cites none (backfill, then the LLM retry; CITATION_RETRY_MODE), and each
    cited source's supporting span attached. Shared by both response modes, so what
    makes an answer cited can't drift between them. ``question``: what was asked, for
    the years an answer may repeat (``citations.unsupported_numbers``)."""

    all_sources = source_citations(context_chunks, scored=scored)
    outcome = finalize_citations(
        messages,
        answer,
        all_sources,
        generator,
        settings,
        weak_matches=weak_matches,
        context_chunks=context_chunks,
    )
    outcome = replace(
        outcome,
        unsupported_claims=unsupported_claims(outcome.answer, context_chunks),
        unsupported_numbers=unsupported_numbers(outcome.answer, context_chunks, question),
    )
    if outcome.unsupported_claims:
        unsupported_claims_total.inc(outcome.unsupported_claims)
    if outcome.unsupported_numbers:
        unsupported_numbers_total.inc(outcome.unsupported_numbers)
    return outcome, attach_spans(outcome.answer, outcome.cited, context_chunks)


def generate_grounded_answer(
    query: str,
    context_chunks: Sequence[RerankedChunk],
    generator: ChatGenerator,
    settings: AppSettings,
    history: Sequence[ChatMessage] | None = None,
    *,
    weak_matches: bool = False,
) -> GroundedAnswer:
    """Generate a grounded answer from reranked context chunks. ``weak_matches``: none
    of them cleared rerank_min_score, and the prompt says so."""

    normalized_query = query.strip()
    if not normalized_query:
        raise RetrievalError("Query text is required.")

    selected_chunks = within_limit(context_chunks, int(settings.max_context_chunks))
    if not selected_chunks:
        return GroundedAnswer(answer=insufficient_context_answer(settings), sources=[])

    messages = answer_messages(
        normalized_query, selected_chunks, history, settings, weak_matches=weak_matches
    )
    answer = generator.complete(messages, settings).strip()
    if not answer:
        raise GenerationError("Generation provider returned an empty answer.")

    outcome, cited = finish_answer(
        messages,
        answer,
        selected_chunks,
        generator,
        settings,
        weak_matches=weak_matches,
        question=normalized_query,
    )
    return GroundedAnswer(
        answer=outcome.answer,
        sources=cited,
        citation_retry_used=outcome.retry_used,
        citation_backfilled=outcome.backfilled,
        unsupported_claims=outcome.unsupported_claims,
        unsupported_numbers=outcome.unsupported_numbers,
        citation_retry_ms=outcome.retry_ms,
        prompt_messages=outcome.prompt_messages,
    )

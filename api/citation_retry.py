"""The one-shot retry of an uncited answer, the backfill of markers a model left out,
and ``finalize_citations``, which runs them in the configured order."""

from __future__ import annotations

import functools
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

from api.chunking import sentence_spans
from api.citation_checks import (
    CJK_RUN_RE,
    _best_span,
    _span_index,
    claim_words,
)
from api.citation_markers import (
    SourceCitation,
    cited_numbers,
    cited_sources,
    normalize_citation_markers,
)
from api.citation_refusals import (
    _declines,
    needs_citation_retry,
    opens_with_a_refusal,
)
from api.llm import (
    ChatGenerator,
    ChatMessage,
    GenerationError,
    is_local_provider,
    last_finish_reason,
    note_degraded,
    reset_finish_reason,
)
from api.metrics import citation_backfills_total, citation_retries_total
from api.prompting import (
    CHARS_PER_TOKEN_ESTIMATE,
    clip_text,
    clip_to_weight,
    effective_prompt_budget,
    estimate_prompt_tokens,
)
from api.reranking import RerankedChunk
from api.settings import AppSettings

logger = logging.getLogger(__name__)

CITATION_RETRY_REMINDER = (
    "Your previous answer included no [n] citation markers. Rewrite it, keeping the "
    "same substance, and cite the specific numbered sources that support each claim "
    "(for example [1], [2]). If the context does not actually support an answer, say "
    "the provided documents do not contain enough information."
)


# Below this much of the first answer, a retry has too little to rewrite: skipped.
_MIN_RETRY_ANSWER_TOKENS = 64


def retry_messages(
    prompt_messages: Sequence[ChatMessage], first_answer: str, settings: AppSettings
) -> list[ChatMessage] | None:
    """The retry's continuation of the grounded prompt, fitted to the context window
    and PROMPT_TOKEN_BUDGET (``effective_prompt_budget``), as the first prompt was.

    The prompt was fitted with room for one answer; the retry adds that answer and a
    reminder on top, which could run past the window, and a local model then silently
    drops the *front* of the prompt — the grounding rules. Over budget, the history
    goes first (``[system, *history, user]``: the sources are in the last message, so
    their numbering is untouched), then the first answer is clipped; when even that
    leaves too little of it, None (no retry). An unknown window changes nothing.
    """

    def build(head: Sequence[ChatMessage], answer: str) -> list[ChatMessage]:
        return [
            *head,
            {"role": "assistant", "content": answer},
            {"role": "user", "content": CITATION_RETRY_REMINDER},
        ]

    messages = build(prompt_messages, first_answer)
    budget = effective_prompt_budget(settings)
    if budget is None or estimate_prompt_tokens(messages) <= budget:
        return messages
    head = (
        [*prompt_messages[:1], *prompt_messages[-1:]]
        if len(prompt_messages) > 2
        else list(prompt_messages)
    )
    messages = build(head, first_answer)
    if estimate_prompt_tokens(messages) <= budget:
        return messages
    spare = budget - estimate_prompt_tokens(build(head, ""))
    if spare < _MIN_RETRY_ANSWER_TOKENS:
        return None
    # clip_text may add one character ("…"); clipped by weight, so a CJK answer fits too.
    clipped = clip_text(
        clip_to_weight(first_answer, spare * CHARS_PER_TOKEN_ESTIMATE - 1),
        spare * CHARS_PER_TOKEN_ESTIMATE - 1,
    )
    if clipped != first_answer and not clipped.endswith("…"):
        clipped = f"{clipped}…"
    return build(head, clipped)


def retry_uncited_answer(
    prompt_messages: Sequence[ChatMessage],
    first_answer: str,
    generator: ChatGenerator,
    settings: AppSettings,
    source_count: int,
) -> tuple[str, list[ChatMessage]] | None:
    """One-shot retry that reminds the model to cite.

    Returns ``(cited_answer, messages_actually_sent)``, or None when the retry fails or
    still cites none of the ``source_count`` sources — in which case the caller keeps
    the original answer. Never loops.

    Takes the already-built grounded prompt rather than rebuilding it from
    ``query``/``context_chunks``/``history``: the retry must continue the *same*
    conversation the first answer came from, and reconstructing it here was a second
    derivation that could silently drift from the one generation actually used.
    """

    messages = retry_messages(prompt_messages, first_answer, settings)
    if messages is None:
        logger.info(
            "Skipped the citation retry: the continuation would not fit the context window."
        )
        return None
    citation_retries_total.inc()
    try:
        retried = normalize_citation_markers(generator.complete(messages, settings).strip())
    except GenerationError:
        note_degraded()
        return None
    if not cited_numbers(strip_echoed_source_headers(retried), source_count):
        return None
    return retried, messages


@dataclass(frozen=True)
class CitationOutcome:
    """Result of citation filtering, including what actually produced the answer.

    ``prompt_messages`` is the message list of the call the returned ``answer`` came
    from — the retry's continuation when ``retry_used`` is True, the original prompt
    otherwise. Traces record this rather than the first prompt, so a debug trace can
    never show a prompt the model was not asked.
    """

    answer: str
    cited: list[SourceCitation]
    retry_used: bool
    prompt_messages: list[ChatMessage]
    # Wall-clock of the retry's LLM round trip, 0.0 when it didn't fire. Measured here
    # rather than by the callers because this is the only place that knows whether the
    # call happened at all — and it happens in both response modes.
    retry_ms: float = 0.0
    # The citations were added by backfill_citations, not written by the model.
    backfilled: bool = False
    # Citing sentences none of whose sources holds a passage they rest on (no span
    # matched): a number to watch, not a verdict on the citation (finish_answer).
    unsupported_claims: int = 0
    # Citing sentences stating a number none of their cited passages contains.
    unsupported_numbers: int = 0


def _citation_steps(settings: AppSettings) -> tuple[bool, bool]:
    """Whether an uncited answer is backfilled, and whether it gets the LLM retry
    (CITATION_RETRY_MODE; CITATION_RETRY_ENABLED=false turns both off)."""

    mode = settings.citation_retry_mode
    if not settings.citation_retry_enabled or mode == "off":
        return False, False
    if mode == "llm":
        return False, True
    if mode == "backfill":
        return True, False
    return is_local_provider(settings), True


def will_retry_citations(
    answer: str,
    all_sources: Sequence[SourceCitation],
    settings: AppSettings,
    *,
    weak_matches: bool = False,
) -> bool:
    """Whether ``finalize_citations`` will try to add citations to this answer.

    Split out so the streaming path can announce the retry *before* it blocks, without
    restating the condition — two copies would drift the first time either changed.

    ``weak_matches``: the prompt told the model to decline *without citing* when the
    nearest passages don't answer, so a refusal there is what was asked for — the retry
    asked for citations on it and cost a second generation for nothing.
    """

    if weak_matches:
        sentences = [answer[start:end] for start, end in sentence_spans(answer)]
        if sentences and opens_with_a_refusal(sentences[0]):
            return False
    return (
        not cited_sources(answer, all_sources)
        and any(_citation_steps(settings))
        and needs_citation_retry(answer, len(all_sources))
    )


def will_call_llm_for_citations(
    answer: str,
    all_sources: Sequence[SourceCitation],
    settings: AppSettings,
    *,
    weak_matches: bool = False,
    context_chunks: Sequence[RerankedChunk] | None = None,
) -> bool:
    """Whether ``finalize_citations`` will make the LLM retry call: it will add
    citations, and backfilling (when it applies) won't find them. The stream announces
    the call before it blocks; a backfill takes no noticeable time."""

    # Judged on the text finalize_citations judges: a marker that only appears in an
    # echoed source header line is stripped there, and would hide the retry here.
    answer = strip_echoed_source_headers(answer)
    if not will_retry_citations(answer, all_sources, settings, weak_matches=weak_matches):
        return False
    backfill, llm_retry = _citation_steps(settings)
    if backfill and context_chunks:
        filled = backfill_citations(answer, context_chunks)
        if filled is not None and cited_sources(filled, all_sources):
            return False
    return llm_retry


# Backfilling cites on the match alone, so its bar is above the span highlighter's:
# most of a sentence's content words, and at least three of them, in one source.
BACKFILL_MIN_SHARED_WORDS = 3
BACKFILL_MIN_COVERAGE = 0.5
# Where a marker would break the Markdown: a code block, and a table's header (with the
# rule under it, which must stay as it is for the table to be one).
_NO_MARKERS_RE = re.compile(
    r"^[ \t]*(?P<fence>```|~~~).*?(?:^[ \t]*(?P=fence)|\Z)"
    # (Each cell's spaces can be read one way only: two ways per blank cell took minutes on
    # a row of them.)
    r"|^[^\n|]*\|[^\n]*\n[ \t]*(?:\|[ \t]*)?:?-+:?[ \t]*(?:\|[ \t]*(?::?-+:?[ \t]*)?)+$",
    re.MULTILINE | re.DOTALL,
)
# The end of a table row: its marker goes inside the last cell, not after it.
_ROW_END_RE = re.compile(r"[.!?]*\s*\|\s*$")
_SENTENCE_END_RE = re.compile(r"[.!?。！？]+[\"'”’)\]]*\s*$")


def backfill_citations(answer: str, chunks: Sequence[RerankedChunk]) -> str | None:
    """``answer`` with ``[n]`` added to each sentence a source plainly states, or None
    when no sentence matched one (or the answer already cites).

    The LLM citation retry is a second full generation — about a minute on a local
    model — to add markers to an answer that is usually right. Here each sentence is
    matched against the prompt's sources the way citation spans are (content words,
    spelled-out numbers as digits, one or two adjacent source sentences) and gets the
    best one's number. A sentence saying the sources lack something is left alone.
    """

    if not chunks or cited_numbers(answer, len(chunks)):
        return None
    # Asked twice per answer (will_call_llm_for_citations, then finalize_citations).
    return _backfill(answer, tuple(chunk.expanded_text or chunk.text for chunk in chunks))


@functools.lru_cache(maxsize=16)
def _backfill(answer: str, texts: tuple[str, ...]) -> str | None:
    sources = [_span_index(text) for text in texts]
    pieces: list[str] = []
    last = 0
    matched = False
    kept_as_is = [found.span() for found in _NO_MARKERS_RE.finditer(answer)]
    for start, end in sentence_spans(answer):
        if any(start < last_kept and first < end for first, last_kept in kept_as_is):
            continue
        sentence = answer[start:end]
        claim = claim_words(sentence)
        if len(claim) < BACKFILL_MIN_SHARED_WORDS or _declines(sentence):
            continue
        best: tuple[tuple[float, int, int], int] | None = None
        for number, source_index in enumerate(sources, start=1):
            found = _best_span(claim, source_index)
            if found is None:
                continue
            coverage = found[0][0]
            if (
                coverage < BACKFILL_MIN_COVERAGE
                or coverage * len(claim) < BACKFILL_MIN_SHARED_WORDS
            ):
                continue
            # At least one shared word that says something: a number or a word of four
            # or more letters, not only short words a stopword list missed.
            shared = claim & source_index.words(found[1], found[2])
            if not any(
                word.isdigit() or len(word) >= 4 or CJK_RUN_RE.fullmatch(word) for word in shared
            ):
                continue
            if best is None or found[0][0] > best[0][0]:
                best = (found[0], number)
        if best is None:
            continue
        ending = _ROW_END_RE.search(sentence) or _SENTENCE_END_RE.search(sentence)
        cut = start + (ending.start() if ending else len(sentence.rstrip()))
        pieces.append(answer[last:cut])
        pieces.append(f" [{best[1]}]")
        last = cut
        matched = True
    if not matched:
        return None
    pieces.append(answer[last:])
    return "".join(pieces)


# A line that copies a source's header from the prompt ("[1] filename=I-2.pdf; page=1-2;
# section=…"). The prompt says to cite inline and not to end with a references list;
# qwen2.5 appended one to answer after answer anyway, and it showed as a stray line.
_ECHOED_HEADER_RE = re.compile(r"^[ \t>*-]*(?:\[\d{1,6}\][ \t]*)+filename=[^\n]*(?:\n|$)", re.M)


# A header echoed inside a sentence, bracketed: "... March [ [1] filename=a.md; page=1;
# section=Leave ]." (qwen2.5, measured). Kept as its marker: its "page=1" read as a
# figure the passage doesn't state (unsupported_numbers), and the reader saw the header.
_INLINE_ECHOED_HEADER_RE = re.compile(r"\[[ \t]*((?:\[\d{1,6}\][ \t]*)+)filename=[^\]\n]*\]")


# Part of a source line put inside the marker: "[1, section=Vacation]", "[2; page=1;
# section=…]" (qwen2.5, live). Read as text, its "1" was a figure the passage doesn't
# state, the sentence went uncited, and the reader saw the header.
_FIELDS_IN_MARKER_RE = re.compile(
    r"\[(\d{1,6}(?:\s*,\s*\d{1,6})*)\s*[,;]\s*(?:filename|page|section)=[^\]\n]*\]"
)


def strip_echoed_source_headers(answer: str) -> str:
    """``answer`` without lines that repeat a source header, and with a header echoed
    inside a sentence cut back to its ``[n]`` marker; never emptied by it."""

    inline = _INLINE_ECHOED_HEADER_RE.sub(lambda m: m.group(1).strip(), answer)
    inline = _FIELDS_IN_MARKER_RE.sub(r"[\1]", inline)
    stripped = _ECHOED_HEADER_RE.sub("", inline).strip()
    return stripped or answer


def finalize_citations(
    prompt_messages: Sequence[ChatMessage],
    answer: str,
    all_sources: Sequence[SourceCitation],
    generator: ChatGenerator,
    settings: AppSettings,
    *,
    weak_matches: bool = False,
    context_chunks: Sequence[RerankedChunk] | None = None,
) -> CitationOutcome:
    """Filter ``answer`` to its cited sources, retrying once if none are cited.

    Shared by both response modes (sync ``generate_grounded_answer`` and the streaming
    path in ``RagPipeline.answer_stream``) so the retry-trigger condition can't drift
    between them. ``prompt_messages`` is the prompt that produced ``answer``; the
    returned outcome carries whichever prompt produced its final answer.

    The ``not cited`` guard is redundant with ``needs_citation_retry`` — that returns
    False whenever the answer contains any ``[n]`` marker, and ``cited`` is only
    non-empty when a marker matched — so it never changes the outcome. It's kept as a
    cheap, explicit statement of the intent ("only retry when we ended up with zero
    sources"). A marker citing only sources past the last one (``[9]`` with 3 sources)
    cites nothing, so such an answer takes the uncited path — backfill, or the retry.
    Its text is left alone: it may be the document's own bracketed number, quoted.

    ``context_chunks`` (the prompt's sources, in order) let an uncited answer be
    backfilled without an LLM call (CITATION_RETRY_MODE); ``weak_matches`` skips adding
    citations to a refusal the weak-match prompt asked to be uncited.
    """

    answer = normalize_citation_markers(strip_echoed_source_headers(answer))
    cited = cited_sources(answer, all_sources)
    final_messages = list(prompt_messages)
    retry_used = False
    retry_ms = 0.0
    backfill, llm_retry = _citation_steps(settings)
    if (
        backfill
        and context_chunks
        and will_retry_citations(answer, all_sources, settings, weak_matches=weak_matches)
    ):
        filled = backfill_citations(answer, context_chunks)
        if filled is not None and cited_sources(filled, all_sources):
            citation_backfills_total.inc()
            return CitationOutcome(
                answer=filled,
                cited=cited_sources(filled, all_sources),
                retry_used=False,
                prompt_messages=final_messages,
                backfilled=True,
            )
    if llm_retry and will_retry_citations(answer, all_sources, settings, weak_matches=weak_matches):
        # Timed around the call itself, not around the `if` — a retry that fails or
        # still comes back uncited cost just as much wall-clock as one that worked, and
        # attributing it to generate_ms is what made this stage invisible before.
        retry_start = time.monotonic()
        first_finish = last_finish_reason()
        retried = retry_uncited_answer(
            prompt_messages, answer, generator, settings, len(all_sources)
        )
        retry_ms = (time.monotonic() - retry_start) * 1000
        if retried is not None:
            answer, final_messages = retried
            answer = strip_echoed_source_headers(answer)
            cited = cited_sources(answer, all_sources)
            retry_used = True
        else:
            # The first answer stands, and so does how it ended (truncated or not).
            reset_finish_reason(first_finish)
    return CitationOutcome(
        answer=answer,
        cited=cited,
        retry_used=retry_used,
        prompt_messages=final_messages,
        retry_ms=retry_ms,
    )

"""Checking a text against the documents, sentence by sentence (``POST
/questions/verify``): for each sentence that claims something, the passage and the
words in it that support it — or that none does, or that the passage found states other
numbers. The same hybrid search and rerank a question uses, and the same span and
number checks an answer's citations get; no LLM call."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from api.calculation import Calculation
from api.citation_checks import (
    _LEADING_MARKERS_RE,
    claim_figures,
    figures_missing,
    figures_missing_across_languages,
)
from api.citations import (
    _ANSWER_SENTENCE_RE,
    _CITATION_RE,
    SPAN_MIN_SHARED_WORDS,
    SourceCitation,
    _best_span,
    _header_numbers,
    _source_numbers,
    _span_index,
    apart,
    cited_numbers,
    cjk_split,
    claim_words,
    only_declines,
)
from api.reranking import RerankedChunk
from api.text_language import in_another_language

VerifyStatus = Literal["supported", "numbers_differ", "unsupported", "no_claim", "other_language"]

# Sentences checked in one request (each is a search and a rerank).
MAX_VERIFY_SENTENCES = 20
# Sentences of an answer its self-check looks at: no search, so the whole of a long one.
MAX_SELF_CHECK_SENTENCES = 200
# Passages looked through for each sentence.
VERIFY_PASSAGES = 3


class Widener:
    """A passage's text with its neighbours (``one``), read once per passage. With
    ``many``, the passages a check is about to widen are read together
    (``prefetch``): each widened alone was a Qdrant read, up to a hundred one after
    another for one /questions/verify."""

    def __init__(
        self,
        one: Callable[[RerankedChunk], str],
        many: Callable[[Sequence[RerankedChunk]], Sequence[str]] | None = None,
    ) -> None:
        self._one = one
        self._many = many
        self._seen: dict[str, str] = {}

    def __call__(self, chunk: RerankedChunk) -> str:
        if chunk.chunk_id not in self._seen:
            self._seen[chunk.chunk_id] = self._one(chunk)
        return self._seen[chunk.chunk_id]

    def prefetch(self, chunks: Sequence[RerankedChunk]) -> None:
        if self._many is None:
            return
        unseen = list({c.chunk_id: c for c in chunks if c.chunk_id not in self._seen}.values())
        if len(unseen) < 2:
            return
        for chunk, text in zip(unseen, self._many(unseen), strict=True):
            self._seen[chunk.chunk_id] = text


def _prefetch(
    widen: Callable[[RerankedChunk], str] | None, chunks: Sequence[RerankedChunk]
) -> None:
    if isinstance(widen, Widener):
        widen.prefetch(chunks)


@dataclass(frozen=True)
class SentenceCheck:
    sentence: str
    status: VerifyStatus
    chunk: RerankedChunk | None = None
    quote: str | None = None
    # Numbers the sentence states that the passage found doesn't.
    missing_numbers: tuple[str, ...] = ()


# A sentence ended inside a bracket or quote: "(… [2].) You can ask …" was one
# sentence, checked against both sources and flagged. Only for checking: the citation
# code's own splitter (_ANSWER_SENTENCE_RE) is left as it is.
_CLOSED_SENTENCE_RE = re.compile(r"(?<=[.!?][)\]\"'\u201d\u2019])\s+")


# A list item's number, a rule or stray marks: each took one of a check's sentences
# (MAX_VERIFY_SENTENCES), and a numbered list ran out half way.
_NOT_A_SENTENCE_RE = re.compile(r"\d{1,3}[.)]|[\W_]+")


def sentences_of(text: str) -> list[str]:
    """``text``'s sentences (lines and sentence ends), citation markers kept. Markers
    after the full stop ("…25 days. [2] Next…") stay with the sentence they cite for: on
    their own they were a sentence no passage backs, and the real one was held against
    every source instead of its own."""

    found: list[str] = []
    for line in text.split("\n"):
        first = True
        for piece in _ANSWER_SENTENCE_RE.split(line):
            for closed in _CLOSED_SENTENCE_RE.split(piece):
                for part in cjk_split(closed):
                    part = part.strip()
                    leading = _LEADING_MARKERS_RE.match(part)
                    if leading is not None and found:
                        rest = part[leading.end() :].strip()
                        # "[2] says that …" and a line opening with a marker are about it.
                        if not rest or not (first or rest[0].islower()):
                            found[-1] = f"{found[-1]} {leading.group(0).strip()}"
                            part = rest
                    if part and not _NOT_A_SENTENCE_RE.fullmatch(part):
                        found.append(part)
                        first = False
    return found


def check_sentence(
    sentence: str,
    search: Callable[[str], Sequence[RerankedChunk]],
    widen: Callable[[RerankedChunk], str] | None = None,
    passages: int = VERIFY_PASSAGES,
    together: bool = False,
) -> SentenceCheck:
    """One sentence against the passages ``search`` finds for it. ``together``: the
    passages are the ones the sentence cites, and its numbers may come from any of them
    (as ``unsupported_numbers`` counts them): "the current policy says fourteen days
    [1]; the archived 2019 one … [2]". ``widen`` gives a
    passage's text with its neighbours: a number missing from the passage alone is
    looked for there before the sentence is called ``numbers_differ`` (a question's
    prompt has that text, so its answers state such numbers)."""

    plain = " ".join(_CITATION_RE.sub(" ", sentence).split())
    words = claim_words(plain)
    # "There are two values in the provided documents:" introduces what follows (a
    # list on the next lines, checked line by line); it states nothing itself.
    if len(words) < SPAN_MIN_SHARED_WORDS or plain.endswith((":", "：")):
        return SentenceCheck(sentence, "no_claim")
    # One reading of numbers for the sentence and the passage alike ("3.5" spaced and
    # unspaced read differently with two).
    figures = claim_figures(apart(plain))

    def stated(text: str, chunk: RerankedChunk) -> frozenset[str]:
        # With what the prompt's source line showed (its file name and section): "the
        # archived 2019 policy" of travel_policy_2019_archived.md, as unsupported_numbers
        # already allows. gpt-5-mini names documents that way.
        return _source_numbers(apart(text)) | _header_numbers(chunk)

    differing: list[SentenceCheck] = []
    chunks = list(search(plain))[:passages]
    for chunk in chunks:
        found = _best_span(words, _span_index(chunk.text))
        if found is None:
            continue
        _, start, end = found
        quote = chunk.text[start:end].strip()
        missing = tuple(sorted(figures_missing(figures, stated(chunk.text, chunk))))
        if not missing:
            return SentenceCheck(sentence, "supported", chunk, quote)
        differing.append(SentenceCheck(sentence, "numbers_differ", chunk, quote, missing))
    if together and differing:
        everywhere = frozenset().union(*(stated(chunk.text, chunk) for chunk in chunks))
        if not figures_missing(figures, everywhere):
            return replace(differing[0], status="supported", missing_numbers=())
    # No passage states the numbers itself: one whose neighbours do still supports it
    # (looked at only now, so a passage holding the numbers is the one quoted).
    if widen is not None:
        _prefetch(widen, [check.chunk for check in differing if check.chunk] or chunks)
        for check in differing:
            assert check.chunk is not None
            around = stated(widen(check.chunk), check.chunk) | stated(check.chunk.text, check.chunk)
            if not figures_missing(figures, around):
                return replace(check, status="supported", missing_numbers=())
        if not differing:
            # No passage has the words: the text around one may (a question's prompt
            # had it, so an answer says what a neighbour holds).
            for chunk in chunks:
                wide = widen(chunk)
                found = _best_span(words, _span_index(wide))
                if found is None:
                    continue
                _, start, end = found
                quote = wide[start:end].strip()
                missing = tuple(sorted(figures_missing(figures, stated(wide, chunk))))
                if not missing:
                    return SentenceCheck(sentence, "supported", chunk, quote)
                differing.append(SentenceCheck(sentence, "numbers_differ", chunk, quote, missing))
    return differing[0] if differing else SentenceCheck(sentence, "unsupported")


def _across_languages(
    check: SentenceCheck,
    prose: str,
    chunks: Sequence[RerankedChunk],
    widen: Callable[[RerankedChunk], str] | None,
) -> SentenceCheck:
    """An unsupported sentence of an answer (``prose``) in another language than its
    passages: "other_language", since words can't tell whether they say it (a German
    answer from an English document was marked as backed by nothing, sentence after
    sentence). Its figures still can: "numbers_differ" when no passage has one."""

    if check.status != "unsupported" or not in_another_language(
        prose, [chunk.text for chunk in chunks]
    ):
        return check
    figures = claim_figures(apart(" ".join(_CITATION_RE.sub(" ", check.sentence).split())))
    stated: set[str] = set()
    for chunk in chunks:
        text = widen(chunk) if widen is not None else chunk.text
        stated |= _source_numbers(apart(chunk.text)) | _source_numbers(apart(text))
        stated |= _header_numbers(chunk)
    missing = figures_missing_across_languages(figures_missing(figures, stated))
    if missing:
        return replace(check, status="numbers_differ", missing_numbers=tuple(sorted(missing)))
    return replace(check, status="other_language")


class VerifyAbandoned(Exception):
    """The client left: the sentences not yet checked are not searched for."""


def verify_text(
    text: str,
    search: Callable[[str], Sequence[RerankedChunk]],
    should_stop: Callable[[], bool] | None = None,
    widen: Callable[[RerankedChunk], str] | None = None,
) -> tuple[list[SentenceCheck], bool]:
    """Each sentence of ``text`` checked (at most MAX_VERIFY_SENTENCES), and whether
    the text had more than that. ``should_stop`` (the client has gone) is asked before
    each sentence's search: ``VerifyAbandoned``. A sentence repeated is searched once."""

    sentences = sentences_of(text)
    checks: list[SentenceCheck] = []
    seen: dict[str, SentenceCheck] = {}
    for sentence in sentences[:MAX_VERIFY_SENTENCES]:
        same = " ".join(sentence.split()).casefold()
        if same in seen:
            checks.append(replace(seen[same], sentence=sentence))
            continue
        if should_stop is not None and should_stop():
            raise VerifyAbandoned
        seen[same] = check_sentence(sentence, search, widen)
        checks.append(seen[same])
    return checks, len(sentences) > MAX_VERIFY_SENTENCES


def self_check(
    answer: str,
    sources: Sequence[SourceCitation],
    widen: Callable[[RerankedChunk], str] | None = None,
    whole: Mapping[str, RerankedChunk] | None = None,
    meaning: Callable[[str, Sequence[str]], Sequence[float]] | None = None,
    meaning_bar: float = 0.0,
) -> list[SentenceCheck]:
    """An answer's sentences checked against its own sources — no search, no LLM: each
    citing sentence against the passages it cites, an uncited one against all of them.
    What the answer says that its passages don't (``unsupported``) or says with other
    numbers (``numbers_differ``), sentence by sentence (at most MAX_SELF_CHECK_SENTENCES).
    ``whole`` holds the cited passages in full by chunk id: a source's own ``text`` is
    a short excerpt, which a claim backed further down its passage isn't found in.

    ``meaning`` (SELF_CHECK_MEANING_BAR): a sentence the word check finds unsupported
    is scored against its passages by the cross-encoder; one scoring ``meaning_bar`` or
    more is ``supported`` after all — a paraphrase ("€60 per day" for "a daily meal
    allowance of sixty euros") shares too few words to be found. One reranker call each,
    so for MAX_VERIFY_SENTENCES of them at most. Never for different
    numbers (``numbers_differ``) or a sentence citing a source there is none of."""

    if not sources:
        return []
    by_number = {source.source_number: source for source in sources}
    passages: dict[int, list[RerankedChunk]] = {}
    for source in sources:
        passage = _as_chunk(source, (whole or {}).get(source.chunk_id))
        passages[source.source_number] = [passage]
        if source.calculation is not None:
            passages[source.source_number].append(_said(passage, source.calculation.text))
        if source.register_row is not None:
            passages[source.source_number].append(_said(passage, source.register_row))
    checks: list[SentenceCheck] = []
    prose = _CITATION_RE.sub(" ", answer)
    scored = 0
    for sentence in sentences_of(answer)[:MAX_SELF_CHECK_SENTENCES]:
        # "The documents don't cover the expense policy." claims nothing to look for:
        # flagged as unsupported, it read as a mistake in a partial answer (gpt-4o-mini).
        if only_declines(sentence):
            checks.append(SentenceCheck(sentence, "no_claim"))
            continue
        cited = sorted(cited_numbers(sentence, max(by_number)) & by_number.keys())
        if not cited and _CITATION_RE.search(sentence):
            # It cites only sources the answer doesn't have ("[9]" of five): nothing
            # backs it, where it used to be checked against every passage as uncited.
            checks.append(SentenceCheck(sentence, "unsupported"))
            continue
        chosen = [chunk for number in cited or passages for chunk in passages[number]]
        check = check_sentence(
            sentence,
            lambda _, c=chosen: c,  # type: ignore[misc]
            widen,
            passages=len(chosen),
            # Uncited, it was held against all of them, and may join what several say.
            together=len(cited) != 1,
        )
        if (
            check.status == "unsupported"
            and meaning is not None
            and meaning_bar > 0
            and scored < MAX_VERIFY_SENTENCES
        ):
            scored += 1
            check = _by_meaning(check, chosen, widen, meaning, meaning_bar)
        checks.append(_across_languages(check, prose, chosen, widen))
    return checks


def _by_meaning(
    check: SentenceCheck,
    chosen: Sequence[RerankedChunk],
    widen: Callable[[RerankedChunk], str] | None,
    meaning: Callable[[str, Sequence[str]], Sequence[float]],
    bar: float,
) -> SentenceCheck:
    claim = " ".join(_CITATION_RE.sub(" ", check.sentence).split())
    if not claim or not chosen:
        return check
    _prefetch(widen, chosen)
    texts = [widen(chunk) if widen is not None else chunk.text for chunk in chosen]
    scores = list(meaning(claim, texts))
    if not scores:
        return check
    best = max(range(len(scores)), key=scores.__getitem__)
    if scores[best] < bar:
        return check
    return SentenceCheck(check.sentence, "supported", chunk=chosen[best])


def recheck(
    answer: str,
    cited: dict[int, Sequence[RerankedChunk] | Callable[[str], Sequence[RerankedChunk]]],
    widen: Callable[[RerankedChunk], str] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[list[SentenceCheck], bool]:
    """An answer checked again against what its sources are now: ``cited`` maps each
    source number to its passage as indexed now, or to a search within its document
    (the passage changed), or to nothing (the document is gone). Each sentence against
    the sources it cites, an uncited one against all of them (at most
    MAX_VERIFY_SENTENCES), and whether the answer had more sentences than that.
    ``should_stop`` (the client has gone) is asked before each sentence:
    ``VerifyAbandoned``."""

    numbers = sorted(cited)
    sentences = sentences_of(answer)
    prose = _CITATION_RE.sub(" ", answer)
    checks: list[SentenceCheck] = []
    for sentence in sentences[:MAX_VERIFY_SENTENCES]:
        if should_stop is not None and should_stop():
            raise VerifyAbandoned
        if only_declines(sentence):  # as self_check: it claims nothing to look for
            checks.append(SentenceCheck(sentence, "no_claim"))
            continue
        wanted = sorted(cited_numbers(sentence, max(numbers, default=0)) & set(numbers))
        if not wanted and _CITATION_RE.search(sentence):
            # It cites only sources there are none of: as self_check says, unbacked.
            checks.append(SentenceCheck(sentence, "unsupported"))
            continue

        against: list[RerankedChunk] = []

        def search(
            plain: str,
            wanted: list[int] = wanted or numbers,
            found: list[RerankedChunk] = against,
        ) -> list[RerankedChunk]:
            seen: set[tuple[str, str]] = set()
            for number in wanted:
                source = cited[number]
                for chunk in source(plain) if callable(source) else source:
                    # Two sources in one changed document share its search's passages.
                    # (A calculation is under its passage's id, with a text of its own.)
                    if (chunk.chunk_id, chunk.text) not in seen:
                        seen.add((chunk.chunk_id, chunk.text))
                        found.append(chunk)
            return found

        check = check_sentence(
            sentence,
            search,
            widen,
            passages=MAX_RECHECK_PASSAGES,
            together=len(wanted) != 1,
        )
        checks.append(_across_languages(check, prose, against[:MAX_RECHECK_PASSAGES], widen))
    return checks, len(sentences) > MAX_VERIFY_SENTENCES


# Passages one sentence of a recheck is held against (its cited ones, or a changed
# document's closest few).
MAX_RECHECK_PASSAGES = 20


def _said(passage: RerankedChunk, text: str) -> RerankedChunk:
    """What was worked out over ``passage``'s sheet, or its row of a register, as a passage
    of its own to hold a sentence against."""

    return replace(passage, text=text, expanded_text=None, calculation=None, register_row=None)


def with_calculation(
    source: Sequence[RerankedChunk] | Callable[[str], Sequence[RerankedChunk]],
    calculation: Calculation,
    filename: str,
    chunk_id: str,
) -> Callable[[str], Sequence[RerankedChunk]]:
    """A recheck's source (see ``recheck``) with its calculation, done again, beside it:
    first, so a figure is held against the sheet before the rows a search finds."""

    worked_out = RerankedChunk(
        point_id=chunk_id,
        filename=filename,
        page=1,
        section=calculation.query.sheet or "",
        chunk_id=chunk_id,
        text=calculation.text,
        retrieval_score=0.0,
        rerank_score=0.0,
    )
    return lambda plain: [worked_out, *(source(plain) if callable(source) else source)]


def _as_chunk(source: SourceCitation, stored: RerankedChunk | None = None) -> RerankedChunk:
    if stored is not None:
        return replace(stored, rerank_score=source.rerank_score or 0.0, workspace=source.workspace)
    return RerankedChunk(
        workspace=source.workspace,
        point_id=source.chunk_id,
        filename=source.filename,
        page=source.page,
        section=source.section,
        chunk_id=source.chunk_id,
        text=source.text,
        retrieval_score=0.0,
        rerank_score=source.rerank_score or 0.0,
    )


__all__ = [
    "SentenceCheck",
    "VerifyAbandoned",
    "check_sentence",
    "recheck",
    "self_check",
    "sentences_of",
    "verify_text",
    "with_calculation",
]

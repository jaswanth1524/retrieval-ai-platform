"""An earlier answer held against its documents as they are now (``POST
/questions/recheck``, and a scheduled question the model suddenly declines)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from api.calculation import TableQuery
from api.parsers.common import clean_text
from api.pipeline import AnswerOverrides, RagPipeline
from api.reranking import RerankedChunk
from api.verify import SentenceCheck, recheck, with_calculation

# Changed documents a recheck searches one by one; past this many, one search over all
# of them per sentence (each search is an embed, a hybrid search and a rerank).
SEARCHED_ONE_BY_ONE = 4


def _search_within(pipeline: Any, filenames: list[str]) -> Any:
    """For each changed document, its passages closest to a sentence (the passage an
    answer cited reads differently now). Each search is kept for the sentence: every
    source in a changed document used to search again, up to RECHECK_MAX_SOURCES
    searches and reranks for every sentence under one slot."""

    found: dict[tuple[str | None, str], list[RerankedChunk]] = {}
    together = len(filenames) > SEARCHED_ONE_BY_ONE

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


@dataclass(frozen=True)
class CitedSource:
    source_number: int
    filename: str
    chunk_id: str
    calculation: TableQuery | None = None
    # Its row of a register, as the answer had it: good while the passage is what it was.
    register_row: str | None = None


@dataclass(frozen=True)
class Recheck:
    # Each source with what became of its passage: unchanged, changed or deleted.
    states: list[tuple[CitedSource, str]]
    checks: list[SentenceCheck]
    # The answer has more sentences than are checked.
    more: bool
    # What each document's sentences were held against, as it reads now.
    passages: dict[str, list[RerankedChunk]]

    @property
    def still_holds(self) -> bool:
        states = [state for _, state in self.states]
        statuses = [check.status for check in self.checks]
        return (
            # Sentences past the checked ones are unknown: the answer isn't said to hold.
            not self.more
            and "deleted" not in states
            and "unsupported" not in statuses
            and "numbers_differ" not in statuses
            # An answer in another language than its passages holds while they are what
            # they were; once one changed, its sentences can't be held against it.
            and not (any(state != "unchanged" for state in states) and "other_language" in statuses)
        )


def recheck_answer_now(
    pipeline: RagPipeline,
    answer: str,
    sources: Sequence[CitedSource],
    should_stop: Callable[[], bool] | None = None,
) -> Recheck:
    """Is each passage ``answer`` cited still there as it was, and does each sentence
    still hold (a changed document is searched for the sentence instead)? No LLM."""

    states: list[tuple[CitedSource, str]] = []
    cited: dict[int, Any] = {}
    by_file: dict[str, list[str]] = {}
    for source in sources:
        by_file.setdefault(source.filename, []).append(source.chunk_id)
    now = pipeline.passages_now_of(by_file)
    # Only documents a cited passage went from: every indexed one counted made an answer
    # citing five documents search them all together once one changed, and the others
    # crowded out its passages.
    changed = sorted(
        name
        for name, (indexed, found) in now.items()
        if indexed and any(chunk_id not in found for chunk_id in by_file[name])
    )
    within = _search_within(pipeline, changed)
    for source in sources:
        indexed, found = now[source.filename]
        passage = found.get(source.chunk_id)
        states.append((source, "unchanged" if passage else "changed" if indexed else "deleted"))
        # A number given twice keeps its first passage (it names one source).
        if source.source_number in cited:
            continue
        if passage is not None:
            row = source.register_row
            said = [] if row is None else [replace(passage, text=row, expanded_text=None)]
            cited[source.source_number] = [passage, *said]
        elif indexed:
            cited[source.source_number] = within(source.filename)
        else:
            cited[source.source_number] = []
        # A figure worked out over the sheet is in no passage: worked out again.
        if source.calculation is not None and indexed:
            again = pipeline.recalculated(source.filename, source.calculation)
            if again is not None:
                cited[source.source_number] = with_calculation(
                    cited[source.source_number], again, source.filename, source.chunk_id
                )
    read: dict[str, dict[tuple[str, str], RerankedChunk]] = {}

    def noted(source: Any) -> Any:
        def passages(sentence: str) -> list[RerankedChunk]:
            chunks = list(source(sentence) if callable(source) else source)
            for chunk in chunks:
                read.setdefault(chunk.filename, {})[chunk.chunk_id, chunk.text] = chunk
            return chunks

        return passages

    checks, more = recheck(
        clean_text(answer),
        {number: noted(source) for number, source in cited.items()},
        pipeline.remembered_neighbour_text(),
        should_stop,
    )
    return Recheck(
        states, checks, more, {name: list(chunks.values()) for name, chunks in read.items()}
    )

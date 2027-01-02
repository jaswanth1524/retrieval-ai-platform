"""Citation markers and the sources an answer cites: reading "[n]" (and its list, range
and full-width forms), stripping it, and the citation records sent with an answer."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from api.calculation import Calculation
from api.reranking import RerankedChunk

# One bracketed citation marker: [3], and the list/range forms models also write —
# [1, 2], [1-3], [1–3], [1, 3-4]. Matching only [3] counted "[1, 2]" as uncited, which
# cost a retry LLM call and could end with no sources at all.
# Numbers are capped at 6 digits: int() refuses a string past 4300 digits, so one
# degenerate "[999…9]" in an answer turned a finished stream into a server error.
_CITATION_RE = re.compile(
    r"\[(\d{1,6}(?:\s*[-–]\s*\d{1,6})?(?:\s*,\s*\d{1,6}(?:\s*[-–]\s*\d{1,6})?)*)\]"
)


# Markers as models writing Chinese or Japanese put them: full-width brackets, digits or
# separators ("【1】", "［１，２］"; gpt-4o-mini asked in Chinese). Read as plain text they
# left the answer uncited, with no sources. At most three digits: "【2024】" is a heading.
_WIDE_NUMBER = r"[0-9０-９]{1,3}(?![0-9０-９])"
_WIDE_LIST = rf"\s*{_WIDE_NUMBER}(?:\s*[-–－～,，、]\s*{_WIDE_NUMBER})*\s*"
_WIDE_MARKER_RE = re.compile(rf"【({_WIDE_LIST})】|［({_WIDE_LIST})］|\[({_WIDE_LIST})\]")
_WIDE_CHARS = str.maketrans("０１２３４５６７８９，、－～", "0123456789,,--")


def normalize_citation_markers(text: str) -> str:
    """``text`` with each full-width citation marker written as ``[n]``, so everything
    that reads citations (here and in the UI, whose digits are ASCII only) reads it, and
    "[ 1 ]" without its spaces. A plain ``[n]`` is left exactly as written."""

    def plain(match: re.Match[str]) -> str:
        inner = next(group for group in match.groups() if group is not None)
        converted = inner.translate(_WIDE_CHARS)
        if match.group(3) is not None and converted.strip() == inner:
            return match.group(0)
        return f"[{converted.strip()}]"

    return _WIDE_MARKER_RE.sub(plain, text)


_CITATION_RANGE_SEP = re.compile(r"\s*[-–]\s*")


# A marker with the space before it ("... days [1]."), so stripping leaves "... days.".
_MARKER_WITH_SPACE_RE = re.compile(r"[ \t]*" + _CITATION_RE.pattern)


def strip_citation_markers(text: str, max_number: int | None = None) -> str:
    """``text`` without its ``[n]`` citation markers (lists, ranges and runs too).

    For earlier answers sent back as conversation history: their numbers named the
    sources of the turn they answered, not this one's. With ``max_number`` (the most
    sources an answer can have), a bracketed number past it is the answer's own text
    ("the Policy [2024]") and stays.
    """

    if max_number is None:
        return _MARKER_WITH_SPACE_RE.sub("", text).strip()

    def _strip(match: re.Match[str]) -> str:
        numbers = [int(n) for n in re.findall(r"\d+", match.group(1))]
        return "" if numbers and max(numbers) <= max_number else match.group(0)

    return _MARKER_WITH_SPACE_RE.sub(_strip, text).strip()


CITATION_EXCERPT_MAX_CHARS = 200


@dataclass(frozen=True)
class CitationSpan:
    """The part of a cited chunk an answer's claim rests on.

    ``start``/``end`` index the chunk's full text (the ``text`` that
    ``GET /documents/{filename}/content`` returns for it) in code points; ``quote`` is
    that slice, so a client can find it even where its string indexing differs.
    """

    start: int
    end: int
    quote: str


@dataclass(frozen=True)
class SourceCitation:
    """Source metadata returned with each generated answer."""

    source_number: int
    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    # Filled in once the answer exists (attach_spans); empty before generation.
    spans: tuple[CitationSpan, ...] = ()
    # The last page of a passage that crosses a page break; None on one page.
    page_end: int | None = None
    # The cross-encoder's score for the passage (normalized to [0, 1]).
    rerank_score: float | None = None
    # An answer across workspaces: the one the passage is in ("" the default).
    workspace: str | None = None
    # A figure worked out over its whole sheet (SPREADSHEET_CALCULATIONS).
    calculation: Calculation | None = None
    # Its row of a register (REGISTER_ANSWERS), as the prompt said it.
    register_row: str | None = None


def citation_from_dict(data: dict[str, Any]) -> SourceCitation:
    """A citation back from its ``dataclasses.asdict`` form (a ``done`` frame's sources)."""

    fields = {key: value for key, value in data.items() if key not in ("spans", "calculation")}
    spans = tuple(CitationSpan(**span) for span in data.get("spans") or ())
    worked_out = data.get("calculation")
    return SourceCitation(
        **fields,
        spans=spans,
        calculation=Calculation.from_dict(worked_out) if worked_out else None,
    )


def source_citations(
    chunks: Sequence[RerankedChunk], *, scored: bool = True
) -> list[SourceCitation]:
    """Return source metadata for chunks included in the prompt context. ``scored``
    False (a summary reads passages in order, never reranked) leaves out the score."""

    return [
        SourceCitation(
            source_number=index,
            filename=chunk.filename,
            page=chunk.page,
            section=chunk.section,
            chunk_id=chunk.chunk_id,
            text=_truncate_excerpt(chunk.text),
            page_end=chunk.page_end,
            rerank_score=chunk.rerank_score if scored and chunk.searched else None,
            workspace=chunk.workspace,
            calculation=chunk.calculation,
            register_row=None if chunk.register_row is None else chunk.register_row.text,
        )
        for index, chunk in enumerate(chunks, start=1)
    ]


def _truncate_excerpt(text: str, limit: int = CITATION_EXCERPT_MAX_CHARS) -> str:
    """Collapse whitespace and truncate a chunk's text to a short citation excerpt."""

    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit].rstrip() + "..."


def indexed_citation(claimed: Mapping[str, Any], payload: Mapping[str, object]) -> dict[str, Any]:
    """``claimed`` (a citation as a client sent it back) with everything about the
    passage taken from its indexed ``payload``: page, section, excerpt, and only the
    spans whose quote is in the passage where they say."""

    text = str(payload.get("text") or "")
    page = payload.get("page")
    page_end = payload.get("page_end")
    return {
        "source_number": claimed["source_number"],
        "filename": claimed["filename"],
        "chunk_id": claimed["chunk_id"],
        "page": page if isinstance(page, int) else 1,
        "page_end": page_end if isinstance(page_end, int) else None,
        "section": str(payload.get("section") or ""),
        "text": _truncate_excerpt(text),
        "spans": [
            span
            for span in claimed.get("spans") or []
            if 0 <= span["start"] < span["end"]
            and text[span["start"] : span["end"]] == span["quote"]
        ],
        "rerank_score": claimed.get("rerank_score"),
    }


def cited_sources(
    answer: str,
    sources: Sequence[SourceCitation],
) -> list[SourceCitation]:
    """Return only the sources the answer actually cites via ``[n]`` markers.

    An answer with zero ``[n]`` markers is treated as ungrounded/insufficient — it
    gets zero sources rather than every candidate chunk attached regardless of
    relevance.
    """

    available = {source.source_number for source in sources}
    referenced = cited_numbers(answer, max(available, default=0))
    used = referenced & available
    return [source for source in sources if source.source_number in used]


def cited_numbers(text: str, max_number: int) -> set[int]:
    """Every source number ``text`` cites, with ranges expanded.

    A range is clamped to ``max_number`` (the highest source number on offer), so a
    stray ``[1-100000]`` costs nothing; a backwards range like ``[3-1]`` is ignored.
    """

    numbers: set[int] = set()
    for marker in _CITATION_RE.findall(text):
        for part in marker.split(","):
            bounds = _CITATION_RANGE_SEP.split(part.strip())
            start = int(bounds[0])
            end = int(bounds[-1])
            if start <= end:
                # Sources are numbered from 1: "[0]" names none of them.
                numbers.update(range(max(start, 1), min(end, max_number) + 1))
    return numbers


# Answer sentences: after a sentence end, and at every line break (lists, headings). Also
# before a marker written against the full stop ("…25 days.[1] Next…"): with no space to
# split at, two sentences were checked as one, each backed by the other's source. And
# after a sentence in bold or italics ("**Leave is 28 days.** Next …").
_ANSWER_SENTENCE_RE = re.compile(
    r"(?<=[.!?。！？])\s+|(?<=[.!?。！？]\*)\s+|(?<=[.!?。！？]\*\*)\s+|\n+|(?<=[.!?])(?=\[\d)"
)

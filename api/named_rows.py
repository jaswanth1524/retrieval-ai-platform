"""The table rows a question names, found in the passages its answer is written from.

"At which site is machine M-121?": the row is in the prompt, among fifty that read alike,
and a small model answers that the documents don't say. The row is picked out here, by
its own cell, and said again at the end of the prompt.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from api.reranking import RerankedChunk

_JOINERS = ("-", "_", "/")
HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-"})

# More rows than this are a list to read, not a row to look up.
MAX_NAMED_ROWS = 6
# Fewer rows are read well where they stand, and may be prose that happens to have colons.
_MIN_ROWS = 3
# What the rows may add to the prompt together.
_ROWS_CHARS = 3600

# A row as the parsers write it (``parsers.common.render_row``): "Asset: M-1; Site: Porto".
_CELL_RE = re.compile(r"(?:^|; )([^:;]{1,80}): ")


def _cells(line: str) -> list[tuple[str, str]]:
    line = line.removeprefix("| ")  # a document's table, among its paragraphs
    starts = list(_CELL_RE.finditer(line))
    if len(starts) < 2 or starts[0].start() != 0:
        return []
    ends = [each.start() for each in starts[1:]] + [len(line)]
    return [
        (each[1], line[each.end() : end].strip()) for each, end in zip(starts, ends, strict=True)
    ]


def _names(value: str, question: str) -> bool:
    """Whether the question has this cell's value, as whole words. A value of one or two
    characters ("5", "No") is in questions that don't mean the cell."""

    wanted = _folded(value)
    if len(wanted) < 3 or not re.search(r"\w", wanted):
        return False
    number = re.fullmatch(r"\d[\d.,]*", wanted) is not None
    at = question.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        before, after = question[max(at - 2, 0) : at], question[end : end + 2]
        # "M-12" is not named by "M-121" or "M-12-B", nor "100" by "100.50" or "1,100".
        inside = _joined(before[-1:]) or _joined(after[:1])
        if number and not inside:
            inside = bool(re.search(r"\d[.,]$", before) or re.match(r"[.,]\d", after))
        if not inside:
            return True
        at = question.find(wanted, at + 1)
    return False


def _folded(text: str) -> str:
    # "é" as one character, however either side wrote it.
    # Every hyphen as "-": "M\u2011102" is M-102.
    return unicodedata.normalize("NFC", " ".join(text.split())).translate(HYPHENS).casefold()


def _joined(character: str) -> bool:
    return character.isalnum() or character in _JOINERS


def named_rows(question: str, chunks: Sequence[RerankedChunk]) -> list[tuple[int, str]]:
    """The rows that hold the values the question names, each with its passage's source
    number; none when that is no row, or many. A row naming only some of what another
    names is left out ("the band saw M-102": not every band saw), but each of two rows
    asked about is there. Rows that also have a column the question names come first:
    asked when a machine was purchased, its row in the service log is no help."""

    asked = _folded(question)
    found: dict[str, tuple[frozenset[str], int]] = {}
    for number, chunk in enumerate(chunks, start=1):
        text = chunk.expanded_text if chunk.expanded_text is not None else chunk.text
        rows = [(line, cells) for line in text.splitlines() if (cells := _cells(line))]
        if len(rows) < _MIN_ROWS:
            continue
        for line, cells in rows:
            named = frozenset(_folded(value) for _, value in cells if _names(value, asked))
            if named and line not in found:
                found[line] = (named, number)
    groups: dict[frozenset[str], list[tuple[int, str]]] = {}
    for line, (named, number) in found.items():
        groups.setdefault(named, []).append((number, line))
    best: list[tuple[int, str]] = []
    # The value fewest rows hold says most about which row is meant.
    for named, rows_of in sorted(groups.items(), key=lambda group: len(group[1])):
        if any(named < other for other in groups):
            continue
        if len(rows_of) > MAX_NAMED_ROWS:
            # A machine serviced eight times: the one row that has its site is the one
            # asked for.
            columns = max(_columns_named(line, asked) for _, line in rows_of)
            rows_of = [row for row in rows_of if _columns_named(row[1], asked) == columns]
        # Still many: a value like a site, which picks out no row.
        if len(rows_of) <= MAX_NAMED_ROWS:
            best += rows_of
    if len(best) > MAX_NAMED_ROWS or sum(len(line) for _, line in best) > _ROWS_CHARS:
        return []
    return sorted(best, key=lambda row: -_columns_named(row[1], asked))


def name_several(question: str, rows: Sequence[tuple[int, str]]) -> bool:
    """Whether ``rows`` (``named_rows``) are about different things the question names
    ("What do M-102 and M-117 cost?"): no one value it names is in them all."""

    asked = _folded(question)
    named = [
        {_folded(value) for _, value in _cells(line) if _names(value, asked)} for _, line in rows
    ]
    return len(named) > 1 and not set.intersection(*named)


def asks_for_column(question: str, rows: Sequence[tuple[int, str]]) -> bool:
    """Whether the question has a word of a column of ``rows`` whose value it asks for, in
    any form ("What did M-102 cost?" of "Purchase cost", "located" of "Location"), not one
    it only introduces a value with ("asset M-102")."""

    asked = _folded(question)
    words = _stems(asked)
    return any(
        words & _stems(_folded(name)) and not _names(value, asked)
        for _, line in rows
        for name, value in _cells(line)
    )


def _stems(text: str) -> set[str]:
    """The words of ``text`` cut to what their forms share: "costs" and "cost",
    "purchased" and "purchase"."""

    return {word.removesuffix("s")[:5] for word in re.findall(r"[^\W\d_]{3,}", text)}


def columns_of(rows: Sequence[tuple[int, str]]) -> list[str]:
    """What the columns of ``rows`` are called, each once."""

    return list(dict.fromkeys(name for _, line in rows for name, _ in _cells(line)))


def _columns_named(line: str, question: str) -> int:
    return sum(_names(column, question) for column, _ in _cells(line))

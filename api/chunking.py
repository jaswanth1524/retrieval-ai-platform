"""Token counting for chunk sizing.

Chunking must respect the dense embedding model's subword-token limit (bge-small hard-
truncates at 512), but loading the real tokenizer needs a (network) model fetch. This
module exposes a ``TokenCounter`` seam so ingestion counts real subword tokens when the
tokenizer is available and degrades to a word-based heuristic when it isn't — ingest
never hard-fails just because the tokenizer couldn't be fetched (offline build, etc.).
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from threading import Lock
from typing import Literal, Protocol

from api.parsers.common import DocumentSection, FenceTracker

logger = logging.getLogger(__name__)

# English words expand to ~1.3-1.8 subword tokens each; 1.6 is a deliberately slight
# over-estimate so the heuristic errs toward smaller (safe) chunks, never overflow.
_HEURISTIC_TOKENS_PER_WORD = 1.6


class TokenCounter(Protocol):
    """Counts model tokens for a piece of text, excluding special tokens.

    Implementations may expose ``special_tokens_per_sequence`` (tokens the model adds
    around each input); chunking reserves that many once per chunk, 0 if absent.
    """

    def count(self, text: str) -> int: ...


# [CLS] + [SEP]: what bge (and BERT-family models generally) wrap around each input.
_BERT_SPECIAL_TOKENS = 2


TokenCounterMode = Literal["hf", "heuristic", "unknown"]

# How long a failed tokenizer fetch keeps chunking on the heuristic before it is tried
# again. One failure (offline at boot) used to degrade the process for its lifetime.
_TOKENIZER_RETRY_SECONDS = 300.0


# What the dense model's WordPiece tokenizer makes a token of on its own, beyond the
# letters of an ordinary word: a CJK character, a punctuation mark, about two digits.
_HEURISTIC_CJK_RE = re.compile(
    "[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]"
)
_HEURISTIC_PUNCTUATION_RE = re.compile(r"[^\w\s]")
_HEURISTIC_DIGITS_PER_TOKEN = 2


class HeuristicTokenCounter:
    """Word-count-based token estimate; no model, always available.

    An ordinary word counts _HEURISTIC_TOKENS_PER_WORD. A "word" of CJK text, digits or
    punctuation counts what those come to: unspaced Japanese or Chinese read as one word,
    and a table of figures as a word per cell, so a whole document became one 1240-token
    chunk the 512-token dense model saw the start of. (CHUNKER_VERSION 7.)
    """

    special_tokens_per_sequence = _BERT_SPECIAL_TOKENS
    mode: TokenCounterMode = "heuristic"

    def count(self, text: str) -> int:
        return math.ceil(sum(_heuristic_word_tokens(word) for word in text.split()))


def _heuristic_word_tokens(word: str) -> float:
    pieces = (
        len(_HEURISTIC_CJK_RE.findall(word))
        + len(_HEURISTIC_PUNCTUATION_RE.findall(word))
        + sum(character.isdigit() for character in word) / _HEURISTIC_DIGITS_PER_TOKEN
    )
    return max(_HEURISTIC_TOKENS_PER_WORD, pieces)


class HFTokenCounter:
    """Counts subword tokens with the dense model's own tokenizer, lazy-loaded once.

    The tokenizer is fetched on the first ``count`` call, not at construction, so
    building the counter is free and a fetch failure degrades to the heuristic (logged)
    rather than raising — a document must still ingest without network access. The
    fetch is retried after ``_TOKENIZER_RETRY_SECONDS``, and ``mode`` says which counter
    sized the chunks, so documents chunked by the heuristic can be found and re-indexed.
    """

    special_tokens_per_sequence = _BERT_SPECIAL_TOKENS

    def __init__(self, model_name: str) -> None:
        self._model_name = model_name
        self._tokenizer: object | None = None
        self._fallback = HeuristicTokenCounter()
        self._degraded_at: float | None = None
        self._load_lock = Lock()

    @property
    def mode(self) -> TokenCounterMode:
        """Which counter ``count`` uses now; reading it never triggers a load."""

        if self._tokenizer is not None:
            return "hf"
        return "heuristic" if self._degraded_at is not None else "unknown"

    def count(self, text: str) -> int:
        if self._tokenizer is None and not self._load():
            return self._fallback.count(text)
        # Without special tokens: [CLS]/[SEP] wrap the whole embedded string once, and
        # chunking reserves them once in its budget. Counting them per call added 2 to
        # every sentence (and every word, when an oversized sentence is split word by
        # word), leaving windows well short of the budget they were sized for.
        encode = self._tokenizer.encode(  # type: ignore[union-attr]
            text, add_special_tokens=False
        )
        return len(encode.ids)

    def _load(self) -> bool:
        with self._load_lock:
            if self._tokenizer is not None:
                return True
            if (
                self._degraded_at is not None
                and time.monotonic() - self._degraded_at < _TOKENIZER_RETRY_SECONDS
            ):
                return False
            try:
                from tokenizers import Tokenizer

                tokenizer = Tokenizer.from_pretrained(self._model_name)
                # Some models' files cut (or pad) every input to a fixed length: a long
                # passage counted as 128 tokens, and chunks came out several times too big.
                tokenizer.no_truncation()
                tokenizer.no_padding()
                self._tokenizer = tokenizer
            except Exception as exc:  # noqa: BLE001 - any failure must degrade, not crash ingest
                self._degraded_at = time.monotonic()
                logger.warning(
                    "Could not load tokenizer for %s (%s); counting tokens for chunk sizing "
                    "with a heuristic, retrying in %.0f s.",
                    self._model_name,
                    exc,
                    _TOKENIZER_RETRY_SECONDS,
                )
                return False
            if self._degraded_at is not None:
                logger.info("Loaded tokenizer for %s after an earlier failure.", self._model_name)
            return True


def make_token_counter(model_name: str) -> TokenCounter:
    """Build the token counter for a dense embedding model name."""

    return HFTokenCounter(model_name)


# Sentence boundaries: whitespace after .!? that precedes a capital/digit (optionally
# behind an opening quote/bracket), OR a blank line. Windows prefer to break here rather
# than mid-sentence. Not linguistically perfect (abbreviations, decimals) — a pragmatic
# heuristic that keeps most chunk edges on real sentence ends.
# Latin sentence ends need a following space and capital; CJK full-width ones (。！？)
# end a sentence on their own — CJK has no spaces, so without them a whole Chinese or
# Japanese paragraph was one "sentence".
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])|(?<=[。！？])\s*|\n{2,}"
    # Each row of a Markdown table (PDF tables are rendered as one) is its own unit, so
    # a chunk boundary never falls inside a row. (CHUNKER_VERSION 5.)
    r"|\n(?=\|)"
)


# For quoting only (citation spans), never for chunking: chunk text has a Markdown
# heading flattened into the line ("…any time. ## Booking trips Book flights…"), and
# with no capital after the period the chunker's rule saw one sentence, so a quote
# carried the boilerplate before the heading with it. A line break ends a sentence too:
# chunk text only keeps one between table rows (join_units), so a quote is one row, and
# a bulleted answer is backfilled bullet by bullet.
# The chunker's rule knows a sentence only by the A to Z it starts with, so three Russian
# ones were one quote: here any other letter that isn't a small one starts one too
# (``maybe``: ``_ends_no_sentence`` has the last word), and Hindi's danda, Urdu's full
# stop and Arabic's question mark end one.
_SPAN_SPLIT_RE = re.compile(
    _SENTENCE_SPLIT_RE.pattern
    + r"|\s+(?=#{1,6}\s)|\n+"
    + r"|(?<=[\u0964\u0965\u06d4\u061f])(?:\s+|(?=[^\W\d_]))"
    + r"|(?P<maybe>(?<=[.!?])[^\S\n]+)"
    + r"(?=(?P<opening>[\"'(\[\u00ab\u201e\u201c\u00bf\u00a1][^\S\n]?)?(?P<next>[^\W\d_]))"
)
# Before these an A to Z starts a sentence too, which the chunker's rule doesn't see.
_FOREIGN_OPENINGS = "¿¡«„"

# Words cut short before a name or a number, in the languages whose names may start with
# a letter outside A to Z ("Dr. Öztürk", "ул. Ленина"). Initials ("И. И.") need no list.
_SHORT_WORDS = frozenset(
    "dr dra prof hr fr sr sra sn mr mrs ms mme mgr ing lic st ste sv św nr no art abs al av "
    "avda cad sok str tel ul im os pl np např tzv tzw ca bzw inkl exkl evtl ggf vgl zzgl "
    "pkt in "
    "ул им пр пл см гл ст стр рис табл проф акад доц тов обл оз пос дер бул пер "
    "тел вул див δρ καθ αρ τηλ βλ".split()
)
_LAST_WORD_RE = re.compile(r"(\w+)\.$")


_SHORT_WORD_CHARS = 12


def _ends_no_sentence(boundary: re.Match[str]) -> bool:
    """Whether a possible sentence end (``maybe``) is none: a small letter follows, or the
    stop is an abbreviation's, an initial's or an ordinal's ("2. Änderung")."""

    following = boundary["next"]
    opened = (boundary["opening"] or " ")[0] in _FOREIGN_OPENINGS
    if following.islower() or (following.isascii() and not opened):
        return True
    start = boundary.start()
    last = _LAST_WORD_RE.search(boundary.string[max(start - _SHORT_WORD_CHARS, 0) : start])
    if last is None:
        return False
    word = last[1].casefold()
    return len(word) == 1 or word in _SHORT_WORDS or (word.isdecimal() and len(word) < 3)


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each sentence in ``text``, surrounding whitespace excluded —
    positions in ``text`` itself, which the sentence units above (whitespace collapsed)
    don't keep. The chunker's boundaries, plus ``_SPAN_SPLIT_RE``'s own."""

    spans: list[tuple[int, int]] = []
    position = 0
    for boundary in _SPAN_SPLIT_RE.finditer(text):
        if boundary["maybe"] and _ends_no_sentence(boundary):
            continue
        spans.append((position, boundary.start()))
        position = boundary.end()
    spans.append((position, len(text)))
    trimmed: list[tuple[int, int]] = []
    for start, end in spans:
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start < end:
            trimmed.append((start, end))
    return trimmed


@dataclass(frozen=True)
class _Unit:
    """One sentence (or forced fragment of an oversized sentence) with its metadata."""

    text: str
    tokens: int
    page: int
    section: str
    # The spreadsheet row this unit is (part of), for table sections; else None.
    row: int | None = None
    row_label_prefix: str = ""
    # A line of its own in the chunk text (DocumentSection.line_units, and what follows a
    # table row under DocumentSection.whole_rows).
    own_line: bool = False
    # A blank line stood before it (source code).
    after_blank: bool = False


def join_units(window: list[_Unit]) -> str:
    """A window's text: units joined by a space, but a table row (a CSV/XLSX row, or a
    Markdown table row) or a line-unit (JSON) starts on its own line, so a citation can
    quote one row or fact."""

    parts: list[str] = []
    for index, unit in enumerate(window):
        if index > 0:
            own_line = unit.row is not None or unit.own_line or unit.text.startswith("|")
            parts.append("\n\n" if unit.after_blank else "\n" if own_line else " ")
        parts.append(unit.text)
    return "".join(parts)


# A list's number standing alone before its item ("1.", "4.2.", "b.", "Article IV.").
_ITEM_NUMBER_RE = re.compile(
    r"(?:[^\W\d_]{2,12} )?(?:\d{1,3}(?:\.\d{1,3})*|[a-z]|[ivxlc]{1,6})\.", re.IGNORECASE
)
_ROW_START = "| "


def _whole_row_sentences(text: str, budget: int, token_counter: TokenCounter) -> list[str]:
    """The sentences of a ``whole_rows`` section: a table row is one, unless it alone is
    more than a passage holds, and a list's number belongs to the item after it."""

    sentences: list[str] = []
    for block in re.split(r"\n{2,}|\n(?=\|)", text):
        parts = _SENTENCE_SPLIT_RE.split(block)
        if block.startswith(_ROW_START):
            row = " ".join(block.split())
            sentences.extend([row] if token_counter.count(row) <= budget else parts)
            continue
        if len(parts) > 1 and _ITEM_NUMBER_RE.fullmatch(parts[0].strip()):
            parts[:2] = [f"{parts[0]} {parts[1]}"]
        sentences.extend(parts)
    return sentences


@dataclass(frozen=True)
class _Piece:
    """What becomes one unit, before its whitespace is collapsed and its size checked."""

    text: str
    row: int | None = None
    # Kept as it is, its indentation too (a line of source code).
    verbatim: bool = False
    own_line: bool = False
    after_blank: bool = False


def _code_pieces(lines: Sequence[str]) -> list[_Piece]:
    pieces: list[_Piece] = []
    blank = False
    for line in lines:
        if line.strip():
            pieces.append(_Piece(line.rstrip(), verbatim=True, own_line=True, after_blank=blank))
        blank = not line.strip()
    return pieces


def _fenced_pieces(text: str, budget: int, token_counter: TokenCounter) -> list[_Piece]:
    """A ``fenced`` section's pieces: the lines of its code, its table rows whole, and its
    prose split at sentences."""

    pieces: list[_Piece] = []
    fences = FenceTracker()
    kinds: list[tuple[str, list[str]]] = []
    for line in text.split("\n"):
        kind = "code" if fences.is_code(line) else "row" if line.startswith(_ROW_START) else "prose"
        if kinds and kinds[-1][0] == kind:
            kinds[-1][1].append(line)
        else:
            kinds.append((kind, [line]))
    for kind, lines in kinds:
        if kind == "code":
            pieces.extend(_code_pieces(lines))
            continue
        # What follows code or a table starts a line of its own.
        first = bool(pieces)
        blocks = lines if kind == "row" else ["\n".join(lines)]
        for block in blocks:
            whole = kind == "row" and token_counter.count(block) <= budget
            for sentence in [block] if whole else _SENTENCE_SPLIT_RE.split(block):
                if sentence.strip():
                    pieces.append(_Piece(sentence, own_line=first))
                    first = False
    return pieces


def _pieces(section: DocumentSection, budget: int, token_counter: TokenCounter) -> list[_Piece]:
    if section.line_rows is not None:
        # A table: one unit per row, never split at a full stop inside a cell, and
        # never joined to the next row (rows are separated by single newlines,
        # which the sentence splitter doesn't break on — a 50-row block used to be
        # one "sentence" packed word by word, so chunks started mid-row).
        sentences = section.text.split("\n")
        if len(section.line_rows) != len(sentences):
            # Every chunk of the section then loses its row label.
            logger.warning(
                "Section %r has %d lines but %d row numbers; labelling it without rows.",
                section.section,
                len(sentences),
                len(section.line_rows),
            )
            return [_Piece(sentence) for sentence in sentences]
        return [
            _Piece(sentence, row=row)
            for sentence, row in zip(sentences, section.line_rows, strict=True)
        ]
    if section.verbatim:
        # A blank line set the section apart from the one before.
        pieces = _code_pieces(section.text.split("\n"))
        return [replace(each, after_blank=True) for each in pieces[:1]] + pieces[1:]
    if section.line_units:
        return [_Piece(sentence) for sentence in section.text.split("\n")]
    if section.fenced:
        return _fenced_pieces(section.text, budget, token_counter)
    if not section.whole_rows:
        return [_Piece(sentence) for sentence in _SENTENCE_SPLIT_RE.split(section.text)]
    pieces = []
    after_row = False
    for sentence in _whole_row_sentences(section.text, budget, token_counter):
        if sentence.strip():
            pieces.append(_Piece(sentence, own_line=after_row))
            after_row = " ".join(sentence.split()).startswith(_ROW_START)
    return pieces


def _sentence_units(
    group: list[DocumentSection], budget: int, token_counter: TokenCounter
) -> list[_Unit]:
    """Flatten a group's sections into sentence units, splitting oversized sentences."""

    units: list[_Unit] = []
    for section in group:
        for piece in _pieces(section, budget, token_counter):
            # Collapse intra-sentence whitespace (newlines, runs of spaces) to single
            # spaces so chunk text is clean and stable regardless of source formatting.
            sentence = " ".join(piece.text.split())
            if not sentence:
                continue
            indent = piece.text[: len(piece.text) - len(piece.text.lstrip())] * piece.verbatim
            parts = _split_oversized(sentence, budget, token_counter)
            if piece.verbatim and len(parts) == 1:
                # Spaces inside a line too: a log's columns.
                parts = [(piece.text.lstrip(), parts[0][1])]
            first = True
            for text, tokens in parts:
                units.append(
                    _Unit(
                        text=indent + text if first else text,
                        tokens=tokens,
                        page=section.page,
                        section=section.section,
                        row=piece.row,
                        row_label_prefix=section.row_label_prefix,
                        own_line=section.line_units or (piece.own_line and first),
                        after_blank=piece.after_blank and first,
                    )
                )
                first = False
    return units


def window_label(window: list[_Unit]) -> str:
    """A chunk's section label: the rows it holds when it is all table rows
    ("Rows 4-17", "Row 9"), else its first unit's section."""

    rows = [unit.row for unit in window]
    if any(row is None for row in rows):
        return window[0].section
    numbers = [row for row in rows if row is not None]
    first, last = min(numbers), max(numbers)
    span = f"Row {first}" if first == last else f"Rows {first}-{last}"
    return f"{window[0].row_label_prefix}{span}"


def window_pages(window: list[_Unit]) -> tuple[int, int | None]:
    """A chunk's page, and its last page when it runs onto later ones (else None)."""

    first = window[0].page
    last = max(unit.page for unit in window)
    return first, (last if last != first else None)


def _split_oversized(
    sentence: str, budget: int, token_counter: TokenCounter
) -> list[tuple[str, int]]:
    """Greedily pack a single sentence's words into <=budget-token pieces.

    A sentence within budget is returned unchanged. A "word" longer than budget — a
    base64 blob, a long URL, a run of unspaced CJK — is cut by characters (see
    ``_split_long_word``); it used to be emitted whole and silently truncated by the
    embedder at 512 tokens. Each piece comes back with its token count so the caller
    doesn't tokenize every sentence a second time.
    """

    sentence_tokens = token_counter.count(sentence)
    if sentence_tokens <= budget:
        return [(sentence, sentence_tokens)]

    # Count each word once and accumulate, rather than re-tokenizing the whole running
    # string per word — that was O(words^2) tokenizer work on exactly the inputs that
    # reach this path (CSV row blocks, wide tables), which are the longest ones.
    # bge's WordPiece tokenizer pre-splits on whitespace, so (without special tokens)
    # the per-word sum equals the joined piece's real count; for any tokenizer that
    # merges across spaces it can only over-estimate, which errs toward smaller pieces.
    pieces: list[tuple[str, int]] = []
    current: list[str] = []
    current_tokens = 0
    words: list[tuple[str, int]] = []
    for word in sentence.split():
        word_tokens = token_counter.count(word)
        if word_tokens > budget:
            words.extend(_split_long_word(word, budget, token_counter))
        else:
            words.append((word, word_tokens))
    for word, word_tokens in words:
        if current and current_tokens + word_tokens > budget:
            pieces.append((" ".join(current), current_tokens))
            current = [word]
            current_tokens = word_tokens
        else:
            current.append(word)
            current_tokens += word_tokens
    if current:
        pieces.append((" ".join(current), current_tokens))
    return pieces


# A long run is measured this many characters per budget token at a time, not whole: a
# token is rarely more than a few characters, so the window holds several pieces, and
# measuring the whole remainder for every piece made a multi-megabyte base64 value
# quadratic (minutes of tokenizer work holding an ingest worker).
_SPLIT_WINDOW_CHARS_PER_TOKEN = 32


def _split_long_word(word: str, budget: int, token_counter: TokenCounter) -> list[tuple[str, int]]:
    """Cut one over-budget run of characters into pieces of at most ``budget`` tokens.

    The rest of the run is measured whole while it fits the window (every ordinary
    word, so their pieces are what they always were); past that, the window stands in
    for it, doubled while it doesn't yet exceed the budget.
    """

    pieces: list[tuple[str, int]] = []
    window = max(budget, 1) * _SPLIT_WINDOW_CHARS_PER_TOKEN
    start = 0
    while start < len(word):
        end = min(len(word), start + window)
        rest = word[start:end]
        total = token_counter.count(rest)
        while total <= budget and end < len(word):
            end = min(len(word), start + 2 * (end - start))
            rest = word[start:end]
            total = token_counter.count(rest)
        if total <= budget:
            pieces.append((rest, total))
            break
        # Start from the proportional guess and shrink until it fits; each piece takes
        # at least one character, so this always advances.
        length = max(1, len(rest) * budget // total)
        piece_tokens = token_counter.count(rest[:length])
        while length > 1 and piece_tokens > budget:
            length = max(1, length * budget // max(piece_tokens, 1) - 1)
            piece_tokens = token_counter.count(rest[:length])
        pieces.append((rest[:length], piece_tokens))
        start += length
    return pieces


def _window_units(units: list[_Unit], budget: int, overlap: int) -> list[list[_Unit]]:
    """Slide a token-bounded window over units with token-bounded overlap.

    Each window holds as many whole units as fit in ``budget`` (always at least one,
    guaranteeing forward progress). The next window starts by stepping back over the
    trailing units whose token sum is within ``overlap`` — but never so far that the
    window fails to advance by at least one unit.

    When the next unit doesn't fit beside that overlap, the overlap is a window of its
    own, and the window before gives those units up: both held them, so one passage was
    a repeat of the other's end. Dropping the short one instead was measured and is
    worse: the reranker reads only the start of a passage (``RERANK_MAX_PASSAGE_CHARS``),
    so sentences left at the end of a long one were found 70% of the time, not 100%.
    """

    windows: list[list[_Unit]] = []
    start = 0
    reached = 0  # where the window before this one ends
    total = len(units)
    while start < total:
        end = start
        window_tokens = 0
        while end < total and (end == start or window_tokens + units[end].tokens <= budget):
            window_tokens += units[end].tokens
            end += 1
        windows.append(units[start:end])
        if end >= total:
            break

        overlap_tokens = 0
        next_start = end
        while next_start > start + 1 and overlap_tokens + units[next_start - 1].tokens <= overlap:
            next_start -= 1
            overlap_tokens += units[next_start].tokens
        if next_start < end and overlap_tokens + units[end].tokens > budget:
            if next_start > reached:
                windows[-1] = units[start:next_start]
            else:
                # Shortened, this window would itself repeat the one before it: the next
                # one carries only the units that fit instead.
                while next_start < end and overlap_tokens + units[end].tokens > budget:
                    overlap_tokens -= units[next_start].tokens
                    next_start += 1
        reached = start + len(windows[-1])
        start = next_start

    return windows


def _group_sections_for_windowing(
    sections: list[DocumentSection],
) -> list[list[DocumentSection]]:
    """Group sections into runs that should be windowed as one continuous stream.

    Consecutive same-filename ``physical`` sections merge into one group (chunk
    overlap crosses the boundary between them); each ``semantic`` or ``isolated``
    section is always its own singleton group (windowed alone).
    """

    groups: list[list[DocumentSection]] = []
    for section in sections:
        if (
            section.boundary == "physical"
            and groups
            and groups[-1][-1].boundary == "physical"
            and groups[-1][-1].part == section.part
            and groups[-1][-1].filename == section.filename
        ):
            groups[-1].append(section)
        else:
            groups.append([section])
    return groups


def merge_tiny_semantic_sections(
    sections: list[DocumentSection],
    min_words: int,
) -> list[DocumentSection]:
    """Fold undersized Markdown heading sections into a neighbor before windowing.

    Only operates on ``boundary == "semantic"`` runs (Markdown headings) on one page —
    physical sections don't need this, cross-boundary windowing already absorbs short
    paragraphs/pages into their neighbors.
    """

    result: list[DocumentSection] = []
    index = 0
    while index < len(sections):
        if sections[index].boundary != "semantic":
            result.append(sections[index])
            index += 1
            continue
        run_start = index
        # Only within one page: a tiny section folded into the next one is cited under
        # that one's page, and in an EPUB (a chapter is a page) a short chapter's text
        # was cited as the next chapter. (CHUNKER_VERSION 5.)
        while (
            index < len(sections)
            and sections[index].boundary == "semantic"
            and sections[index].page == sections[run_start].page
            and sections[index].part == sections[run_start].part
        ):
            index += 1
        result.extend(_merge_semantic_run(sections[run_start:index], min_words))
    return result


def _merge_semantic_run(
    run: list[DocumentSection],
    min_words: int,
) -> list[DocumentSection]:
    """Group sections under ``min_words`` so none is chunked on its own as a scrap.

    Consecutive tiny sections are gathered into a section of their own, labelled by the
    first of them with real text, and cut as soon as the gathered text reaches
    ``min_words``. Only a scrap (under a third of ``min_words``: a bare heading, a
    one-line note) is folded into a neighbour — forward into the next section, or back
    into the previous one at the end of the run.

    It used to fold every tiny section into the next big one, and a trailing run back
    into the last: a policy's two short sections ("Receipts", "Reimbursement") became
    one chunk with its boilerplate introduction, labelled "About this policy", and a
    page of short FAQ answers became one chunk under the last question. The reranker
    scored the mileage rule at 0.35 inside that chunk and at 0.64 in its own section.
    (CHUNKER_VERSION 7.)
    """

    # At least 1: with MIN_SECTION_WORDS at 1 or 2, a section with no words was not a
    # scrap and became a chunk of its own.
    scrap = max(1, min_words // 3)
    merged: list[DocumentSection] = []
    pending: list[DocumentSection] = []

    def pending_words() -> int:
        return sum(len(section.text.split()) for section in pending)

    def gathered() -> DocumentSection:
        label = next((s for s in pending if len(s.text.split()) >= scrap), pending[0])
        return replace(label, text="\n\n".join(section.text for section in pending))

    for section in run:
        if len(section.text.split()) >= min_words:
            if pending and pending_words() >= scrap:
                merged.append(gathered())
            elif pending:
                section = replace(
                    section,
                    text="\n\n".join([*(s.text for s in pending), section.text]),
                )
            pending = []
            merged.append(section)
            continue
        pending.append(section)
        if pending_words() >= min_words:
            merged.append(gathered())
            pending = []
    if pending:
        if pending_words() >= scrap or not merged:
            merged.append(gathered())
        else:
            tail = "\n\n".join(section.text for section in pending)
            merged[-1] = replace(merged[-1], text=merged[-1].text + "\n\n" + tail)
    return merged

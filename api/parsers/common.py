"""What every parser shares: the section type, document errors, and text clean-up."""

from __future__ import annotations

import contextlib
import contextvars
import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from io import BytesIO
from typing import Literal
from zipfile import BadZipFile, ZipFile

from api.zip_safety import open_zip, too_many_entries

DEFAULT_SECTION = "Document"

# Longest section label any parser emits. The label is part of every chunk's embedded
# prefix ("filename › section"), so an uncapped one — a 2000-character Markdown heading —
# left a token or two of budget per chunk and turned one page into thousands of chunks.
MAX_SECTION_CHARS = 120


# infer_section: candidate first-lines that look like page furniture rather than an
# actual heading, so a PDF page's literal first line (often a page number or footer)
# doesn't become a meaningless citation section label.
_DIGITS_ONLY_RE = re.compile(r"^\d+$")


_PAGE_LABEL_RE = re.compile(r"^page\s+\d+$", re.IGNORECASE)


_ROMAN_NUMERAL_RE = re.compile(r"^[ivxlcdm]+$", re.IGNORECASE)


# Zip-based formats (DOCX, EPUB) are inflated in memory by their parsers, while
# MAX_UPLOAD_BYTES caps only the compressed size: a few-MB upload declaring gigabytes of
# XML would OOM the ingest worker. Real documents (images included) sit far below this.
ZIP_MAX_EXPANDED_BYTES = 256 * 1024 * 1024


class DocumentError(ValueError):
    """Base error for document parsing and chunking failures."""


class UnsupportedDocumentError(DocumentError):
    """Raised when an uploaded document type is not supported."""


class EmptyDocumentError(DocumentError):
    """Raised when a document has no extractable text."""


class DocumentTooLongError(DocumentError):
    """Raised when a document chunks into more passages than MAX_CHUNKS_PER_DOCUMENT."""


class DocumentParseError(DocumentError):
    """Raised when a supported document cannot be parsed."""


@dataclass(frozen=True)
class DocumentSection:
    """Extracted text with source metadata before chunking.

    ``boundary`` marks whether the edge before the *next* section is a physical
    artifact of the source format (a PDF page break, a plain-text paragraph break —
    safe for chunk windows to cross with overlap) or a semantic one (a Markdown
    heading — a real topic break that chunk windows must not cross). An ``isolated``
    section (a slide, a range of spreadsheet rows) is a unit of its own: windowed alone
    like a semantic one, and never folded into a neighbour however short it is, so its
    page and label stay exact — a one-line slide is still that slide.
    """

    filename: str
    page: int
    section: str
    text: str
    boundary: Literal["physical", "semantic", "isolated"] = "physical"
    # Table rows (CSV, XLSX): the spreadsheet row number of each line of ``text``. The
    # chunker then keeps each row whole and labels a chunk with the rows it really
    # holds ("<row_label_prefix>Rows 4-17"); ``section`` is used only without them.
    line_rows: tuple[int, ...] | None = None
    row_label_prefix: str = ""
    # Each line of ``text`` is one unit, on its own line in the chunk text, with no row
    # labels (a JSON document's ``path: value`` facts).
    line_units: bool = False
    # Lines starting with "| " are table rows (``table_text``) among paragraphs: each is one
    # unit, whatever sentences are in its cells, and a list's number stays with its item.
    whole_rows: bool = False
    # Source code, configuration and logs: each line is one unit and keeps its indentation,
    # and the blank lines between sections stay.
    verbatim: bool = False
    # Markdown holding fenced code or tables: a fence's lines are kept as with ``verbatim``
    # and a "| " row is one unit. The prose around them is split as it is without this.
    fenced: bool = False
    # The file's own date (``documents.document_date``), the same on every section.
    doc_date: float | None = None
    # Which attachment of an email it is from ("" for the document's own text): no
    # passage crosses from one to another.
    part: str = ""


# A fenced code block's opening/closing line: three or more backticks or tildes. Lines
# inside one are code — a "# comment" in a bash block is not a heading.
_CODE_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


class FenceTracker:
    """Tracks whether a line sits inside a fenced code block (CommonMark rules).

    A fence closes on a line of the same character at least as long as the opener; an
    unclosed fence runs to the end of the document.
    """

    def __init__(self) -> None:
        self._open: str | None = None

    def is_code(self, line: str) -> bool:
        """Feed one line; True when it is a fence line or inside a fenced block."""

        match = _CODE_FENCE_RE.match(line)
        if self._open is None:
            if match:
                self._open = match.group(1)
                return True
            return False
        if match and match.group(1)[0] == self._open[0] and len(match.group(1)) >= len(self._open):
            if not line.strip().strip(match.group(1)[0]):
                self._open = None
        return True


# Ligature characters, written out ("ﬁnance" never matched a search for "finance"), and
# invisible characters that split a word in two for BM25 ("infor\u00admation" was
# "infor" + "mation"): soft hyphen, zero-width space, word joiner, a BOM mid-text. The
# zero-width joiner and non-joiner stay — Persian, Indic scripts and emoji need them —
# and so does everything NFKC would also rewrite (², ½, ™, full-width forms).
_TEXT_CLEANUP = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
        "\u00ad": None,
        "\u200b": None,
        "\u2060": None,
        "\ufeff": None,
    }
)


# Half of a surrogate pair on its own (a JSON "\\ud83d" with no partner, a cut-off
# RTF \\uN): not a character, and not encodable — hashing a chunk's id failed on it.
_LONE_SURROGATE_RE = re.compile(f"[{chr(0xD800)}-{chr(0xDFFF)}]")


def clean_text(text: str) -> str:
    """``text`` with ligature characters written out, word-splitting invisible
    characters removed and lone surrogates replaced. Applied to every parsed section
    and to questions alike."""

    cleaned = text.translate(_TEXT_CLEANUP)
    try:
        cleaned.encode("utf-8")
    except UnicodeEncodeError:
        cleaned = _LONE_SURROGATE_RE.sub(chr(0xFFFD), cleaned)
    return cleaned


def normalize_text(text: str) -> str:
    """Normalize line endings and trim surrounding whitespace."""

    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def cap_section(label: str) -> str:
    """A section label cut to ``MAX_SECTION_CHARS``; ``DEFAULT_SECTION`` when empty."""

    return label[:MAX_SECTION_CHARS] or DEFAULT_SECTION


def infer_section(text: str, skip: Collection[str] = ()) -> str:
    """Infer a stable section label when richer structure is unavailable.

    Skips candidate first-lines that look like page furniture — a bare page number,
    a "Page N" label, or a lone roman numeral — since PDF page text often has exactly
    one of these as its literal first line, which would otherwise become a
    meaningless citation section label. Falls back to the first non-blank line if
    every candidate line looks like furniture. Lines in ``skip`` (casefolded, spaces
    collapsed: a PDF's running line kept on its first page) are passed over too.
    """

    first_candidate: str | None = None
    for line in text.splitlines():
        candidate = line.strip().strip("#").strip()
        if not candidate or " ".join(candidate.split()).casefold() in skip:
            continue
        if first_candidate is None:
            first_candidate = candidate
        if _looks_like_page_furniture(candidate):
            continue
        return cap_section(candidate)
    if first_candidate is not None:
        return cap_section(first_candidate)
    return DEFAULT_SECTION


def _looks_like_page_furniture(candidate: str) -> bool:
    """True for page numbers/footers unlikely to be a meaningful heading."""

    if len(candidate) < 3:
        return True
    if _DIGITS_ONLY_RE.match(candidate):
        return True
    if _PAGE_LABEL_RE.match(candidate):
        return True
    if _ROMAN_NUMERAL_RE.match(candidate):
        return True
    return False


# Entries a single zip-based document (DOCX, XLSX, PPTX, ODF, EPUB) may hold. Real ones
# hold dozens to a few thousand; ``ZipFile()`` builds an object per entry before anything
# can count them, so a 50 MB file of empty entries cost about 550 MB and 25 s to open.
ZIP_DOCUMENT_MAX_ENTRIES = 10_000


def check_zip_expanded_size(filename: str, content: bytes, kind: str, limit: int) -> None:
    """Refuse a zip-based document with too many entries, or whose members would inflate
    past ``limit`` bytes."""

    if too_many_entries(BytesIO(content), ZIP_DOCUMENT_MAX_ENTRIES):
        raise DocumentParseError(
            f"{kind} '{filename}' holds more than {ZIP_DOCUMENT_MAX_ENTRIES} files, more "
            "than a document needs."
        )
    try:
        with open_zip(BytesIO(content)) as archive:
            expanded = sum(member.file_size for member in archive.infolist())
    except BadZipFile as exc:
        raise DocumentParseError(f"Could not parse {kind} '{filename}'.") from exc
    if expanded > limit:
        raise DocumentParseError(
            f"{kind} '{filename}' expands to {expanded // (1024 * 1024)} MiB, over the "
            f"{limit // (1024 * 1024)} MiB limit."
        )


# XML members of an Office file (XLSX, PPTX) a DTD could hide in.
_OFFICE_XML_SUFFIXES = (".xml", ".rels", ".vml")
# In every encoding an XML parser detects on its own (from a BOM or the first bytes):
# matching only ASCII let a UTF-16 member carry a DTD past the check.
_DTD_MARKERS = tuple(
    marker.encode(encoding)
    for marker in ("<!DOCTYPE", "<!ENTITY")
    for encoding in ("ascii", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
)
_DTD_MARKER_MAX_BYTES = max(len(marker) for marker in _DTD_MARKERS)
_DTD_SCAN_BLOCK = 64 * 1024


def declares_dtd(xml: bytes) -> bool:
    """True when ``xml`` holds a DTD or entity declaration, in any XML encoding."""

    return any(marker in xml for marker in _DTD_MARKERS)


def refuse_zip_xml_dtd(filename: str, content: bytes, kind: str) -> None:
    """Refuse an Office file whose XML declares a DTD or an entity.

    Office Open XML never needs either, and refusing them up front rules out entity
    expansion and external-entity tricks whatever the XML library would do with them —
    the EPUB parser's stance. Members are scanned in blocks, never read whole.
    """

    try:
        with ZipFile(BytesIO(content)) as archive:
            for info in archive.infolist():
                if not info.filename.lower().endswith(_OFFICE_XML_SUFFIXES):
                    continue
                with archive.open(info) as handle:
                    tail = b""
                    while block := handle.read(_DTD_SCAN_BLOCK):
                        window = tail + block
                        if declares_dtd(window):
                            raise DocumentParseError(
                                f"{kind} '{filename}' declares an XML DTD, which DocRAG "
                                "does not read."
                            )
                        tail = window[-_DTD_MARKER_MAX_BYTES:]
    except DocumentParseError:
        raise
    except Exception as exc:  # BadZipFile, a CRC error, an encrypted member, ...
        raise DocumentParseError(f"Could not parse {kind} '{filename}'.") from exc


_CELL_LINE_BREAK_RE = re.compile(r"[ \t]*[\r\n]+[ \t]*")


def render_row(header: list[str], row: list[str]) -> str:
    """Render one table row as "col1: v1; col2: v2" so any chunk slice self-describes.

    Empty cells are left out; a column without a header is named by its position. A
    line break inside a cell becomes a space: a row is one line, and the chunker's one
    row label per line (``DocumentSection.line_rows``) relies on it.
    """

    parts: list[str] = []
    for index, value in enumerate(row):
        cell = _CELL_LINE_BREAK_RE.sub(" ", value.strip())
        if not cell:
            continue
        column = header[index] if index < len(header) and header[index] else f"col{index + 1}"
        parts.append(f"{column}: {cell}")
    return "; ".join(parts)


def table_text(titles: Iterable[str], rows: Iterable[str]) -> str:
    """A table among paragraphs: its titles, then its rows, each "| ..." on a line of its
    own, where the chunker breaks (``DocumentSection.whole_rows``)."""

    lines = "\n".join(f"| {row}" for row in rows if row.strip())
    return "\n\n".join(part for part in (*titles, lines) if part)


_BLANK_LINES_RE = re.compile(r"\n\s*\n")


def as_paragraphs(text: str) -> str:
    """Text whose every line is a paragraph (a slide's text box), with the blank line
    between them that the chunker breaks at: a list of bullets was one long sentence."""

    return "\n\n".join(line for line in text.split("\n") if line.strip())


def as_one_item(text: str) -> str:
    """A list item's text without blank lines, which would cut it in two."""

    return _BLANK_LINES_RE.sub("\n", text)


def row_groups(
    header: list[str], rows: Sequence[tuple[int, list[str]]], per_group: int
) -> Iterator[tuple[int, int, list[tuple[int, str]]]]:
    """``rows`` (spreadsheet row number, cells) in groups of ``per_group``, each as
    ``(first number, last number, [(number, rendered row)])`` without the rows that
    render empty; a group with nothing left is skipped. CSV and XLSX label their
    sections from the numbers."""

    for start in range(0, len(rows), per_group):
        group = rows[start : start + per_group]
        rendered = [(number, render_row(header, cells)) for number, cells in group]
        rendered = [(number, line) for number, line in rendered if line]
        if rendered:
            yield group[0][0], group[-1][0], rendered


# Money and percent signs around a number, as a sheet shows them ("$1,200.30", "25%").
_NUMBER_SIGNS_RE = re.compile(
    r"[,%$€£¥₹₩₽₺₪₫฿]|\b(?:USD|EUR|GBP|CHF|INR|JPY|CNY|CAD|AUD|SEK|NOK|DKK|PLN|CZK|kr|zł|Kč)\b"
)


def looks_numeric(text: str) -> bool:
    """Whether a cell holds a number, however it is written ("-5", "25%", "$1,200")."""

    if not any(char.isdigit() for char in text):
        return False
    try:
        float(_NUMBER_SIGNS_RE.sub("", text).strip())
    except ValueError:
        return False
    return True


_YEAR_RE = re.compile(r"(?:19|20)\d\d")


def names_no_column(row: Sequence[str], at: int, body: Sequence[Sequence[str]]) -> bool:
    """Whether the cell at ``at`` is a value rather than the name of the column under it:
    a number, unless it is a year above values that aren't all years too ("2024 | 2025"
    over amounts, but not a row "Ada | 1990 | 2010" over another such row)."""

    cell = row[at].strip() if at < len(row) else ""
    if not looks_numeric(cell):
        return False
    below = (under[at].strip() for under in body if at < len(under))
    return not _YEAR_RE.fullmatch(cell) or all(
        _YEAR_RE.fullmatch(value) for value in below if value
    )


# Rows above a table's header looked at for a title; more is not a title block.
MAX_TITLE_ROWS = 5


def split_title_rows(
    records: list[tuple[int, list[str]]],
) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """A sheet's title rows, and its records from the header row on.

    "Sales report 2026" alone above "Region | Q1 | Q2" was taken for the header, so every
    row read "Sales report 2026: North; col2: 10". Rows count as a title only when
    each has one value (or one repeated: a merge) in the first column and the row under
    them is surely a header: names, no numbers but years, over three or more columns, or two
    with nothing but numbers under one of them. Anything less clear is read as before.
    """

    titles: list[str] = []
    for _, cells in records[: MAX_TITLE_ROWS + 1]:
        filled = {cell.strip() for cell in cells if cell.strip()}
        if len(filled) != 1 or not cells[0].strip():
            break
        titles.append(" ".join(filled.pop().split()))
    rest = records[len(titles) :]
    if not titles or len(titles) > MAX_TITLE_ROWS or len(rest) < 2:
        return [], records
    if not _surely_header(rest[0][1], [row for _, row in rest[1:]]):
        return [], records
    return titles, rest


def _surely_header(cells: Sequence[str], body: Sequence[Sequence[str]]) -> bool:
    """Whether the row under a title names the columns of ``body``, as
    ``split_title_rows`` says; "Email | a@b.c" under "Contact" doesn't."""

    header = [cell.strip() for cell in cells]
    named = [at for at, cell in enumerate(header) if cell]
    if len(named) < 2 or any(names_no_column(header, at, body) for at in named):
        return False
    years = [header[at] for at in named if looks_numeric(header[at])]
    if len(set(years)) < len(years):
        return False
    if len(named) > 2:
        return True
    if years:
        # "Founded | 1999" may be a card's first line; "(blank) | 2024 | 2025" is a header.
        return len(years) == 2 and named[0] > 0 and any(row and row[0].strip() for row in body)
    columns = ([row[at].strip() for row in body if at < len(row)] for at in named)
    return any(
        any(column) and all(looks_numeric(cell) for cell in column if cell) for column in columns
    )


def split_merged_header(
    rows: Sequence[list[str]],
    spans: Sequence[Sequence[tuple[int, int]]],
    header_rows: int | None = None,
) -> tuple[list[str], list[str], list[list[str]]]:
    """A document table's titles, its header and the rows under it. ``spans``: each
    row's cells merged across columns, as (first, one past the last); a merged cell's
    text is in its first column.

    A title merged across the table is no column's name ("Sales 2026: North"), and a
    header of two rows is one: "Q1" merged over "Plan" and "Actual" heads "Q1 Plan" and
    "Q1 Actual", where each row used to say "Q1: 10; Q1: 12". Only what the merges show
    is read so: a title spans every column, and the second row has text under merged
    cells alone (or repeats the cell it is merged down from). ``header_rows``: how many
    of the first rows are marked as headers, where the format says; without it, a title
    is one only above a row that is surely a header.
    """

    limit = len(rows) if header_rows is None else header_rows - 1
    width = max((len(row) for row in rows), default=0)
    titles: list[str] = []
    while len(titles) < min(len(rows) - 2, MAX_TITLE_ROWS, limit):
        row = rows[len(titles)]
        whole = any(first == 0 and end >= width > 1 for first, end in spans[len(titles)])
        if not whole or not row[0].strip():
            break
        titles.append(" ".join(row[0].split()))
    left = None if header_rows is None else header_rows - len(titles)
    header, body = _merged_header(rows[len(titles) :], spans[len(titles) :], width, left)
    if titles and header_rows is None and not _surely_header(header, body):
        return [], *_merged_header(rows, spans, width, None)
    return titles, header, body


def data_under_merges(under: Collection[int], body: Sequence[Sequence[str]]) -> bool:
    """Whether the row under merged headings may as well be the first of the data: every
    column with text is under one ("Name" and "Address" over two columns each, "Contact"
    over a card), and none is a name with nothing but numbers below it."""

    filled = {at for row in body for at, cell in enumerate(row) if cell.strip()}
    if not filled <= set(under):
        return False
    for at, name in enumerate(body[0]):
        below = [row[at].strip() for row in body[1:] if at < len(row) and row[at].strip()]
        if name.strip() and below and all(looks_numeric(cell) for cell in below):
            return False
    return True


def _merged_header(
    rows: Sequence[list[str]],
    spans: Sequence[Sequence[tuple[int, int]]],
    width: int,
    marked: int | None,
) -> tuple[list[str], list[list[str]]]:
    """The header (its first row, and the second where merges show it is one) and the
    rows under it."""

    if not rows:
        return [], []
    header = [cell.strip() for cell in rows[0]] + [""] * (width - len(rows[0]))
    under: set[int] = set()
    for first, end in spans[0]:
        if first < width and header[first]:
            under.update(range(first, min(end, width)))
            header[first:end] = [header[first]] * (min(end, width) - first)
    body = list(rows[1:])
    if not under or len(body) < 2:
        return header, body
    if data_under_merges(under, body) if marked is None else marked < 2:
        return header, body
    second = [cell.strip() for cell in body[0]]
    beneath = [column for column, cell in enumerate(second) if cell and column in under]
    if (
        not beneath
        or any(names_no_column(second, column, body[1:]) for column in beneath)
        or any(
            cell and column not in under and cell != header[column]
            for column, cell in enumerate(second)
        )
    ):
        return header, body
    for column in under:
        lower = second[column] if column < len(second) else ""
        if lower and lower != header[column]:
            header[column] = f"{header[column]} {lower}"
    return header, body[1:]


# How much of a table's title goes into its rows' label (and so into every passage).
_TITLE_LABEL_CHARS = 50


def title_label(titles: Sequence[str]) -> str:
    """A table's title as the start of its row labels ("Sales report 2026 · ")."""

    return f"{titles[0][:_TITLE_LABEL_CHARS].strip()} · " if titles else ""


def title_text(titles: Sequence[str]) -> str:
    """The title rows as text of their own, when the label doesn't hold all of them."""

    whole = len(titles) == 1 and len(titles[0]) <= _TITLE_LABEL_CHARS
    return "" if whole else "\n".join(titles)


@dataclass(frozen=True)
class Table:
    """A sheet's table as its rows are indexed: what a calculation reads."""

    name: str
    header: list[str]
    # Each row's number in the sheet, and its cells.
    rows: list[tuple[int, list[str]]]
    # The sheet's place in the file: its passages' page.
    page: int = 1
    # Positions (in ``header``) of the columns holding formulas without a saved value.
    unsaved_columns: frozenset[int] = frozenset()
    # What separates a text file's cells ("" for a workbook), which hints at how it
    # writes its numbers.
    separator: str = ""
    # Whether it writes "1.234,5" (``table_query``); None when nothing says.
    decimal_comma: bool | None = False
    # The sheet's own name, where it holds several tables and ``name`` says which.
    sheet: str = ""
    # Whether it is one table for sure (Excel's own), and whether where it starts or ends
    # is only likely (``sheet_tables``).
    is_list: bool = False
    unsure: bool = False
    # The numbers of the rows under a blank one. None: every gap in the numbers is one (a
    # text file has no hidden rows).
    after_blank: frozenset[int] | None = None


class StoredCell(str):
    """A cell's text as the sheet shows it, with what is stored under it: "1,1" is 1.111
    rounded, and only the stored one adds up."""

    __slots__ = ("stored",)

    stored: str

    def __new__(cls, shown: str, stored: str) -> StoredCell:
        cell = super().__new__(cls, shown)
        cell.stored = stored
        return cell


_tables: contextvars.ContextVar[list[Table] | None] = contextvars.ContextVar("tables", default=None)


@contextlib.contextmanager
def collecting_tables() -> Iterator[list[Table]]:
    """Gather the tables the spreadsheet parsers read while the block runs
    (``table_query``): the rows an index of the file holds, still in their cells."""

    tables: list[Table] = []
    token = _tables.set(tables)
    try:
        yield tables
    finally:
        _tables.reset(token)


def tables_wanted() -> bool:
    return _tables.get() is not None


def note_table(table: Table) -> None:
    tables = _tables.get()
    if tables is not None:
        tables.append(table)


# Whether struck-out text is read (INDEX_HIDDEN_CONTENT), for the parse under way: set by
# ``documents.parse_document_bytes``, read wherever a format says text is struck out.
_struck_out_kept: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "struck_out_kept", default=False
)


@contextlib.contextmanager
def keeping_struck_out(kept: bool) -> Iterator[None]:
    """Read struck-out text while the block runs (``kept``), or leave it out."""

    token = _struck_out_kept.set(kept)
    try:
        yield
    finally:
        _struck_out_kept.reset(token)


def leaves_out_struck(text: str) -> bool:
    """Whether ``text``, struck out in its document, is left out: "~~500~~ 600 EUR" read
    "500 600 EUR", the old fee beside the new. The reader is told once per document."""

    if _struck_out_kept.get():
        return False
    if text.strip():
        note_parse_warning("Struck-out text was left out (INDEX_HIDDEN_CONTENT=true indexes it).")
    return True


# What a parse left out or couldn't read, for the job result (not only the log): a
# cap reached, a page OCR failed on. Collected per parse (``collect_parse_warnings``);
# outside one, noting is a no-op.
_parse_warnings: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "parse_warnings", default=None
)
# Kept per document, at most.
MAX_PARSE_WARNINGS = 20


def note_parse_warning(text: str) -> None:
    """Tell whoever reads this document's job result that part of it was not read."""

    collected = _parse_warnings.get()
    if collected is not None and len(collected) < MAX_PARSE_WARNINGS and text not in collected:
        collected.append(text[:300])


@contextlib.contextmanager
def collect_parse_warnings() -> Iterator[list[str]]:
    """The warnings noted while the block runs."""

    collected: list[str] = []
    token = _parse_warnings.set(collected)
    try:
        yield collected
    finally:
        _parse_warnings.reset(token)


_FRONT_MATTER_MAX_BYTES = 64 * 1024


def front_matter_tags(content: bytes) -> list[str]:
    """The ``tags:`` of a Markdown file's YAML front matter (``---`` on its first line),
    as an inline list (``tags: [a, b]`` or ``tags: a, b``) or a block of ``- a`` lines;
    ``[]`` when there is none. Read without a YAML library: only that one key."""

    head = content[:_FRONT_MATTER_MAX_BYTES].decode("utf-8", errors="replace").lstrip("\ufeff")
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return []
    found: list[str] = []
    in_block = False
    for line in lines[1:]:
        if line.strip() in ("---", "..."):
            break
        if in_block:
            item = line.strip()
            if item.startswith("- "):
                found.append(item[2:])
                continue
            if not item:
                continue
            in_block = False
        key, sep, value = line.partition(":")
        if not sep or key.strip().lower() != "tags" or line[:1].isspace():
            continue
        value = value.strip()
        if not value:
            in_block = True
            continue
        found.extend(value.strip("[]").split(","))
    else:
        return []  # no closing line: not front matter
    return [tag.strip().strip("\"'") for tag in found if tag.strip().strip("\"'")]

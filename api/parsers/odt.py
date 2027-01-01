"""OpenDocument text (.odt): LibreOffice's and Google Docs' export format."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection
from decimal import Decimal, InvalidOperation
from io import BytesIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from api.parsers.common import (
    ZIP_MAX_EXPANDED_BYTES,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    StoredCell,
    as_one_item,
    cap_section,
    check_zip_expanded_size,
    infer_section,
    leaves_out_struck,
    normalize_text,
    note_parse_warning,
    refuse_zip_xml_dtd,
    render_row,
    split_merged_header,
    table_text,
    tables_wanted,
)

ODT_MAX_EXPANDED_BYTES = ZIP_MAX_EXPANDED_BYTES

_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_STYLE = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
_PRESENTATION = "{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}"
_DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"


class HiddenStyles:
    """The automatic styles of an OpenDocument that hide what uses them: text shown
    nowhere (``text:display="none"``), sheets (``table:display="false"``) and slides
    (``presentation:visibility="hidden"``) — INDEX_HIDDEN_CONTENT leaves them out, as
    it does Office's hidden text, sheets and slides."""

    def __init__(
        self, root: ElementTree.Element, styles_root: ElementTree.Element | None = None
    ) -> None:
        self.text: set[str] = set()
        self.table: set[str] = set()
        self.page: set[str] = set()
        # Styles that strike their text out: the nearest that says so either way.
        self.struck: set[str] = set()
        strikes: dict[str, bool] = {}
        # Named styles live in styles.xml, and a style hides what its parent
        # (``style:parent-style-name``) hides: only content.xml's own automatic styles
        # were read, so a paragraph styled "Hidden note" was indexed.
        flags: dict[str, set[str]] = {}
        parents: dict[str, str] = {}
        containers = [root.find(f"{_OFFICE}automatic-styles")]
        if styles_root is not None:
            containers += [
                styles_root.find(f"{_OFFICE}styles"),
                styles_root.find(f"{_OFFICE}automatic-styles"),
            ]
        for styles in containers:
            for style in styles if styles is not None else ():
                name = style.get(f"{_STYLE}name")
                if not name:
                    continue
                parent = style.get(f"{_STYLE}parent-style-name")
                if parent:
                    parents.setdefault(name, parent)
                found = flags.setdefault(name, set())
                for properties in style:
                    line = properties.get(f"{_STYLE}text-line-through-style") or properties.get(
                        f"{_STYLE}text-line-through-type"
                    )
                    if line:
                        strikes.setdefault(name, line != "none")
                    if properties.get(f"{_TEXT}display") == "none":
                        found.add("text")
                    if properties.get(f"{_TABLE}display") == "false":
                        found.add("table")
                    if properties.get(f"{_PRESENTATION}visibility") == "hidden":
                        found.add("page")
        decided: set[str] = set()
        for name in flags:
            inherited: set[str] = set()
            current: str | None = name
            seen: set[str] = set()
            while current is not None and current not in seen and len(seen) < 64:
                seen.add(current)
                inherited |= flags.get(current, set())
                if current in strikes and name not in decided:
                    decided.add(name)
                    if strikes[current]:
                        self.struck.add(name)
                current = parents.get(current)
            if "text" in inherited:
                self.text.add(name)
            if "table" in inherited:
                self.table.add(name)
            if "page" in inherited:
                self.page.add(name)

    def hides_text(self, element: ElementTree.Element) -> bool:
        if element.tag in (f"{_TEXT}hidden-text", f"{_TEXT}hidden-paragraph"):
            return True
        if element.get(f"{_TEXT}display") == "none":  # a hidden section
            return True
        return element.get(f"{_TEXT}style-name") in self.text or self.strikes_out(element)

    def strikes_out(self, element: ElementTree.Element) -> bool:
        """Struck-out text (a span, or a whole paragraph), which is left out too."""

        return element.get(f"{_TEXT}style-name") in self.struck and leaves_out_struck(
            "".join(element.itertext())
        )


def read_odf(archive: ZipFile) -> tuple[ElementTree.Element, ElementTree.Element | None]:
    """An OpenDocument's content.xml, and its styles.xml when it has one (where the
    named styles a hidden paragraph can use are)."""

    root = ElementTree.fromstring(archive.read("content.xml"))  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
    try:
        styles = ElementTree.fromstring(archive.read("styles.xml"))  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
    except KeyError:
        styles = None
    return root, styles


def warn_hidden(filename: str, count: int, what: str) -> None:
    """Tell the parse's reader (preview, the job) that hidden content was left out."""

    if count:
        note_parse_warning(
            f"{count} hidden {what} in '{filename}' left out (INDEX_HIDDEN_CONTENT=true "
            "indexes them)."
        )


# Containers whose children are read in order as blocks of their own.
_BLOCK_CONTAINERS = frozenset(
    {
        f"{_TEXT}section",
        f"{_TEXT}list",
        f"{_TEXT}list-item",
        f"{_TEXT}list-header",
        f"{_TEXT}index-body",
        f"{_TEXT}numbered-paragraph",
    }
)
# Text boxes and drawn shapes anchored to the page sit beside the paragraphs, not in one.
_PAGE_ANCHORED = frozenset({f"{_DRAW}frame", f"{_DRAW}custom-shape", f"{_DRAW}g"})
# Never body text: the record of deleted tracked changes, and generated tables of
# contents' templates.
_SKIPPED = frozenset(
    {
        f"{_TEXT}tracked-changes",
        f"{_TEXT}sequence-decls",
        f"{_TEXT}table-of-content-source",
        f"{_TEXT}alphabetical-index-source",
        f"{_OFFICE}forms",
    }
)
# A run of spaces (``text:s``) is at most this long: the count is an attribute, so a
# few bytes could ask for gigabytes of spaces the zip-size check never sees.
_MAX_SPACE_RUN = 100
# Repeated cells with text are written out at most this many times.
_MAX_REPEATED_CELLS = 64
# Elements nested deeper than this are read as plain text, not walked further: a
# crafted file nests far past Python's recursion limit.
_MAX_DEPTH = 64


def _count(element: ElementTree.Element, attribute: str, cap: int) -> int:
    """A repeat count from ``attribute``, 1 when it is missing or not a number, at most
    ``cap``."""

    try:
        return max(1, min(int(element.get(attribute, "1") or 1), cap))
    except ValueError:
        return 1


def parse_odt_document(
    filename: str, content: bytes, *, hidden: bool = False
) -> list[DocumentSection]:
    """Extract an ODT's paragraphs, lists and tables in reading order, one section per
    heading (text before the first heading is labelled from its own first line).

    ODT has no fixed pages, so every section is page 1, as for DOCX. A table becomes
    one "header: value; ..." line per row. Hidden text (a hidden section, paragraph or
    span) is left out unless ``hidden`` (INDEX_HIDDEN_CONTENT).
    """

    check_zip_expanded_size(filename, content, "ODT", ODT_MAX_EXPANDED_BYTES)
    refuse_zip_xml_dtd(filename, content, "ODT")
    try:
        with ZipFile(BytesIO(content)) as archive:
            root, styles_root = read_odf(archive)
    except (BadZipFile, KeyError, ElementTree.ParseError, OSError) as exc:
        raise DocumentParseError(f"Could not parse ODT '{filename}'.") from exc

    body = root.find(f"{_OFFICE}body/{_OFFICE}text")
    if body is None:
        raise EmptyDocumentError(f"ODT '{filename}' has no text body.")

    styles = None if hidden else HiddenStyles(root, styles_root)
    skipped = 0
    sections: list[DocumentSection] = []
    label: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        text = "\n\n".join(block for block in buffer if block).strip()
        if text:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=label if label is not None else infer_section(text.removeprefix("| ")),
                    text=text,
                    boundary="semantic",
                    whole_rows=True,
                )
            )

    def visit(element: ElementTree.Element, depth: int = 0, listed: bool = False) -> None:
        nonlocal label, buffer, skipped
        if depth > _MAX_DEPTH:
            text = normalize_text(" ".join(element.itertext()))
            if text:
                buffer.append(text)
            return
        for child in element:
            if child.tag in _SKIPPED:
                continue
            if styles is not None and styles.hides_text(child):
                skipped += not styles.strikes_out(child)
                continue
            if child.tag == f"{_TEXT}h":
                heading = normalize_text(_inline_text(child, styles=styles))
                if heading:
                    flush()
                    # Without the notes that follow it.
                    label = cap_section(normalize_text(_inline(child, 0, styles, [])))
                    buffer = [heading]
            elif child.tag == f"{_TEXT}p":
                paragraph = normalize_text(_inline_text(child, styles=styles))
                if paragraph:
                    buffer.append(as_one_item(paragraph) if listed else paragraph)
            elif child.tag == f"{_TABLE}table":
                buffer.append(_table_text(child, styles))
            elif child.tag in _PAGE_ANCHORED:
                # Its paragraphs only: a picture's title is no text of the document.
                boxed = "\n".join(
                    normalize_text(_inline_text(paragraph, styles=styles))
                    for paragraph in _visible_paragraphs(child, styles)
                ).strip()
                if boxed:
                    buffer.append(boxed)
            elif child.tag in _BLOCK_CONTAINERS:
                visit(child, depth + 1, listed or child.tag == f"{_TEXT}list")

    visit(body)
    flush()
    warn_hidden(filename, skipped, "passage(s)")
    if not sections:
        raise EmptyDocumentError(f"ODT '{filename}' has no extractable text.")
    return sections


def _inline_text(element: ElementTree.Element, *, styles: HiddenStyles | None = None) -> str:
    """A paragraph's text with ODF's whitespace elements written out; with ``styles``,
    without its hidden spans. The notes it refers to follow it, a line each ("Footnote:
    ..."), as a DOCX's do: read in place, "40" with note 1 became "401"."""

    notes: list[str] = []
    text = _inline(element, 0, styles, notes)
    return "\n".join([text, *notes])


def _inline(
    element: ElementTree.Element, depth: int, styles: HiddenStyles | None, notes: list[str]
) -> str:
    if depth > _MAX_DEPTH:
        return " ".join(element.itertext())
    parts: list[str] = [element.text or ""]
    for child in element:
        if styles is not None and styles.hides_text(child):
            pass
        elif child.tag == f"{_TEXT}s":
            parts.append(" " * _count(child, f"{_TEXT}c", _MAX_SPACE_RUN))
        elif child.tag == f"{_TEXT}tab":
            parts.append("\t")
        elif child.tag == f"{_TEXT}line-break":
            parts.append("\n")
        elif child.tag in (f"{_TEXT}tracked-changes", f"{_OFFICE}annotation"):
            pass
        elif child.tag == f"{_TEXT}note":
            body = child.find(f"{_TEXT}note-body")
            said = "" if body is None else _inline(body, depth + 1, styles, notes)
            if said.strip():
                kind = "Endnote" if child.get(f"{_TEXT}note-class") == "endnote" else "Footnote"
                notes.append(f"{kind}: {' '.join(said.split())}")
        elif child.tag in (f"{_TEXT}p", f"{_TEXT}h"):
            # A text box's paragraphs (or a note's): lines of their own.
            parts.append(f"\n{_inline(child, depth + 1, styles, notes)}\n")
        else:
            parts.append(_inline(child, depth + 1, styles, notes))
        parts.append(child.tail or "")
    return "".join(parts)


def _cell_text(cell: ElementTree.Element, styles: HiddenStyles | None = None) -> str:
    return " ".join(
        text
        for text in (
            normalize_text(_inline_text(paragraph, styles=styles))
            for paragraph in _visible_paragraphs(cell, styles)
        )
        if text
    )


def _visible_paragraphs(
    element: ElementTree.Element, styles: HiddenStyles | None, depth: int = 0
) -> list[ElementTree.Element]:
    """The paragraphs and headings under ``element``, in order, without those hidden
    themselves, inside a hidden section or in a comment (a table cell's, a slide
    frame's)."""

    found: list[ElementTree.Element] = []
    for child in element:
        if styles is not None and styles.hides_text(child):
            continue
        if child.tag == f"{_OFFICE}annotation":
            continue  # a comment on the cell, not its value
        if child.tag in (f"{_TEXT}p", f"{_TEXT}h"):
            found.append(child)
        elif depth < _MAX_DEPTH:
            found.extend(_visible_paragraphs(child, styles, depth + 1))
    return found


# A table's cells merged down into the rows not read yet, by column: how many rows each
# still covers, and its text.
MergedDown = dict[int, tuple[int, str]]
# Rows and columns a count is followed over (past any spreadsheet's own most).
_MAX_POSITION = 1 << 30
# Merges are tracked in this many columns (a spreadsheet's most), this many at a time:
# each is looked at again on every row it covers.
_MAX_MERGE_COLUMN = 16_384
_MAX_OPEN_MERGES = 1_000


def merges_of(table: ElementTree.Element) -> MergedDown | None:
    """What ``row_cells`` tracks a table's merges in, from its first row on; None (cells
    are read as written) for a table holding another, whose rows are read among its own."""

    nested = any(inner is not table for inner in table.iter(f"{_TABLE}table"))
    return None if nested else {}


def _stored(cell: ElementTree.Element, shown: str) -> str:
    """A number or date as stored, with the sign shown beside it, written as an XLSX's
    is; "" for text."""

    kind = cell.get(f"{_OFFICE}value-type")
    if kind == "date":
        return (cell.get(f"{_OFFICE}date-value") or "").removesuffix("T00:00:00").replace("T", " ")
    if kind not in ("float", "percentage", "currency"):
        return ""
    try:
        value = Decimal(cell.get(f"{_OFFICE}value") or "")
    except InvalidOperation:
        return ""
    if not value.is_finite():
        return ""
    if kind == "percentage":
        return f"{(value * 100).normalize():f}%"
    text = f"{value.normalize():f}"
    if kind == "float":
        return text
    sign = next((char for char in shown if unicodedata.category(char) == "Sc"), "")
    return f"{sign}{text}" if sign else f"{text} {cell.get(f'{_OFFICE}currency') or ''}".strip()


def row_cells(
    row: ElementTree.Element,
    styles: HiddenStyles | None = None,
    above: MergedDown | None = None,
    unseen: Collection[int] = (),
) -> list[str]:
    """A table row's cells in their columns: a run of repeated cells (blank ones
    included, and cells covered by a merge) takes as many columns as it says, up to
    ``_MAX_REPEATED_CELLS``, so a value after a blank run stays under its own header.
    Trailing blank cells are padding, not columns, and are dropped.

    With ``above`` (``merges_of``, passed for every row of the table in turn), a cell
    under one merged down has its text, as in XLSX and DOCX. Only in a row with a value
    of its own to show, outside the ``unseen`` (hidden) columns: a merge adds no rows.
    """

    cells: list[str] = []
    covered: dict[int, str] = {}
    rows = _count(row, f"{_TABLE}number-rows-repeated", _MAX_POSITION)
    position = 0  # the real column: ``cells`` falls behind it after a long run
    for cell in row:
        if cell.tag not in (f"{_TABLE}table-cell", f"{_TABLE}covered-table-cell"):
            continue
        text = _cell_text(cell, styles) if cell.tag == f"{_TABLE}table-cell" else ""
        if text.strip() and tables_wanted() and (stored := _stored(cell, text)):
            text = StoredCell(text, stored)
        repeat = _count(cell, f"{_TABLE}number-columns-repeated", _MAX_POSITION)
        if above and position < _MAX_MERGE_COLUMN:
            span = range(position, position + repeat)
            for column in (
                [at for at in span if at in above]
                if repeat <= len(above)
                else [at for at in above if at in span]
            ):
                left, shown = above.pop(column)
                if cell.tag != f"{_TABLE}covered-table-cell":
                    continue  # the merge ended early: this cell is the row's own
                if column - position < _MAX_REPEATED_CELLS:
                    covered[len(cells) + column - position] = shown
                if left > rows:
                    above[column] = (left - rows, shown)
        if above is not None and text.strip() and len(above) < _MAX_OPEN_MERGES:
            left = _count(cell, f"{_TABLE}number-rows-spanned", _MAX_POSITION) - rows
            if left > 0 and position < _MAX_MERGE_COLUMN:
                above[position] = (left, text)
        cells.extend([text] * min(repeat, _MAX_REPEATED_CELLS))
        position += repeat
    if any(value.strip() for at, value in enumerate(cells) if at not in unseen):
        for at, shown in covered.items():
            cells[at] = shown
    while cells and not cells[-1].strip():
        cells.pop()
    return cells


def merged_across(row: ElementTree.Element) -> list[tuple[int, int]]:
    """The row's cells merged across columns, as (first, one past the last) in the
    positions ``row_cells`` gives them."""

    spans: list[tuple[int, int]] = []
    position = 0
    for cell in row:
        if cell.tag not in (f"{_TABLE}table-cell", f"{_TABLE}covered-table-cell"):
            continue
        width = _count(cell, f"{_TABLE}number-columns-spanned", _MAX_REPEATED_CELLS)
        if width > 1:
            spans.append((position, position + width))
        position += _count(cell, f"{_TABLE}number-columns-repeated", _MAX_REPEATED_CELLS)
    return spans


def _table_text(table: ElementTree.Element, styles: HiddenStyles | None = None) -> str:
    rows: list[list[str]] = []
    spans: list[list[tuple[int, int]]] = []
    above = merges_of(table)
    for row in table.iter(f"{_TABLE}table-row"):
        cells = row_cells(row, styles, above)
        if any(cells):
            rows.append(cells)
            spans.append(merged_across(row))
    if len(rows) < 2:
        return table_text([], (" | ".join(cell for cell in row if cell) for row in rows))
    # Trailing cells are dropped (``row_cells``), so a merge may end past the text.
    titles, header, body = split_merged_header(rows, spans)
    return table_text(titles, (render_row(header, row) for row in body))

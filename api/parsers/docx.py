"""DOCX parsing: headings as sections, tables rendered in place."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from io import BytesIO
from typing import Any

from api.parsers.common import (
    DEFAULT_SECTION,
    MAX_SECTION_CHARS,
    ZIP_MAX_EXPANDED_BYTES,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    as_one_item,
    cap_section,
    check_zip_expanded_size,
    leaves_out_struck,
    normalize_text,
    refuse_zip_xml_dtd,
    render_row,
    split_merged_header,
    table_text,
)
from api.parsers.docx_numbering import paragraph_numbers

logger = logging.getLogger(__name__)

# python-docx inflates the whole zip in memory; see ZIP_MAX_EXPANDED_BYTES.
DOCX_MAX_EXPANDED_BYTES = ZIP_MAX_EXPANDED_BYTES


def _check_docx_expanded_size(filename: str, content: bytes) -> None:
    """Refuse a DOCX whose members would inflate past ``DOCX_MAX_EXPANDED_BYTES``."""

    check_zip_expanded_size(filename, content, "DOCX", DOCX_MAX_EXPANDED_BYTES)
    # python-docx's parser resolves no entities today; refusing a DTD keeps that true
    # whatever the library does later, as for every other Office and ODF format.
    refuse_zip_xml_dtd(filename, content, "DOCX")


# A macro-enabled document (.docm) is a DOCX whose main part says so; its macros live in
# a part of their own, never read here. python-docx's Document() refuses that type.
_WORD_MAIN_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "application/vnd.ms-word.document.macroEnabled.main+xml",
    }
)


def _open_document(content: bytes) -> Any:
    """The python-docx document of a .docx or .docm (what ``docx.Document`` does, with
    the macro-enabled main part allowed too)."""

    from docx.opc.part import PartFactory
    from docx.package import Package
    from docx.parts.document import DocumentPart

    # python-docx builds its document part by content type, and knows only the plain
    # one: the macro-enabled main part is read by the same class (idempotent).
    for content_type in _WORD_MAIN_TYPES:
        PartFactory.part_type_for.setdefault(content_type, DocumentPart)
    part = Package.open(BytesIO(content)).main_document_part
    if part.content_type not in _WORD_MAIN_TYPES:
        raise ValueError(f"not a Word document (content type {part.content_type})")
    return part.document


def parse_docx_document(
    filename: str, content: bytes, *, hidden: bool = False
) -> list[DocumentSection]:
    """Extract DOCX text, using heading styles as semantic section boundaries.

    DOCX has no fixed pagination, so ``page`` is always 1 and the section label
    carries the location meaning. Word's automatic numbers ("4.2" before a clause) are
    written out (``docx_numbering``), and struck-out text is left out. Tables are rendered
    in place, a row per line (see ``_table_lines``). Text formatted hidden (``w:vanish``)
    is left out unless ``hidden`` (INDEX_HIDDEN_CONTENT). Footnotes and endnotes follow
    the paragraph that refers to them, and the headers' and footers' text is a last
    section of its own.
    """

    from docx.text.paragraph import Paragraph

    _check_docx_expanded_size(filename, content)
    try:
        document = _open_document(content)
    except Exception as exc:
        raise DocumentParseError(f"Could not parse DOCX '{filename}'.") from exc

    try:
        notes = _notes(document, hidden)
    except Exception:  # noqa: BLE001 - enrichment, never a parse gate
        logger.info("DOCX %s: footnotes skipped.", filename, exc_info=True)
        notes = {}
    blocks = list(_iter_blocks(document.element.body))
    try:
        numbers = paragraph_numbers(document, _body_paragraphs(blocks))
    except Exception:  # noqa: BLE001 - enrichment, never a parse gate
        logger.info("DOCX %s: automatic numbers skipped.", filename, exc_info=True)
        numbers = {}
    sections: list[DocumentSection] = []
    current_section = DEFAULT_SECTION
    buffer: list[str] = []

    def flush() -> None:
        # A blank line between blocks: the chunker breaks there, not inside an item.
        text = normalize_text("\n\n".join(buffer))
        if text:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=current_section,
                    text=text,
                    boundary="semantic",
                    whole_rows=True,
                )
            )

    for block in blocks:
        if block.tag == _W_P:
            referenced: list[str] = []
            label = _paragraph_text(block, hidden, referenced).strip()
            if label and block in numbers:
                label = f"{numbers[block]} {label}"
            text = "\n".join([label, *_note_lines(referenced, notes)]).strip()
            if not text:
                continue
            if _is_list_item(block, numbers):
                text = as_one_item(text)
            if _is_heading(block, Paragraph(block, document).style, label or text):
                flush()
                current_section = cap_section(label or text)  # without its footnotes
                buffer = [text]
            else:
                buffer.append(text)
        else:
            table = table_text(*_table_lines(block, hidden, numbers))
            if table:
                buffer.append(table)

    flush()
    try:
        margins = _header_footer_text(document, hidden)
    except Exception:  # noqa: BLE001 - enrichment, never a parse gate
        logger.info("DOCX %s: headers and footers skipped.", filename, exc_info=True)
        margins = ""
    if margins:
        sections.append(
            DocumentSection(
                filename=filename,
                page=1,
                section=HEADER_FOOTER_SECTION,
                text=margins,
                boundary="semantic",
            )
        )
    if not sections:
        raise EmptyDocumentError(f"DOCX '{filename}' has no extractable text.")
    return sections


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_W_P, _W_TBL, _W_TR, _W_TC = f"{_W}p", f"{_W}tbl", f"{_W}tr", f"{_W}tc"
# Wrappers whose content is document content: a content control (a form field, a
# template's placeholder block), custom XML markup. python-docx's block and paragraph
# readers skip them, and the text inside was never indexed.
_W_CONTAINERS = frozenset({f"{_W}sdt", f"{_W}sdtContent", f"{_W}customXml", f"{_W}smartTag"})
# Text that is not in the document as it reads: tracked deletions, moved-away text.
_W_REMOVED = frozenset({f"{_W}del", f"{_W}moveFrom"})
# Word writes a text box (and other shapes) twice: the modern drawing in
# ``mc:Choice`` and a VML copy in ``mc:Fallback`` for older readers. Reading both
# indexed the box's text twice; the fallback is skipped.
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_W_TEXT_BOX = f"{_W}txbxContent"
_W_NOTE_REFS = {f"{_W}footnoteReference": "footnote", f"{_W}endnoteReference": "endnote"}
_NOTES_RELTYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
# The last section of a document with a header or footer: their text, each distinct
# line once (Word repeats them on every page, and a DOCX has no pages to cite).
HEADER_FOOTER_SECTION = "Header and footer"


def _iter_blocks(element: Any) -> Iterator[Any]:
    """Paragraphs and tables in document order, including those inside containers."""

    for child in element.iterchildren():
        if child.tag in (_W_P, _W_TBL):
            yield child
        elif child.tag in _W_CONTAINERS:
            yield from _iter_blocks(child)


def _body_paragraphs(blocks: Iterable[Any]) -> Iterator[Any]:
    """Every paragraph of ``blocks`` in order, those in table cells included."""

    for block in blocks:
        if block.tag == _W_P:
            yield block
        else:
            yield from _paragraphs(block)


def _paragraphs(element: Any) -> Iterator[Any]:
    """Every paragraph under ``element`` (nested tables' too), but none inside another
    paragraph: ``_paragraph_text`` reads a text box with the paragraph that holds it,
    and ``iter`` read it a second time, and its ``mc:Fallback`` copy a third."""

    for child in element.iterchildren():
        if child.tag == _W_P:
            yield child
        elif child.tag != _MC_FALLBACK:
            yield from _paragraphs(child)


def _vanished(run: Any) -> bool:
    """A run formatted hidden: ``<w:rPr><w:vanish/>`` (not ``w:val="0"``/``false``)."""

    return _formatted(run, "vanish")


def _formatted(run: Any, *names: str) -> bool:
    """Whether the run's own properties turn on one of ``names`` (a toggle: "0" is off)."""

    properties = run.find(f"{_W}rPr")
    if properties is None:
        return False
    marks = (properties.find(f"{_W}{name}") for name in names)
    return any(
        mark is not None and mark.get(f"{_W}val") not in ("0", "false", "off") for mark in marks
    )


def _paragraph_text(paragraph: Any, hidden: bool = False, notes: list[str] | None = None) -> str:
    """A paragraph's text as it reads: runs inside tracked insertions, hyperlinks,
    simple fields and content controls included, tracked deletions left out (python-
    docx's ``Paragraph.text`` reads only direct runs and hyperlinks). A text box's
    paragraphs are read on lines of their own, once. ``notes`` collects the
    ``("footnote"|"endnote") + id`` of each note the paragraph refers to."""

    parts: list[str] = []

    def walk(element: Any) -> None:
        for child in element.iterchildren():
            tag = child.tag
            if tag in _W_REMOVED or tag == _MC_FALLBACK:
                continue
            if tag == f"{_W}r" and not hidden and _vanished(child):
                continue
            if tag == f"{_W}r" and _formatted(child, "strike", "dstrike"):
                said = "".join(text.text or "" for text in child.iter(f"{_W}t"))
                if leaves_out_struck(said):
                    continue
            if tag == _W_TEXT_BOX:
                for inner in _paragraphs(child):
                    text = _paragraph_text(inner, hidden, notes).strip()
                    if text:
                        parts.append(f"\n{text}\n")
            elif tag in _W_NOTE_REFS:
                if notes is not None:
                    notes.append(_W_NOTE_REFS[tag] + (child.get(f"{_W}id") or ""))
            elif tag == f"{_W}t":
                parts.append(child.text or "")
            elif tag == f"{_W}tab":
                parts.append("\t")
            elif tag == f"{_W}noBreakHyphen":
                parts.append("-")
            elif tag in (f"{_W}br", f"{_W}cr"):
                parts.append("\n")
            elif tag != f"{_W}instrText":
                walk(child)

    walk(paragraph)
    return "".join(parts)


def _notes(document: Any, hidden: bool) -> dict[str, str]:
    """Footnote and endnote text by ``kind + id`` (python-docx doesn't read them)."""

    from docx.oxml import parse_xml

    found: dict[str, str] = {}
    for rel in document.part.rels.values():
        for kind in ("footnote", "endnote"):
            if rel.reltype != f"{_NOTES_RELTYPE}{kind}s" or rel.is_external:
                continue
            try:
                root = parse_xml(rel.target_part.blob)
            except Exception:  # noqa: S112, BLE001 - lxml's syntax errors; a broken notes part is skipped
                continue
            for note in root.iterchildren(f"{_W}{kind}"):
                if note.get(f"{_W}type") not in (None, "normal"):
                    continue  # the separator lines, not notes
                text = " ".join(
                    t for t in (_paragraph_text(p, hidden).strip() for p in _paragraphs(note)) if t
                )
                if text:
                    found[kind + (note.get(f"{_W}id") or "")] = text
    return found


def _note_lines(referenced: list[str], notes: dict[str, str]) -> list[str]:
    """A line per note a paragraph refers to, under it ("Footnote: …"), so the note
    is indexed with the text it explains."""

    lines = []
    for key in referenced:
        text = notes.get(key)
        if text is not None:
            kind = "Footnote" if key.startswith("footnote") else "Endnote"
            lines.append(f"{kind}: {text}")
    return lines


def _header_footer_text(document: Any, hidden: bool) -> str:
    """Every distinct line of the document's headers and footers, in order. A page
    number field's result is left out with the field (``instrText`` isn't read; a
    page number alone is skipped)."""

    seen: dict[str, None] = {}
    for section in document.sections:
        for part in (
            section.header,
            section.first_page_header,
            section.even_page_header,
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            if part.is_linked_to_previous:
                continue
            for block in _iter_blocks(part._element):
                if block.tag == _W_P:
                    lines = _paragraph_text(block, hidden).splitlines()
                else:
                    titles, rows = _table_lines(block, hidden)
                    lines = [*titles, *rows]
                for raw in lines:
                    line = " ".join(raw.split())
                    if line and not line.isdigit():
                        seen.setdefault(line, None)
    return normalize_text("\n".join(seen))


def _cell_text(cell: Any, hidden: bool = False, numbers: Mapping[Any, str] | None = None) -> str:
    """A cell's paragraphs on one line, each after its automatic number (a numbered
    column's cell is often nothing else)."""

    texts = (
        " ".join(f"{(numbers or {}).get(p, '')} {_paragraph_text(p, hidden)}".split())
        for p in _paragraphs(cell)
    )
    return " ".join(text for text in texts if text)


# Styles based on styles based on ...: a real chain is a few long.
_MAX_STYLE_CHAIN = 32


def _is_heading(paragraph: Any, style: Any, text: str) -> bool:
    """Whether a paragraph is a heading: its style's name says so, or the outline level it
    or its style has (Word's "Level 1" to "Level 9"), directly or from the style that one is
    based on; the nearest says which. A whole paragraph in an outline style is a contract's
    clause, not a title."""

    level = _outline_level(paragraph)
    if level is None and style is not None and (style.name or "").startswith("Heading"):
        return True
    for _ in range(_MAX_STYLE_CHAIN):
        if level is not None or style is None:
            break
        name = style.name or ""
        level = _outline_level(style.element)
        if level is None and (name.startswith("Heading") or name == "Title"):
            level = 0
        style = style.base_style
    return level is not None and level < _BODY_TEXT_LEVEL and len(text) <= MAX_SECTION_CHARS


_BODY_TEXT_LEVEL = 9


def _outline_level(element: Any) -> int | None:
    """The outline level set on a paragraph or a style itself (0 is "Level 1")."""

    properties = element.find(f"{_W}pPr")
    found = None if properties is None else properties.find(f"{_W}outlineLvl")
    try:
        return None if found is None else int(found.get(f"{_W}val") or "")
    except ValueError:
        return None


def _is_list_item(paragraph: Any, numbers: Mapping[Any, str]) -> bool:
    """A numbered paragraph, or a bulleted one (its list named by itself or its style)."""

    properties = paragraph.find(f"{_W}pPr")
    if properties is None or paragraph in numbers:
        return paragraph in numbers
    style = properties.find(f"{_W}pStyle")
    named = "" if style is None else style.get(f"{_W}val") or ""
    return properties.find(f"{_W}numPr") is not None or named.startswith("List")


def _table_lines(
    table: Any, hidden: bool = False, numbers: Mapping[Any, str] | None = None
) -> tuple[list[str], list[str]]:
    """A table's titles, and its rows as text, a line each. Each cell is read once:
    python-docx repeats a merged cell in every column it spans ("Merged | Merged"). A
    table with a header row and at least two rows under it reads like a spreadsheet's
    ("Days: 20; Grade: B"), so a chunk holding part of it still says what each value is."""

    rows = _grid_rows(table, hidden, numbers)
    rows = [row for row in rows if any(row)]
    # None: a column the cell before it is merged across.
    spans = [_merged_across(row) for row in rows]
    titles, header, body = split_merged_header(
        [[cell or "" for cell in row] for row in rows], spans
    )
    at = len(titles)
    named = [cell for cell in rows[at] if cell is not None] if at < len(rows) else []
    if len(rows) - at >= 3 and len(named) >= 2 and all(named):
        joined = len(body) < len(rows) - at - 1  # a header of two rows
        return titles, [
            " | ".join(dict.fromkeys(header) if joined else named),
            *(render_row(header, row) for row in body),
        ]
    return [], [" | ".join(cell for cell in row if cell is not None) for row in rows]


def _merged_across(row: Sequence[str | None]) -> list[tuple[int, int]]:
    """The cells followed by Nones (``_grid_rows``), as (first, one past the last)."""

    spans: list[tuple[int, int]] = []
    for column, cell in enumerate(row):
        if cell is not None or column == 0:
            continue
        if spans and spans[-1][1] == column:
            spans[-1] = (spans[-1][0], column + 1)
        else:
            spans.append((column - 1, column + 1))
    return spans


# A row's widest merge read as columns (a real table has far fewer).
_MAX_SPAN = 64


def _grid_rows(
    table: Any, hidden: bool, numbers: Mapping[Any, str] | None = None
) -> list[list[str | None]]:
    """Each row's cells' text, a cell under a vertical merge (``w:vMerge`` with no
    ``restart``) given the text of the cell it continues — so "Berlin" keeps the
    "Europe" of the merged Region cell above it. Grid columns are counted with
    ``w:gridSpan`` so a merge is matched to the right column, and the columns a cell is
    merged across are None, so the values after it keep theirs."""

    rows: list[list[str | None]] = []
    above: dict[int, str] = {}
    for row in table.iterchildren(_W_TR):
        texts: list[str | None] = []
        column = 0
        for cell in _row_cells(row):
            properties = cell.find(f"{_W}tcPr")
            span, merge = 1, None
            if properties is not None:
                grid_span = properties.find(f"{_W}gridSpan")
                if grid_span is not None:
                    try:
                        span = max(1, int(grid_span.get(f"{_W}val") or 1))
                    except ValueError:
                        span = 1
                v_merge = properties.find(f"{_W}vMerge")
                if v_merge is not None:
                    merge = v_merge.get(f"{_W}val") or "continue"
            text = _cell_text(cell, hidden, numbers)
            if merge == "continue" and not text:
                text = above.get(column, "")
            above[column] = text
            texts.append(text)
            texts.extend([None] * (min(span, _MAX_SPAN) - 1))
            column += span
        rows.append(texts)
    return rows


def _row_cells(row: Any) -> Iterator[Any]:
    for child in row.iterchildren():
        if child.tag == _W_TC:
            yield child
        elif child.tag in _W_CONTAINERS:
            yield from _row_cells(child)

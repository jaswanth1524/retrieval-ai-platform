"""PPTX parsing: each slide a page, its title the section, speaker notes included."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from io import BytesIO
from typing import Any

from api.parsers.common import (
    ZIP_MAX_EXPANDED_BYTES,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    as_paragraphs,
    cap_section,
    check_zip_expanded_size,
    leaves_out_struck,
    normalize_text,
    refuse_zip_xml_dtd,
    render_row,
    split_merged_header,
    table_text,
)

# python-pptx parses each slide's XML in memory; see ZIP_MAX_EXPANDED_BYTES.
PPTX_MAX_EXPANDED_BYTES = ZIP_MAX_EXPANDED_BYTES

# Group shapes nest; real decks go a few levels deep at most.
_MAX_GROUP_DEPTH = 16


logger = logging.getLogger(__name__)

# The main part of a .pptx, a .pptm and a .ppsx.
_DECK_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
        "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml",
    }
)


def parse_pptx_document(
    filename: str, content: bytes, *, hidden: bool = False
) -> list[DocumentSection]:
    """Extract each slide's text: text boxes and placeholders in shape order, tables as
    "header: value; ..." rows, then the speaker notes.

    A slide is a page (its number in the deck) and its title is the section label
    ("Slide n" without one), so a citation reads as the slide a presenter would show.
    A chart is read as its title and a line per category with each series' value, a
    SmartArt diagram as a line per box.
    Pictures and media are skipped, and so are hidden slides unless ``hidden``
    (INDEX_HIDDEN_CONTENT).
    """

    check_zip_expanded_size(filename, content, "PPTX", PPTX_MAX_EXPANDED_BYTES)
    refuse_zip_xml_dtd(filename, content, "PPTX")

    from pptx.package import Package

    try:
        # Not ``pptx.Presentation``: it refuses a deck saved as a slideshow (.ppsx).
        main = Package.open(BytesIO(content)).main_document_part
        if main.content_type not in _DECK_TYPES:
            raise ValueError(f"not a PowerPoint file (content type {main.content_type})")
        presentation = main.presentation
        sections: list[DocumentSection] = []
        for number, slide in enumerate(presentation.slides, start=1):
            # A hidden slide (show="0") isn't presented; numbers stay deck positions.
            if not hidden and slide._element.get("show") in ("0", "false"):  # noqa: SLF001
                continue
            _unwrap_alternates(slide.shapes._spTree)  # noqa: SLF001
            _drop_struck_out(slide.shapes._spTree)  # noqa: SLF001
            title_shape = slide.shapes.title
            title = normalize_text(title_shape.text_frame.text) if title_shape is not None else ""
            # By its element: python-pptx hands out a new proxy object per lookup, and a
            # script that copies shapes leaves two with one id. The title is the section
            # label (and in every chunk's embedded prefix), not body text.
            title_element = title_shape._element if title_shape is not None else None  # noqa: SLF001
            parts = [
                text
                for shape in _shapes(slide.shapes, 0)
                if shape._element is not title_element and (text := _shape_text(shape))  # noqa: SLF001
            ]
            # None when the notes page has no text placeholder.
            frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
            if frame is not None:
                _drop_struck_out(frame._txBody)  # noqa: SLF001
                notes = as_paragraphs(normalize_text(frame.text or ""))
                if notes:
                    parts.append(f"Notes: {notes}")
            text = normalize_text("\n\n".join(parts))
            if not text and not title:
                continue
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=number,
                    section=cap_section(title or f"Slide {number}"),
                    # A title-only slide (a section divider) still says something.
                    text=text or title,
                    # Never merged into the next slide: short slides are the norm.
                    boundary="isolated",
                    whole_rows=True,
                )
            )
    except DocumentParseError:
        raise
    except Exception as exc:  # python-pptx and its XML layer raise many types.
        raise DocumentParseError(f"Could not parse PPTX '{filename}'.") from exc
    if not sections:
        raise EmptyDocumentError(f"PPTX '{filename}' has no slide text.")
    return sections


def _shapes(shapes: Iterable[Any], depth: int) -> Iterator[Any]:
    """Every shape, group members included, in the order they are drawn."""

    for shape in shapes:
        # By its element: ``shape_type`` raises on a shape with no geometry, and one such
        # shape refused the whole deck.
        if shape._element.tag.endswith("}grpSp"):  # noqa: SLF001
            if depth < _MAX_GROUP_DEPTH:
                yield from _shapes(shape.shapes, depth + 1)
            continue
        yield shape


# Categories a chart is read for: a chart of every day of a year says what it
# shows without 365 lines.
_MAX_CHART_POINTS = 200


def _chart_text(chart: Any) -> str:
    """ "Chart: Meal allowance by city" then "Paris: 2025 60; 2026 65" per category."""

    lines: list[str] = []
    if chart.has_title and chart.chart_title.has_text_frame:
        title = normalize_text(chart.chart_title.text_frame.text)
        if title:
            lines.append(f"Chart: {title}")
    for plot in chart.plots:
        categories = [str(c) for c in plot.categories][:_MAX_CHART_POINTS]
        series = [(normalize_text(item.name or ""), list(item.values)) for item in plot.series]
        if not categories:
            for name, _ in series:
                if name:
                    lines.append(name)
            continue
        for index, category in enumerate(categories):
            values = []
            for name, points in series:
                if index < len(points) and points[index] is not None:
                    value = points[index]
                    shown = int(value) if isinstance(value, float) and value.is_integer() else value
                    values.append(f"{name} {shown}".strip())
            if values:
                lines.append(f"{category}: " + "; ".join(values))
    if not lines:
        return ""
    if not lines[0].startswith("Chart:"):
        lines.insert(0, "Chart:")
    return "\n\n".join(lines)


def _table_rows(table: Any) -> list[list[str]]:
    """Each row's cells' text, a cell under a vertical merge given the text of the
    merged cell above (python-pptx reads it as empty), so each row says its region."""

    rows: list[list[str]] = []
    for row in table.rows:
        texts = []
        for column, cell in enumerate(row.cells):
            text = cell.text
            if not text.strip() and cell.is_spanned and rows:
                above = rows[-1][column] if column < len(rows[-1]) else ""
                # Only a merge down: a merge across already has its text once.
                if above and cell._tc.get("vMerge") in ("1", "true"):  # noqa: SLF001
                    text = above
            texts.append(text)
        rows.append(texts)
    return rows


def _shape_text(shape: Any) -> str:
    if getattr(shape, "has_chart", False) and shape.has_chart:
        try:
            return _chart_text(shape.chart)
        except Exception:  # noqa: BLE001 - enrichment, never a parse gate
            # A chart it can't read is skipped, as every chart used to be; the deck's
            # text still indexes.
            logger.info("PPTX chart skipped: it could not be read.", exc_info=True)
            return ""
    if getattr(shape, "has_table", False) and shape.has_table:
        rows = _table_rows(shape.table)
        if not rows:
            return ""
        spans = [
            [
                (column, column + cell.span_width)
                for column, cell in enumerate(row.cells)
                if cell.is_merge_origin and cell.span_width > 1
            ]
            for row in shape.table.rows
        ]
        titles, header, body = split_merged_header(rows, spans)
        rendered = [render_row(header, row) for row in body]
        named = dict.fromkeys(cell for cell in header if cell)
        return table_text(titles, [line for line in rendered if line] or ["; ".join(named)])
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        return as_paragraphs(normalize_text(shape.text_frame.text))
    try:
        return _diagram_text(shape)
    except Exception:  # noqa: BLE001 - enrichment, never a parse gate
        logger.info("PPTX diagram skipped: it could not be read.", exc_info=True)
        return ""


_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_DIAGRAM_IDS = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds"
_DIAGRAM_DATA = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}dm"


def _unwrap_alternates(tree: Any) -> None:
    """Shapes PowerPoint wraps in ``mc:AlternateContent`` (a text box holding an
    equation, a newer chart), put where python-pptx looks for shapes: the version for
    current readers (``mc:Choice``), not the fallback copy as well."""

    for wrapper in list(tree.iter(f"{_MC}AlternateContent")):
        parent = wrapper.getparent()
        if parent is None:
            continue
        choice = wrapper.find(f"{_MC}Choice")
        for child in list(choice) if choice is not None else []:
            wrapper.addprevious(child)
        parent.remove(wrapper)


def _drop_struck_out(tree: Any) -> None:
    """Take struck-out text out of a slide's XML (as read, not the file)."""

    for run in list(tree.iter(f"{_A}r", f"{_A}fld")):
        properties = run.find(f"{_A}rPr")
        if properties is None or properties.get("strike") in (None, "noStrike"):
            continue
        if leaves_out_struck("".join(text.text or "" for text in run.iter(f"{_A}t"))):
            run.getparent().remove(run)


def _diagram_text(shape: Any) -> str:
    """A SmartArt diagram's text, a line per box, from its data part."""

    from pptx.oxml import parse_xml

    ids = next(shape._element.iter(_DIAGRAM_IDS), None)  # noqa: SLF001
    if ids is None:
        return ""
    root = parse_xml(shape.part.related_part(ids.get(_DIAGRAM_DATA)).blob)
    _drop_struck_out(root)
    lines = (
        "".join(run.text or "" for run in paragraph.iter(f"{_A}t")).strip()
        for paragraph in root.iter(f"{_A}p")
    )
    return normalize_text("\n\n".join(line for line in lines if line))

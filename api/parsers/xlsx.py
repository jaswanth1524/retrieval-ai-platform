"""XLSX parsing: each sheet a page, its rows rendered like a CSV's."""

from __future__ import annotations

import datetime
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from io import BytesIO
from typing import Any
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from api.parsers.common import (
    MAX_TITLE_ROWS,
    ZIP_MAX_EXPANDED_BYTES,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    Table,
    cap_section,
    check_zip_expanded_size,
    data_under_merges,
    names_no_column,
    note_parse_warning,
    note_table,
    refuse_zip_xml_dtd,
    row_groups,
    split_title_rows,
    title_label,
    title_text,
)
from api.parsers.odt import warn_hidden
from api.parsers.sheet_tables import Block, list_ranges, split_tables
from api.settings import AppSettings

# openpyxl reads sheet XML as it goes, but shared strings are held in memory; see
# ZIP_MAX_EXPANDED_BYTES.
XLSX_MAX_EXPANDED_BYTES = ZIP_MAX_EXPANDED_BYTES


def parse_xlsx_document(
    filename: str, content: bytes, settings: AppSettings | None = None
) -> list[DocumentSection]:
    """Render each sheet's rows as "header: value; ..." text, in row-range sections.

    A sheet is a page (its position in the workbook), so a citation names the sheet by
    page number and by its section label, ``"<sheet> · Rows 4-53"`` — spreadsheet row
    numbers, blank rows included, as with CSV. The first non-blank row of a sheet is its
    header, below any title rows (``split_title_rows``); a second table on a sheet has its
    own (``sheet_tables``). Cells hold their last computed
    values (``data_only``), with the percent or currency sign their format shows; formulas
    are not evaluated, and one saved without a value is warned about. Charts and images
    are skipped, and so are hidden sheets unless INDEX_HIDDEN_CONTENT is on.
    """

    limits = settings if settings is not None else AppSettings.model_construct()
    rows_per_section = int(limits.csv_rows_per_section)
    max_cells = int(limits.max_spreadsheet_cells)
    hidden = bool(settings is not None and settings.index_hidden_content)
    check_zip_expanded_size(filename, content, "XLSX", XLSX_MAX_EXPANDED_BYTES)
    refuse_zip_xml_dtd(filename, content, "XLSX")

    from openpyxl import load_workbook

    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several reader-specific exceptions.
        raise DocumentParseError(f"Could not parse XLSX '{filename}'.") from exc

    sections: list[DocumentSection] = []
    cells = 0
    skipped_sheets = skipped_rows = unsaved = 0
    # One archive for every sheet's layout: it used to be reopened (its whole directory
    # read again) per sheet.
    try:
        layouts: ZipFile | None = ZipFile(BytesIO(content))
    except (BadZipFile, OSError):
        layouts = None
    try:
        for page, sheet in enumerate(workbook.worksheets, start=1):
            # Hidden and very hidden sheets (INDEX_HIDDEN_CONTENT): what the workbook
            # keeps from its reader. Pages stay the sheets' positions in the workbook.
            if not hidden and getattr(sheet, "sheet_state", "visible") != "visible":
                skipped_sheets += 1
                continue
            # The declared dimension is only a hint; trusting it padded every row to
            # its width (a sheet claiming A1:XFD1048576 is 17 billion cells).
            sheet.reset_dimensions()
            # Hidden rows and columns (INDEX_HIDDEN_CONTENT) and merged cells, read
            # from the sheet's XML: the read-only reader reports neither. Row numbers
            # stay the sheet's.
            path = getattr(sheet, "_worksheet_path", "")
            layout = _sheet_layout(layouts, path)
            unsaved += layout.unsaved_formulas
            hidden_rows, hidden_columns = (
                (frozenset(), frozenset()) if hidden else (layout.rows, layout.columns)
            )
            anchors: dict[tuple[int, int], str] = {}
            records: list[tuple[int, list[str]]] = []
            # The first rows again, their merges across columns filled in: which of them
            # is the header is known only once any title rows above it are.
            heads: list[tuple[int, list[str]]] = []
            # The rows under a blank one, and how the few from there on look (and the first).
            after_blank: set[int] = set()
            looks: list[tuple[int, bool]] = []
            blank, looked_at = False, MAX_TITLE_ROWS + 2

            def shown_values(texts: list[str], hide: frozenset[int] = hidden_columns) -> list[str]:
                return [text for column, text in enumerate(texts, start=1) if column not in hide]

            for number, row in enumerate(sheet.iter_rows(), start=1):
                cells += len(row) + 1
                if cells > max_cells:
                    raise DocumentParseError(
                        f"XLSX '{filename}' has more than {max_cells} cells "
                        "(MAX_SPREADSHEET_CELLS). Split it into smaller files."
                    )
                texts = [_shown(cell) for cell in row]
                _fill_merged(texts, number, layout, anchors, header=not records)
                values = shown_values(texts)
                if not any(value.strip() for value in values):
                    blank = blank or number not in hidden_rows
                    continue
                if number in hidden_rows:
                    skipped_rows += 1
                    continue
                if blank and records:
                    after_blank.add(number)
                    looked_at = MAX_TITLE_ROWS + 2
                blank = False
                if looked_at:
                    looked_at -= 1
                    looks.append((number, _stands_out(row)))
                records.append((number, values))
                if len(records) <= MAX_TITLE_ROWS + 1:
                    _fill_merged(texts, number, layout, anchors, header=True)
                    heads.append((number, shown_values(texts)))
            records = headed(records, heads, layout.merges, hidden_columns)
            # As positions among the columns kept (hidden ones are gone from the rows).
            without_value = frozenset(
                column - 1 - sum(1 for each in hidden_columns if each < column)
                for column in layout.unsaved_columns - hidden_columns
            )
            stand_out = {
                number
                for at, (number, marked) in enumerate(looks)
                if marked and not (at + 1 < len(looks) and looks[at + 1][1])
            }
            ranges = list_ranges(layouts, path, _range_bounds)
            blocks = split_tables(records, ranges, hidden_columns, after_blank, stand_out)
            for block in blocks:
                sections.extend(
                    _sheet_sections(
                        filename,
                        page,
                        sheet.title,
                        block.records,
                        rows_per_section,
                        frozenset(at - block.left for at in without_value if at >= block.left),
                        block if len(blocks) > 1 or block.is_list else None,
                        alone=len(blocks) == 1,
                        after_blank=frozenset(after_blank),
                    )
                )
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Could not parse XLSX '{filename}'.") from exc
    finally:
        workbook.close()
        if layouts is not None:
            layouts.close()
    warn_hidden(filename, skipped_sheets, "sheet(s)")
    warn_hidden(filename, skipped_rows, "row(s)")
    if unsaved:
        # Written by a script: only a spreadsheet program works the values out.
        note_parse_warning(
            f"{unsaved} formula(s) in '{filename}' have no saved value and were left out: "
            "open the file in a spreadsheet program and save it, then upload it again."
        )
    if not sections:
        why = " (its formulas have no saved values)" if unsaved else ""
        raise EmptyDocumentError(f"XLSX '{filename}' has no cell values{why}.")
    return sections


# Columns a hidden <col> range may name (XFD, the last column Excel has).
_MAX_COLUMN = 16384


# Cells a sheet's merges may cover before the rest are left as they are (a merge of a
# whole column is a million cells, and each would be looked up row by row).
_MAX_MERGED_CELLS = 200_000


# Each merged cell but the top-left one, by row: (its column, the top-left's
# (row, column)).
Merges = dict[int, list[tuple[int, tuple[int, int]]]]


@dataclass(frozen=True)
class _SheetLayout:
    rows: frozenset[int] = frozenset()
    columns: frozenset[int] = frozenset()
    merges: Merges = field(default_factory=dict)
    # The top-left cells of those merges.
    anchors: frozenset[tuple[int, int]] = frozenset()
    # Formulas in shown rows with no saved value: their cells read as empty.
    unsaved_formulas: int = 0
    # The columns (1-based) they are in.
    unsaved_columns: frozenset[int] = frozenset()


def _sheet_layout(archive: ZipFile | None, sheet_path: str) -> _SheetLayout:
    """The row numbers and column numbers (1-based) a sheet hides and its merged
    ranges, streamed from its XML; none when it can't be read (the sheet is then read
    whole and unmerged, as before)."""

    if not sheet_path or archive is None:
        return _SheetLayout()
    rows: set[int] = set()
    columns: set[int] = set()
    merges: dict[int, list[tuple[int, tuple[int, int]]]] = {}
    merged = unsaved = 0
    unsaved_columns: set[int] = set()
    try:
        with archive.open(sheet_path.lstrip("/")) as xml:
            # A row may leave out its number ("r"): it is then the one after the last.
            # Such rows, and one unreadable attribute, used to make the whole sheet
            # read as hiding nothing.
            last_row = 0
            for _, element in ElementTree.iterparse(xml):  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
                tag = element.tag.rsplit("}", 1)[-1]
                if tag == "row":
                    number = _int_attribute(element, "r") or last_row + 1
                    last_row = number
                    if element.get("hidden") in ("1", "true"):
                        rows.add(number)
                    else:
                        without_value = _unsaved_formulas(element)
                        unsaved += len(without_value)
                        unsaved_columns.update(without_value)
                    element.clear()
                elif tag == "col" and element.get("hidden") in ("1", "true"):
                    low = _int_attribute(element, "min") or 0
                    high = min(_int_attribute(element, "max") or low, _MAX_COLUMN)
                    columns.update(range(max(low, 1), high + 1))
                elif tag == "mergeCell":
                    bounds = _range_bounds(element.get("ref") or "")
                    if bounds is None:
                        continue
                    top, left, bottom, right = bounds
                    size = (bottom - top + 1) * (right - left + 1)
                    if merged + size > _MAX_MERGED_CELLS:
                        continue
                    merged += size
                    for r in range(top, bottom + 1):
                        for c in range(left, right + 1):
                            if (r, c) != (top, left):
                                merges.setdefault(r, []).append((c, (top, left)))
    except (KeyError, OSError, ElementTree.ParseError, BadZipFile):
        return _SheetLayout()
    anchors = frozenset(anchor for row in merges.values() for _, anchor in row)
    return _SheetLayout(
        frozenset(rows), frozenset(columns), merges, anchors, unsaved, frozenset(unsaved_columns)
    )


def _unsaved_formulas(row: ElementTree.Element) -> list[int]:
    """The columns of the row's formula cells with no value beside the formula. One that
    works out to an empty text says so (``t="str"``)."""

    columns: list[int] = []
    column = 0
    for cell in row:
        # A cell may leave out its position: it is then the one after the last.
        at = _cell_position(cell.get("r") or "")
        column = at[1] if at is not None else column + 1
        if cell.get("t") == "str":
            continue
        parts = {part.tag.rsplit("}", 1)[-1]: part for part in cell}
        value = parts.get("v")
        if "f" in parts and (value is None or not value.text):
            columns.append(column)
    return columns


_CELL_REF_RE = re.compile(r"^\$?([A-Z]{1,3})\$?(\d{1,7})$")


def _cell_position(ref: str) -> tuple[int, int] | None:
    match = _CELL_REF_RE.match(ref.strip().upper())
    if match is None:
        return None
    column = 0
    for letter in match.group(1):
        column = column * 26 + ord(letter) - 64
    row = int(match.group(2))
    if not 1 <= column <= _MAX_COLUMN or row < 1:
        return None
    return row, column


def _range_bounds(ref: str) -> tuple[int, int, int, int] | None:
    """``"A2:B5"`` as (top, left, bottom, right), 1-based; None when unreadable."""

    first, _, last = ref.partition(":")
    start = _cell_position(first)
    end = _cell_position(last or first)
    if start is None or end is None:
        return None
    return (
        min(start[0], end[0]),
        min(start[1], end[1]),
        max(start[0], end[0]),
        max(start[1], end[1]),
    )


def _fill_merged(
    texts: list[str],
    number: int,
    layout: _SheetLayout,
    anchors: dict[tuple[int, int], str],
    *,
    header: bool,
) -> None:
    """Give a merged cell the value of its range's top-left cell, as the sheet shows
    it: a Region merged down three rows is the region of each of them. Across columns
    only in the header row ("Q1" over two columns heads both); a data row's wide
    merge ("Total" over A:C) keeps its value once. ``anchors`` keeps the top-left
    cells' values seen so far (they always come first)."""

    if not layout.merges:
        return
    for column, text in enumerate(texts, start=1):
        if text and (number, column) in layout.anchors:
            anchors[(number, column)] = text
    for column, anchor in layout.merges.get(number, ()):
        if anchor[0] == number and not header:
            continue
        value = anchors.get(anchor, "")
        if not value:
            continue
        while len(texts) < column:
            texts.append("")
        if not texts[column - 1]:
            texts[column - 1] = value


def headed(
    records: list[tuple[int, list[str]]],
    heads: list[tuple[int, list[str]]],
    merges: Merges,
    hidden_columns: frozenset[int],
) -> list[tuple[int, list[str]]]:
    """``records`` with the header row's merges read (``_two_row_header``), below any
    title rows. A title merged across the table was taken for the top row of a two-row
    header: every column became "Sales 2026 Region"; and the merges of a header under a
    title weren't read at all ("Q1: Plan; col3: Actual")."""

    titles = 0
    while titles < len(heads) and len({cell.strip() for cell in heads[titles][1]} - {""}) == 1:
        titles += 1
    if 0 < titles < len(heads):
        below = _two_row_header([heads[titles], *records[titles + 1 :]], merges, hidden_columns)
        titled = [*records[:titles], *below]
        if split_title_rows(titled)[0]:
            return titled
    return _two_row_header(records, merges, hidden_columns)


def _two_row_header(
    records: list[tuple[int, list[str]]],
    merges: Merges,
    hidden_columns: frozenset[int],
) -> list[tuple[int, list[str]]]:
    """Read a two-row header as one: "Rates" merged over C:D with "Meal" and "Hotel"
    under it heads those columns "Rates Meal" and "Rates Hotel" (each was "Rates",
    and the second row read as data). Only when the first row has a merge across
    columns and the second row's text all sits under such merges (or repeats the cell
    above, merged down)."""

    if len(records) < 3:
        return records
    (first_number, first), (second_number, second) = records[0], records[1]
    if second_number != first_number + 1:
        return records
    merged_here = merges.get(first_number, ())
    widest = max([len(first), len(second), *(column for column, _ in merged_here)])
    visible = [c for c in range(1, widest + len(hidden_columns) + 1) if c not in hidden_columns]
    under: set[int] = set()  # positions (in the visible row) under a header merge
    for column, anchor in merged_here:
        if anchor[0] == first_number and column in visible:
            under.add(visible.index(column))
            under.add(visible.index(anchor[1]) if anchor[1] in visible else -1)
    under.discard(-1)
    if not under:
        return records
    for position, text in enumerate(second):
        cell = text.strip()
        if not cell:
            continue
        above = first[position].strip() if position < len(first) else ""
        if position in under:
            if names_no_column(second, position, [cells for _, cells in records[2:]]):
                return records
        elif cell != above:
            return records
    if data_under_merges(under, [cells for _, cells in records[1:]]):
        return records
    header = list(first) + [""] * max(0, len(second) - len(first))
    for position in under:
        lower = second[position].strip() if position < len(second) else ""
        if lower and position < len(header):
            header[position] = f"{header[position].strip()} {lower}".strip()
    return [(first_number, header), *records[2:]]


def _int_attribute(element: ElementTree.Element, name: str) -> int | None:
    try:
        return int(element.get(name) or "")
    except ValueError:
        return None


# A sheet's name in its row labels when the table's title is there too: both and the
# row numbers fit in a label (MAX_SECTION_CHARS).
_TITLED_SHEET_CHARS = 40


def _sheet_sections(
    filename: str,
    page: int,
    title: str,
    records: list[tuple[int, list[str]]],
    rows_per_section: int,
    unsaved: frozenset[int] = frozenset(),
    block: Block | None = None,
    *,
    alone: bool = True,
    after_blank: frozenset[int] | None = None,
) -> list[DocumentSection]:
    if not records:
        return []
    sheet = title
    name = sheet if alone else f"{sheet} (rows {records[0][0]}-{records[-1][0]})"
    titles, records = split_title_rows(records)
    if titles:
        title = title[:_TITLED_SHEET_CHARS].strip()
    header = [cell.strip() for cell in records[0][1]]
    data_rows = records[1:]
    if not data_rows:
        return [
            DocumentSection(
                filename=filename,
                page=page,
                section=cap_section(f"{title} · Header"),
                text="; ".join(cell for cell in header if cell),
                boundary="isolated",
            )
        ]
    note_table(
        Table(
            name,
            header,
            data_rows,
            page,
            unsaved,
            sheet=sheet,
            is_list=block is not None and block.is_list,
            unsure=block is not None and block.unsure,
            after_blank=after_blank,
        )
    )
    sections: list[DocumentSection] = []
    if said := title_text(titles):
        sections.append(
            DocumentSection(
                filename=filename,
                page=page,
                section=cap_section(f"{title} · Title"),
                text=said,
                boundary="isolated",
            )
        )
    heading = f"{title[:80]} · {title_label(titles)}"
    for first, last, rendered in row_groups(header, data_rows, rows_per_section):
        label = f"{heading}Row {first}" if first == last else f"{heading}Rows {first}-{last}"
        sections.append(
            DocumentSection(
                filename=filename,
                page=page,
                section=cap_section(label),
                text="\n".join(line for _, line in rendered),
                boundary="isolated",
                # Chunks keep rows whole and are labelled with the rows they hold.
                line_rows=tuple(number for number, _ in rendered),
                row_label_prefix=heading,
            )
        )
    return sections


def _stands_out(row: Sequence[Any]) -> bool:
    """Whether every filled cell of a row is in bold, as names mostly are. Not a colour:
    that marks rows of data too."""

    filled = [cell for cell in row if cell.value not in (None, "")]
    return bool(filled) and all(cell.font.b for cell in filled)


def _shown(cell: Any) -> str:
    """A cell's text with the percent or currency sign the sheet shows: 25% is stored as
    0.25 and "$1,200.30" as 1200.3, and indexed so they said something else."""

    value = cell.value
    if isinstance(value, bool) or not isinstance(value, int | float):
        return _cell_text(value)
    percent, before, after = _number_signs(getattr(cell, "number_format", None) or "General")
    if percent:
        # Never rounded to what the format shows; twelve digits drop the float's noise.
        shown = format(Decimal(f"{value * 100:.12g}"), "f")
        return f"{shown.rstrip('0').rstrip('.') if '.' in shown else shown}%"
    text = _cell_text(value)
    if not (before or after):
        return _with_zeros(text, getattr(cell, "number_format", None) or "")
    if re.fullmatch(r"-?\d+\.\d", text):
        text += "0"  # an amount: 1200.3 is 1200.30
    sign, digits = ("-", text[1:]) if text.startswith("-") else ("", text)
    return f"{sign}{before}{digits}{after}"


_ZEROS_RE = re.compile(r"0{2,}")


def _with_zeros(text: str, number_format: str) -> str:
    """A code as its format shows it: 7 under "00000" is 00007."""

    shown = number_format.split(";", 1)[0]
    sign, digits = ("-", text[1:]) if text.startswith("-") else ("", text)
    if not (_ZEROS_RE.fullmatch(shown) and digits.isdecimal()):
        return text
    return sign + digits.zfill(len(shown))


# A currency in a number format: "[$€-407]" (the part before the dash; none names only a
# language), a quoted code ('"USD"'), or a currency character on its own.
_FORMAT_CURRENCY_RE = re.compile(r'\[\$([^\]-]*)[^\]]*\]|"\s*([A-Z]{3}|kr\.?|zł|Kč)\s*"')
_FORMAT_BRACKET_RE = re.compile(r"\[[^\]]*\]")
_FORMAT_LITERAL_RE = re.compile(r'"[^"]*"|\\.')


@lru_cache(maxsize=1024)
def _number_signs(number_format: str) -> tuple[bool, str, str]:
    """What ``number_format`` shows beside a number: whether it is a percentage, and the
    currency before or after it ("" for none)."""

    shown = number_format.split(";", 1)[0]  # the format of positive numbers
    if "%" in _FORMAT_LITERAL_RE.sub("", _FORMAT_BRACKET_RE.sub("", shown)):
        return True, "", ""
    symbol, at = "", -1
    match = _FORMAT_CURRENCY_RE.search(shown)
    if match is not None:
        symbol, at = (match.group(1) or match.group(2) or "").strip(), match.start()
    if not symbol:
        for index, char in enumerate(shown):
            if unicodedata.category(char) == "Sc" and shown[max(0, index - 1)] != "[":
                symbol, at = char, index
                break
    if not symbol:
        return False, "", ""
    digits = re.search(r"[0#?]", _FORMAT_BRACKET_RE.sub(lambda m: " " * len(m.group()), shown))
    if digits is not None and digits.start() < at:
        return False, "", f" {symbol}"
    return False, symbol if len(symbol) == 1 else f"{symbol} ", ""


def _cell_text(value: object) -> str:
    """A cell value as it reads in the sheet: 3 rather than 3.0, dates without a
    midnight time."""

    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float) and math.isfinite(value):
        # Fifteen digits, as Excel keeps and shows: 4.35 * 100 is stored as 434.99999999999994.
        shown = f"{value:.15g}"
        return f"{Decimal(shown):f}" if "e+" in shown else shown
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, datetime.timedelta) and value >= datetime.timedelta(0):
        minutes, seconds = divmod(int(value.total_seconds()), 60)
        fraction = f".{value.microseconds:06}".rstrip("0").rstrip(".")
        return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}{fraction}"
    return str(value)

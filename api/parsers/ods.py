"""OpenDocument spreadsheets (.ods): each sheet a page, its rows rendered like a CSV's."""

from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from api.parsers.common import (
    MAX_TITLE_ROWS,
    ZIP_MAX_EXPANDED_BYTES,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    check_zip_expanded_size,
    refuse_zip_xml_dtd,
)
from api.parsers.odt import (
    _TABLE,
    HiddenStyles,
    _count,
    merged_across,
    merges_of,
    read_odf,
    row_cells,
    warn_hidden,
)
from api.parsers.xlsx import Merges, _sheet_sections, headed
from api.settings import AppSettings

_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
# Repeated rows with values are written out at most this many times; repeated empty
# rows only move the row numbers on (a sheet's padding is often a million of them).
_MAX_REPEATED_ROWS = 64
# Columns looked at for being hidden (a spreadsheet's own most).
_MAX_COLUMNS = 16_384


def _hidden_columns(table: ElementTree.Element) -> set[int]:
    """The positions of a sheet's hidden columns, among those a row's cells can fill."""

    hidden: set[int] = set()
    position = 0
    for column in table.iter(f"{_TABLE}table-column"):
        repeat = _count(column, f"{_TABLE}number-columns-repeated", 1 << 30)
        if column.get(f"{_TABLE}visibility") in ("collapse", "filter"):
            hidden.update(range(position, min(position + repeat, _MAX_COLUMNS)))
        position += repeat
        if position >= _MAX_COLUMNS:
            break
    return hidden


def parse_ods_document(
    filename: str, content: bytes, settings: AppSettings | None = None
) -> list[DocumentSection]:
    """Render each sheet's rows as "header: value; ..." text in row-range sections,
    labelled ``"<sheet> · Rows 4-53"`` with spreadsheet row numbers — as XLSX is. Cells
    read as they show (their text); formulas are not evaluated."""

    limits = settings if settings is not None else AppSettings.model_construct()
    rows_per_section = int(limits.csv_rows_per_section)
    max_cells = int(limits.max_spreadsheet_cells)
    check_zip_expanded_size(filename, content, "ODS", ZIP_MAX_EXPANDED_BYTES)
    refuse_zip_xml_dtd(filename, content, "ODS")
    try:
        with ZipFile(BytesIO(content)) as archive:
            root, styles_root = read_odf(archive)
    except (BadZipFile, KeyError, ElementTree.ParseError, OSError) as exc:
        raise DocumentParseError(f"Could not parse ODS '{filename}'.") from exc

    body = root.find(f"{_OFFICE}body/{_OFFICE}spreadsheet")
    if body is None:
        raise EmptyDocumentError(f"ODS '{filename}' has no sheets.")
    # Hidden sheets and rows (INDEX_HIDDEN_CONTENT), as in XLSX. Pages and row numbers
    # stay the sheets' and rows' own.
    hidden = bool(settings is not None and settings.index_hidden_content)
    styles = None if hidden else HiddenStyles(root, styles_root)
    hidden_sheets = hidden_rows = hidden_cells = 0
    sections: list[DocumentSection] = []
    cells = 0
    for page, table in enumerate(body.iter(f"{_TABLE}table"), start=1):
        if styles is not None and table.get(f"{_TABLE}style-name") in styles.table:
            hidden_sheets += 1
            continue
        title = table.get(f"{_TABLE}name") or f"Sheet {page}"
        unseen = _hidden_columns(table) if styles is not None else set()
        left_out: set[int] = set()
        records: list[tuple[int, list[str]]] = []
        after_blank: set[int] = set()
        blank = False
        number = 0
        above = merges_of(table)
        # The first rows' merges across columns, as XLSX's (``headed``).
        heads: list[tuple[int, list[str]]] = []
        across: Merges = {}
        for row in table.iter(f"{_TABLE}table-row"):
            if styles is not None and row.get(f"{_TABLE}visibility") in ("collapse", "filter"):
                repeat = _count(row, f"{_TABLE}number-rows-repeated", 1 << 30)
                if any(value.strip() for value in row_cells(row)):
                    hidden_rows += min(repeat, _MAX_REPEATED_ROWS)
                # A merge that starts or goes on here covers the shown rows after it.
                row_cells(row, styles, above)
                number += repeat
                continue
            values = row_cells(row, styles, above, unseen)
            spans = merged_across(row) if len(heads) <= MAX_TITLE_ROWS else []
            wide = list(values)
            for start, end in spans:
                if start < len(values) and values[start].strip():
                    wide.extend([""] * (end - len(wide)))
                    wide[start:end] = [cell or values[start] for cell in wide[start:end]]
            if unseen:
                left_out.update(i for i in unseen if i < len(values) and values[i].strip())
                values = [value for i, value in enumerate(values) if i not in unseen]
            filled = any(value.strip() for value in values)
            repeat = _count(row, f"{_TABLE}number-rows-repeated", 1 << 30)
            if not filled:
                blank = True
                number += repeat
                continue
            for _ in range(min(repeat, _MAX_REPEATED_ROWS)):
                number += 1
                cells += len(values) + 1
                if cells > max_cells:
                    raise DocumentParseError(
                        f"ODS '{filename}' has more than {max_cells} cells "
                        "(MAX_SPREADSHEET_CELLS). Split it into smaller files."
                    )
                if blank:
                    after_blank.add(number)
                    blank = False
                records.append((number, list(values)))
                if len(heads) <= MAX_TITLE_ROWS:
                    heads.append((number, [v for i, v in enumerate(wide) if i not in unseen]))
                    across[number] = [
                        (column + 1, (number, start + 1))
                        for start, end in spans
                        for column in range(start + 1, end)
                    ]
            number += max(repeat - _MAX_REPEATED_ROWS, 0)
        hidden_cells += len(left_out)
        if records:
            hidden_numbers = frozenset(i + 1 for i in unseen)
            records = headed([heads[0], *records[1:]], heads, across, hidden_numbers)
        sections.extend(
            _sheet_sections(
                filename,
                page,
                title,
                records,
                rows_per_section,
                after_blank=frozenset(after_blank),
            )
        )
    warn_hidden(filename, hidden_sheets, "sheet(s)")
    warn_hidden(filename, hidden_rows, "row(s)")
    warn_hidden(filename, hidden_cells, "column(s)")
    if not sections:
        raise EmptyDocumentError(f"ODS '{filename}' has no cell values.")
    return sections

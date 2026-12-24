"""CSV parsing: rows rendered as text, grouped into labelled sections."""

from __future__ import annotations

import io
import re

from api.parsers.common import (
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    row_groups,
)
from api.settings import AppSettings

_DEFAULT_CSV_ROWS_PER_SECTION = 50

# The line Excel writes first to name the file's separator; it doesn't show it as a row.
_SEP_LINE_RE = re.compile(r'"?sep=([^\w\s"]|\t)"?[ \t]*(?:\r?\n|$)', re.IGNORECASE)

# A cell may be as long as an upload may be large (MAX_UPLOAD_BYTES is 50 MB).
_FIELD_SIZE_LIMIT = 1 << 27


def parse_csv_document(
    filename: str,
    text: str,
    settings: AppSettings | None = None,
    *,
    delimiter: str | None = None,
) -> list[DocumentSection]:
    """Render CSV rows as self-describing text, grouped into row-range sections."""

    import csv

    rows_per_section = (
        int(settings.csv_rows_per_section)
        if settings is not None
        else _DEFAULT_CSV_ROWS_PER_SECTION
    )
    given = delimiter
    declared = _SEP_LINE_RE.match(text)
    if declared is not None:
        given = given or declared.group(1)
        text = text[declared.end() :]
    skip_space = False
    try:
        # Only real separators: left to guess, the sniffer split a one-column file of
        # prose ("title\nalpha beta\ngamma delta") on the letter "l".
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t|")
        delimiter = dialect.delimiter
        # Name, "a, b": without it the quotes are text, and the cell is cut at its comma.
        skip_space = bool(dialect.skipinitialspace)
    except csv.Error:
        delimiter = ","
    if given is not None:
        skip_space = skip_space and delimiter == given
        delimiter = given  # .tsv: tab-separated, whatever the first rows look like
    # A stream with newline="", as the csv module requires: str.splitlines() cut quoted
    # multi-line cells apart and also split on \u2028/\x0c inside a cell.
    # The default 128 KiB field limit failed a whole file over one long cell; the
    # upload cap already bounds the input.
    if csv.field_size_limit() < _FIELD_SIZE_LIMIT:
        csv.field_size_limit(_FIELD_SIZE_LIMIT)
    reader = csv.reader(
        io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=skip_space
    )
    try:
        # Numbered before blank rows are dropped, so a section label names the rows a
        # spreadsheet shows ("Rows 4-9"), not positions among the non-blank ones.
        records = [
            (number, row)
            for number, row in enumerate(reader, 1)
            if any(cell.strip() for cell in row)
        ]
    except csv.Error as exc:  # e.g. a field past csv.field_size_limit()
        raise DocumentParseError(f"Could not parse CSV '{filename}': {exc}") from exc
    if not records:
        raise EmptyDocumentError(f"CSV '{filename}' has no rows.")

    header = [cell.strip() for cell in records[0][1]]
    data_rows = records[1:]
    if not data_rows:
        # Header-only file: treat the header row itself as the single section.
        return [
            DocumentSection(
                filename=filename,
                page=1,
                section="Header",
                text="; ".join(header),
            )
        ]

    sections: list[DocumentSection] = []
    for first, last, rendered in row_groups(header, data_rows, rows_per_section):
        sections.append(
            DocumentSection(
                filename=filename,
                page=1,
                section=f"Rows {first}-{last}",
                text="\n".join(line for _, line in rendered),
                # Chunks keep rows whole and are labelled with the rows they hold.
                line_rows=tuple(number for number, _ in rendered),
            )
        )
    if not sections:
        raise EmptyDocumentError(f"CSV '{filename}' has no data rows.")
    return sections

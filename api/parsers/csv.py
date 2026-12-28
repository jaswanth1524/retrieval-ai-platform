"""CSV parsing: rows rendered as text, grouped into labelled sections."""

from __future__ import annotations

import io
import re

from api.parsers.common import (
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    Table,
    note_table,
    row_groups,
    split_title_rows,
    title_label,
    title_text,
)
from api.settings import AppSettings

_DEFAULT_CSV_ROWS_PER_SECTION = 50

# The line Excel writes first to name the file's separator; it doesn't show it as a row.
_SEP_LINE_RE = re.compile(r'"?sep=([^\w\s"]|\t)"?[ \t]*(?:\r?\n|$)', re.IGNORECASE)

# A cell may be as long as an upload may be large (MAX_UPLOAD_BYTES is 50 MB).
_FIELD_SIZE_LIMIT = 1 << 27


_SAMPLE_CHARS = 2048
_MAX_TITLE_LINES = 5


def _steady_delimiter(sample: str, guess: str) -> str:
    """The separator that gives the rows as many cells as their header from the earliest
    line on; ``guess`` when none does, or when it does as well. Under a title line, a file
    of "1,5;2" was split at its decimal commas."""

    import csv

    def table_start(delimiter: str) -> int | None:
        """How many title lines come before an even table; None without one."""

        try:
            rows = csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter)
            widths = [len(row) for row in rows if any(cell.strip() for cell in row)]
        except csv.Error:
            return None
        titles = next((at for at, width in enumerate(widths) if width > 1), len(widths))
        table = widths[titles:]
        # A row may leave out its last empty cells; none has more than the header, and
        # one without the separator at all is only the last (a total, a note).
        even = (
            titles <= _MAX_TITLE_LINES
            and len(table) >= 2
            and max(table) == table[0]
            and min(table[:-1]) > 1
            and table.count(table[0]) * 2 >= len(table)
        )
        return titles if even else None

    starts = {each: at for each in ",;\t|" if (at := table_start(each)) is not None}
    if not starts:
        return guess
    first = min(starts.values())
    best = [each for each, at in starts.items() if at == first]
    return guess if guess in best or len(best) > 1 else best[0]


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
        dialect = csv.Sniffer().sniff(text[:_SAMPLE_CHARS], delimiters=",;\t|")
        delimiter = dialect.delimiter
        # Name, "a, b": without it the quotes are text, and the cell is cut at its comma.
        skip_space = bool(dialect.skipinitialspace)
    except csv.Error:
        delimiter = ","
    if given is None:
        # Whole lines: a row cut off by the sample has fewer cells.
        sample = text[:_SAMPLE_CHARS]
        whole = sample if len(text) <= _SAMPLE_CHARS else sample[: sample.rfind("\n") + 1]
        delimiter = _steady_delimiter(whole, delimiter)
    else:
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

    titles, records = split_title_rows(records)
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

    note_table(Table(titles[0] if titles else filename, header, data_rows, separator=delimiter))
    sections: list[DocumentSection] = []
    if said := title_text(titles):
        sections.append(DocumentSection(filename=filename, page=1, section="Title", text=said))
    heading = title_label(titles)
    for first, last, rendered in row_groups(header, data_rows, rows_per_section):
        sections.append(
            DocumentSection(
                filename=filename,
                page=1,
                section=f"{heading}Rows {first}-{last}",
                text="\n".join(line for _, line in rendered),
                # Chunks keep rows whole and are labelled with the rows they hold.
                line_rows=tuple(number for number, _ in rendered),
                row_label_prefix=heading,
            )
        )
    if not sections:
        raise EmptyDocumentError(f"CSV '{filename}' has no data rows.")
    return sections

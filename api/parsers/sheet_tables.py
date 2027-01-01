"""Where one table on a sheet ends and the next begins.

A second table under a blank row was read under the first one's names ("Region: Pump; Q1:
5") and added to its figures. Excel's own table ranges say for sure where one starts, and so
does a row of names after a blank row that is in bold as the first names are. Without either,
words over a column of numbers after a blank row are most likely names: the text is read so,
and ``table_query`` gives no figure (``Table.unsure``).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from api.parsers.common import MAX_TITLE_ROWS, looks_numeric, split_title_rows

Records = Sequence[tuple[int, Sequence[str]]]

# What stands in a column of numbers where one is missing: the row is data.
_NO_NUMBER = frozenset(
    """n/a|na|n.a.|n.a|none|nil|null|no|yes|x|-|--|\u2013|\u2014|?|tbd|tbc|tba|pending|unknown|missing|
    open|closed|cancelled|canceled|free|void|error|not available|not applicable|not reported|
    not known|no data|no value|not yet|sold out|out of stock|waived|included|excluded|
    k.a.|keine|keine angabe|offen|entf\u00e4llt|unbekannt|s.o.|nc|n.c.|inconnu|n.d.|nd|ninguno|
    pendiente|sconosciuto""".replace("\n", "")
    .replace("    ", "")
    .split("|")
)
# "Q1", "H2 2026", "FY24", "Week 12": names with a number in them. "see note 3" is a remark.
_NAME_WITH_DIGITS_RE = re.compile(r"[^\W\d_]{1,12}\W{0,2}\d{1,4}(?:\W\d{2,4})?|[^\W\d_]+ \(\w+\)")
_HAS_DIGIT_RE = re.compile(r"\d")
_YEAR_RE = re.compile(r"(?:19|20)\d\d")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?")
_MAX_NAME_CHARS = 60
# Rows of the tables looked at on either side of a blank row: enough to say what a column
# holds, however long the tables are.
_ROWS_ABOVE = 200
_ROWS_BELOW = 50
# How sure it is that a row holds the names of another table.
POSSIBLE, LIKELY, SURE = range(3)


def holds_a_value(cell: str) -> bool:
    """A number or a date, as the spreadsheet parsers write them."""

    return looks_numeric(cell) or _DATE_RE.fullmatch(cell) is not None


def _is_name(cell: str) -> bool:
    if len(cell) > _MAX_NAME_CHARS or cell.casefold() in _NO_NUMBER:
        return False
    return not any(char.isdigit() for char in cell) or bool(_NAME_WITH_DIGITS_RE.fullmatch(cell))


def _at(row: Sequence[str], column: int) -> str:
    return row[column].strip() if column < len(row) else ""


def _titled(records: Records) -> tuple[Records, int]:
    """``records`` from their header on, and how many title rows are above it."""

    plain = [(number, list(row)) for number, row in records]
    titles, rest = split_title_rows(plain)
    return rest, len(titles)


def names_under(
    above: Records, below: Records, is_value: Callable[[str], bool] = holds_a_value
) -> tuple[int, int] | None:
    """Whether ``below`` (the rows after a blank one) starts a table other than ``above``
    (its header first): the position of its row of names, and how sure that is
    (``POSSIBLE``, ``LIKELY``, ``SURE``). None for more rows of the same table, a total, a
    source, notes."""

    above, _ = _titled(above[:_ROWS_ABOVE])
    if len(above) < 2 or len(below) < 2:
        return None
    header = above[0][1]
    lead = 0
    while lead < min(MAX_TITLE_ROWS, len(below) - 2) and _is_title(below[lead][1]):
        lead += 1
    row = below[lead][1]
    under = [cells for _, cells in below[lead + 1 : lead + 1 + _ROWS_BELOW]]
    named = [column for column in range(len(row)) if _at(row, column)]
    names = [_at(row, column).casefold() for column in named]
    if len(named) < 2 or len(set(names)) < len(names):
        return None
    if [cell.strip().casefold() for cell in row if cell.strip()] == [
        cell.strip().casefold() for cell in header if cell.strip()
    ]:
        return lead, SURE
    body = [cells for _, cells in above[1:]]
    first = named[0]
    labels = [_at(cells, first) for cells in [*body, *under]]
    if any(label.casefold() == names[0] for label in labels):
        return None  # "West" again: another row of it
    if _HAS_DIGIT_RE.search(names[0]) and any(map(_HAS_DIGIT_RE.search, labels)):
        return None  # "Week 12 | closed" among weeks
    signs = 0
    years = False
    for column in named:
        name = _at(row, column)
        over = [cell for cells in body if (cell := _at(cells, column))]
        beneath = [cell for cells in under if (cell := _at(cells, column))]
        year = _YEAR_RE.fullmatch(name) is not None
        if year:
            # "Product | 2025" under "Region | 2024".
            if any(not _YEAR_RE.fullmatch(cell) for cell in beneath):
                signs += _YEAR_RE.fullmatch(_at(header, column)) is not None
                near = any(_YEAR_RE.fullmatch(cell) for cell in [*over, *beneath])
                years = years or (name.startswith("20") and not near)
            continue
        if is_value(name) or not _is_name(name):
            return None
        numbers = [is_value(cell) for cell in over if cell.casefold() not in _NO_NUMBER]
        after = [is_value(cell) for cell in beneath if cell.casefold() not in _NO_NUMBER]
        if name.casefold() == _at(header, column).casefold():
            signs += 1  # the column's own name again
            continue
        if not after or sum(after) * 2 < len(after):
            continue
        # Words where (mostly) numbers were, over numbers; or the first numbers of a column of
        # words.
        if (numbers and sum(numbers) * 2 >= len(numbers)) or (not any(numbers) and len(after) > 1):
            signs += 1
        elif not numbers:
            signs += 1  # a column without a value above, or one the table above doesn't have
    if signs:
        return lead, LIKELY
    # "Site | 2025" under "Region | Amount": names, or a region with an amount of 2025?
    return (lead, POSSIBLE) if years else None


def _is_title(row: Sequence[str]) -> bool:
    return bool(_at(row, 0)) and not any(cell.strip() for cell in row[1:])


@dataclass(frozen=True)
class ListRange:
    """A range Excel itself calls a table ("Format as table"), 1-based."""

    top: int
    left: int
    bottom: int
    right: int


def list_ranges(
    archive: ZipFile | None,
    sheet_path: str,
    bounds: Callable[[str], tuple[int, int, int, int] | None],
) -> list[ListRange]:
    """The sheet's own tables that have a row of names, top to bottom; [] when none can be
    read (they are extra: the sheet reads without them)."""

    if archive is None or not sheet_path:
        return []
    sheet = sheet_path.lstrip("/")
    folder, name = posixpath.split(sheet)
    found: list[ListRange] = []
    try:
        relations = ElementTree.fromstring(archive.read(f"{folder}/_rels/{name}.rels"))  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
        for relation in relations:
            if not (relation.get("Type") or "").endswith("/table"):
                continue
            target = relation.get("Target") or ""
            path = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
            table = ElementTree.fromstring(archive.read(path))  # noqa: S314 - as above
            at = bounds(table.get("ref") or "")
            if at is not None and at[2] > at[0] and table.get("headerRowCount") != "0":
                found.append(ListRange(*at))
    except (KeyError, OSError, ElementTree.ParseError, BadZipFile):
        return []
    return sorted(found, key=lambda each: (each.top, each.left))


@dataclass
class Block:
    """The rows of one table of a sheet, its titles and what follows it included."""

    records: list[tuple[int, list[str]]]
    # The columns (positions) cut off before its first.
    left: int = 0
    # Excel's own table, whole: a blank row in it is a gap.
    is_list: bool = False
    # Only its looks say where it starts or ends.
    unsure: bool = False


def split_tables(
    records: list[tuple[int, list[str]]],
    ranges: Sequence[ListRange],
    hidden_columns: Collection[int],
    after_blank: Collection[int],
    stand_out: Collection[int],
) -> list[Block]:
    """A sheet's rows as its tables, one below the other or side by side. ``after_blank``:
    the numbers of the rows under a blank one; ``stand_out``: the first rows, those and the
    few under them, where they are in bold and the next row isn't."""

    def position(column: int) -> int:
        return column - 1 - sum(1 for each in hidden_columns if each < column)

    beside = _beside(ranges)
    blocks: list[Block] = []
    aside: list[Block] = []
    for bands, bottom in beside:
        for at, band in enumerate(bands[1:], start=1):
            start = position(band[0].left)
            end = position(bands[at + 1][0].left) if at + 1 < len(bands) else None
            top = min(each.top for each in band)
            taken: list[tuple[int, list[str]]] = []
            for number, row in records:
                if top <= number <= bottom and any(cell.strip() for cell in row[start:end]):
                    taken.append((number, row[start:end]))
                    row[start:end] = [""] * len(row[start:end])
            aside += _down(taken, band, after_blank, stand_out, start)
    kept = [each for each in ranges if not any(each in b for bands, _ in beside for b in bands[1:])]
    records = [(number, row) for number, row in records if any(cell.strip() for cell in row)]
    blocks = _down(records, kept, after_blank, stand_out, 0)
    return sorted([*blocks, *aside], key=lambda block: (block.records[0][0], block.left))


def _beside(ranges: Sequence[ListRange]) -> list[tuple[list[list[ListRange]], int]]:
    """The groups of ranges that share rows, each as its bands of columns, left to right,
    with the last row of the group."""

    groups: list[list[ListRange]] = []
    for each in ranges:
        if groups and each.top <= max(other.bottom for other in groups[-1]):
            groups[-1].append(each)
        else:
            groups.append([each])
    found = []
    for group in groups:
        bands: list[list[ListRange]] = []
        for each in sorted(group, key=lambda each: each.left):
            if bands and each.left <= max(other.right for other in bands[-1]):
                bands[-1].append(each)
            else:
                bands.append([each])
        if len(bands) > 1:
            found.append((bands, max(each.bottom for each in group)))
    return found


def _down(
    records: list[tuple[int, list[str]]],
    ranges: Sequence[ListRange],
    after_blank: Collection[int],
    stand_out: Collection[int],
    left: int,
) -> list[Block]:
    """``records`` cut at each row that starts another table."""

    tops = {each.top for each in ranges}
    inside = {
        number for number, _ in records if any(each.top < number <= each.bottom for each in ranges)
    }
    blocks: list[Block] = []
    start = 0
    unsure = False

    def _is_list(end: int) -> bool:
        return all(number in inside for number, _ in records[start + 1 : end])

    for at, (number, _) in enumerate(records):
        if at == start:
            continue
        cut, sure = at, True
        if number in tops:
            # The title rows right above it go with it.
            while cut > start and _is_title(records[cut - 1][1]) and at - cut < MAX_TITLE_ROWS:
                cut -= 1
        elif number in after_blank and number not in inside and at - start > 1:
            end = next(
                (
                    later
                    for later in range(at + 1, min(len(records), at + _ROWS_BELOW))
                    if records[later][0] in after_blank or records[later][0] in tops
                ),
                min(len(records), at + _ROWS_BELOW),
            )
            found = names_under(records[start : min(at, start + _ROWS_ABOVE)], records[at:end])
            if found is None:
                continue
            # Bold alone may mark a row of data: only where the first names are bold too.
            header = _titled(records[start : start + MAX_TITLE_ROWS + 2])[0][0][0]
            bold = {header, records[at + found[0]][0]} <= set(stand_out)
            if found[1] == POSSIBLE and not bold:
                continue
            sure = found[1] == SURE or (found[1] == LIKELY and bold)
        else:
            continue
        if cut > start:
            blocks.append(Block(records[start:cut], left, _is_list(cut), unsure or not sure))
            start, unsure = cut, not sure
    if records:
        blocks.append(Block(records[start:], left, _is_list(len(records)), unsure))
    return blocks

"""Work a figure out of a whole spreadsheet: "the total of Q1 for the North region".

An answer reads a handful of passages, so it can't add up a column of 400 rows. This
does, over the stored original: a small request (sheet, operation, column, filters,
group) is checked against the file's real sheets and columns and worked out in decimal
arithmetic. No model is involved here; ``question_calculations`` asks one to fill in the
request for a question.

The rows are the ones the parsers index (``common.collecting_tables``): the same header
row, titles, merged cells and hidden rows, so a figure and the passages agree. A row that
is itself a total is left out, or a column's sum would count everything twice. What
can't be worked out honestly is refused (``TableQueryError``) rather than guessed:
several currencies, a formula saved without its value, a column that isn't there, a cell
that holds a number nobody can be sure of ("12-15").
"""

from __future__ import annotations

import datetime
import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from pathlib import PurePosixPath
from typing import Any

from api.calculation import (
    MAX_FILTERS,
    PLACES_MAX,
    Calculation,
    Operation,
    Period,
    TableFilter,
    TableQuery,
)
from api.documents import DocumentError, parse_document_bytes
from api.figure_dates import MONTH_NAME, month_number
from api.named_rows import HYPHENS
from api.number_scales import SCALES
from api.parsers.common import (
    StoredCell,
    Table,
    collect_parse_warnings,
    collecting_tables,
)
from api.parsers.sheet_tables import names_under
from api.settings import AppSettings

SPREADSHEET_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".ods", ".csv", ".tsv"})
# Groups a result lists; an answer's text names fifty of them, and the smallest, so a
# question ("which customer spent the most?") may have many more.
MAX_GROUPS = 200
MAX_GROUPS_ASKED = 20_000

_TEST_WORDS: dict[str, str] = {
    "equals": "is",
    "not_equals": "is not",
    "contains": "contains",
    "greater": "is more than",
    "greater_or_equal": "is at least",
    "less": "is less than",
    "less_or_equal": "is at most",
}
_OPERATION_WORDS: dict[str, str] = {
    "sum": "sum",
    "average": "average",
    "median": "median",
    "min": "lowest value",
    "max": "highest value",
    "count": "number of rows",
    "count_distinct": "number of different values",
    "range": "difference between the highest and the lowest value",
}
# What takes any cell, not only numbers and dates.
_COUNTS = frozenset({"count", "count_distinct"})


class TableQueryError(DocumentError):
    """The calculation can't be done as asked: the message says why, and what there is."""


def is_spreadsheet(filename: str) -> bool:
    return PurePosixPath(filename).suffix.lower() in SPREADSHEET_EXTENSIONS


@dataclass(frozen=True)
class GroupResult:
    group: str
    # None: no row of the group has a number there.
    value: str | None
    rows_used: int
    # With a share: what ``value`` is the percentage of.
    amount: str | None = None


@dataclass(frozen=True)
class TableResult:
    filename: str
    sheet: str
    query: TableQuery
    # As the sheet writes it ("€1,200.30", "25%"); None when no row had a number.
    value: str | None
    # The rows the filters let through, and those of them with no number in the column.
    rows_matched: int
    rows_skipped: int
    # Rows of the sheet that are totals themselves, left out.
    total_rows: int
    # The rows it was worked out from: "4-9, 12".
    rows: str
    # The sheet's place in the file, which is its passages' page.
    page: int = 1
    # Largest first.
    groups: tuple[GroupResult, ...] = ()
    # "min" and "max": the first rows that hold the value, whole.
    held_by: tuple[str, ...] = ()
    # "min" and "max" of a column of dates: the earliest and the latest.
    dates: bool = False
    # Cells with a digit in their words ("see note 3"), left out: the figure isn't exact.
    unclear: tuple[str, ...] = ()
    # What the reader left out (hidden rows), as an upload's result says it.
    notes: tuple[str, ...] = ()
    # The one figure before it was written, and what of it the words need: the values a list
    # is made of, or the two amounts of a share.
    figure: Decimal | None = None
    group_figures: Mapping[str, Decimal] = field(default_factory=dict)
    unit: str = ""
    parts: tuple[str, ...] = ()
    # Rows (or groups) outside the ones taken that have the same value as the last of them.
    tied: int = 0
    below_zero: bool = False

    @property
    def rows_used(self) -> int:
        return self.rows_matched - self.rows_skipped


@dataclass(frozen=True)
class SheetColumns:
    """A sheet's columns, with a few of each one's values: what a request can name."""

    sheet: str
    columns: tuple[tuple[str, tuple[str, ...]], ...]
    rows: int
    # The columns that hold some value more than once: rows of one customer, one month.
    repeated: frozenset[str] = frozenset()
    # Every value of each column of words, by the column's name. For the server's own checks:
    # a prompt has the few of ``columns``.
    values: Mapping[str, frozenset[str]] = field(default_factory=dict, hash=False)


# --- Reading ---------------------------------------------------------------------------

# A file's tables, and what the parser said it left out.
ParsedTables = tuple[list[Table], list[str]]


def read_tables(filename: str, content: bytes, settings: AppSettings) -> ParsedTables:
    """The file's tables as the parser reads them, and what it said it left out."""

    if not is_spreadsheet(filename):
        raise TableQueryError(
            f"'{filename}' is not a spreadsheet: calculations need XLSX, XLSM, ODS, CSV or TSV."
        )
    with collecting_tables() as tables, collect_parse_warnings() as warnings:
        parse_document_bytes(filename, content, settings)
    if not tables:
        raise TableQueryError(f"'{filename}' has no table with rows under a header.")
    # A sentence for a title or a header is cut: a result names both.
    tables = [
        replace(
            each,
            name=_plain(each.name)[:_NAME_CHARS],
            header=[_plain(name)[:_NAME_CHARS] for name in each.header],
        )
        for each in tables
    ]
    # A workbook's numbers are stored; a text file's are as somebody wrote them.
    tables = [
        replace(each, decimal_comma=_writes_decimal_comma(each))
        if each.separator
        else replace(each, rows=[(number, _stored(row)) for number, row in each.rows])
        for each in tables
    ]
    return tables, warnings


def _stored(row: Sequence[str]) -> list[str]:
    return [cell.stored if isinstance(cell, StoredCell) else cell for cell in row]


_NAME_CHARS = 200
_SAMPLES = 12
_SAMPLE_CHARS = 40


def describe_tables(
    filename: str, content: bytes, settings: AppSettings
) -> tuple[SheetColumns, ...]:
    """What each sheet's columns are called and hold."""

    return describe_over(filename, read_tables(filename, content, settings))


def describe_over(filename: str, parsed: ParsedTables) -> tuple[SheetColumns, ...]:
    """The same of tables read before (runs in the parse process, see ``tables_kept``)."""

    tables, _ = parsed
    described = []
    for table in tables:
        columns = []
        repeated = set()
        every: dict[str, frozenset[str]] = {}
        for index, name in enumerate(_column_names(table)):
            values = Counter(
                value[:_SAMPLE_CHARS] for _, row in table.rows if (value := _cell(row, index))
            )
            if not values:
                continue
            numeric = all(parse_amount(value) is not None for value in values)
            samples = [value for value, _ in values.most_common(3 if numeric else _SAMPLES)]
            columns.append((name, tuple(samples)))
            if values.most_common(1)[0][1] > 1:
                repeated.add(name)
            if not numeric:
                every[name] = frozenset(_cell(row, index) for _, row in table.rows) - {""}
        described.append(
            SheetColumns(table.name, tuple(columns), len(table.rows), frozenset(repeated), every)
        )
    return tuple(described)


def _column_names(table: Table) -> list[str]:
    """Every column's name, as the indexed rows call it ("col3" without a header)."""

    width = max([len(table.header), *(len(row) for _, row in table.rows)])
    return [
        _plain(table.header[index])
        if index < len(table.header) and table.header[index].strip()
        else f"col{index + 1}"
        for index in range(width)
    ]


def _plain(text: str) -> str:
    # "é" as one character, whether the file or the question wrote it as one or two.
    # Every hyphen as "-": a model asks for "M\u2011102" of a sheet that has M-102.
    return unicodedata.normalize("NFC", " ".join(text.split())).translate(HYPHENS)


def _cell(row: Sequence[str], index: int) -> str:
    return _plain(row[index]) if index < len(row) else ""


# --- Numbers ---------------------------------------------------------------------------

_SPACES_RE = re.compile(r"[\s\u00a0\u202f\u2009']")
# "1 200" is a number; "10 20" is two, and 6'2 a height.
_NOT_THOUSANDS_RE = re.compile(r"\d[\s\u00a0\u202f\u2009']+(?!\d{3}(?!\d))\d")
# What may stand beside a number: a percent sign, a currency's sign or code.
_UNIT_RE = re.compile(r"%|[$€£¥₹₩₽₺₪₫฿]|\b(?:[A-Z]{3}|kr\.?|zł|Kč)(?![A-Za-z])|(?<=\d)[A-Z]{3}\b")
# "INV-100" is an identifier, not minus a hundred of a currency called INV.
_IDENTIFIER_RE = re.compile(r"(?!EUR|USD|GBP|CHF|JPY|INR|CAD|AUD)[A-Z]{3}[-\u2212]\d")
_POINT_RE = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+")
_COMMA_RE = re.compile(r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
_EXPONENT_RE = re.compile(r"\d(?:\.\d+)?[eE][+-]?\d{1,2}")
# A comma that can only be a decimal one ("12,5", "1.234,56"), or only a thousands one.
_SURELY_COMMA_RE = re.compile(r"\d,\d{1,2}$|\d,\d{4,}$|\.\d{3},\d|\.\d{3}\.\d{3}|^0,\d")
_SURELY_POINT_RE = re.compile(r"\d\.\d{1,2}$|\d\.\d{4,}$|,\d{3}\.\d|,\d{3},\d{3}|^0\.\d|\.\d+[eE]")


# What a quantity is measured in, each with the ways it is written. Not converted: grams
# and kilograms in one column are two units.
_MEASURES: dict[str, str] = {
    written: unit
    for unit, ways in {
        "kg": "kg kgs kilo kilos kilogram kilograms",
        "g": "g gram grams",
        "mg": "mg",
        "t": "t tonne tonnes",
        "ton": "ton tons",
        "lb": "lb lbs",
        "oz": "oz",
        "km": "km kms kilometre kilometres kilometer kilometers",
        "m": "m metre metres meter meters",
        "cm": "cm",
        "mm": "mm",
        "mi": "mi mile miles",
        "ft": "ft foot feet",
        "in": "in inch inches",
        "yd": "yd yard yards",
        "l": "l L litre litres liter liters",
        "ml": "ml",
        "cl": "cl",
        "gal": "gal gallon gallons",
        "m²": "m² m2 sqm",
        "m³": "m³ m3",
        "km²": "km² km2",
        "ft²": "ft² ft2 sqft",
        "ha": "ha hectare hectares",
        "acre": "acre acres",
        "h": "h hr hrs hour hours",
        "min": "min mins minute minutes",
        "s": "s sec secs second seconds",
        "day": "day days",
        "week": "week weeks",
        "month": "month months",
        "year": "year years yr yrs",
        "Wh": "Wh",
        "kWh": "kWh",
        "MWh": "MWh",
        "GWh": "GWh",
        "W": "W",
        "kW": "kW",
        "MW": "MW",
        "kB": "kB KB",
        "MB": "MB",
        "GB": "GB",
        "TB": "TB",
        "Hz": "Hz",
        "MHz": "MHz",
        "GHz": "GHz",
        "km/h": "km/h kph",
        "mph": "mph",
        "°C": "°C",
        "°F": "°F",
        "pcs": "pcs pc piece pieces",
        "item": "item items",
        "unit": "unit units",
    }.items()
    for written in ways.split()
}
# Short enough that another case is another unit (MW, mW; Mb, MB; "5 M"): only as written.
_ANY_CASE = {
    written.casefold(): unit
    for written, unit in _MEASURES.items()
    if len(written) > 2 or unit in ("kg", "km", "cm", "mm", "ml", "cl", "lb", "oz", "ft")
}
# "£1.2m", "1.5k": thousands, millions and billions. A bare "5 m" is five metres, and a
# bare "5M" or "5b" could be anything.
_MONEY_SCALES = {**SCALES, "m": 6, "b": 9}
# The word a number ends with.
_LAST_WORD_RE = re.compile(r"(?<=[\d)\s])(°?[^\W\d_]+(?:[²³]|[23](?!\d))?(?:/[^\W\d_]+)?)\.?$")


def _measure(unit: str) -> str | None:
    return _MEASURES.get(unit) or _ANY_CASE.get(unit.casefold())


def _same_unit(unit: str) -> str:
    """One name for a unit however it is written: "€" and "EUR", "hrs" and "hours"."""

    return _CODES.get(unit) or _measure(unit) or unit


@dataclass(frozen=True)
class Amount:
    digits: str
    negative: bool
    unit: str
    # The power of ten its "k", "m" or "bn" stands for.
    scale: int = 0


def parse_amount(text: str) -> Amount | None:
    """A cell's number, still in its own notation, and the sign beside it; None for text.
    "(1,200)" is an accountant's -1,200."""

    if not any(char.isdigit() for char in text) or _IDENTIFIER_RE.match(text):
        return None
    units = _UNIT_RE.findall(text)
    if len(units) > 1:
        return None
    unit, scale = units[0].rstrip(".") if units else "", 0
    unitless = _UNIT_RE.sub(" ", text).strip()
    word = _LAST_WORD_RE.search(unitless)
    if word and not _EXPONENT_RE.fullmatch(unitless):
        said = word.group(1)
        money = bool(unit) and unit != "%" and _measure(unit) is None
        if found := (_MONEY_SCALES if money else {} if unit else SCALES).get(said.casefold()):
            scale = found
        elif not unit and _measure(said):
            unit = said
        else:
            return None
        unitless = unitless[: word.start()]
    if _NOT_THOUSANDS_RE.search(unitless):
        return None
    bare = _SPACES_RE.sub("", unitless).replace("\u2212", "-")
    negative = False
    if bare.startswith("(") and bare.endswith(")"):
        bare, negative = bare[1:-1], True
    if bare[:1] in "+-" and bare[1:2] not in ("+", "-"):
        negative, bare = negative != (bare[0] == "-"), bare[1:]
    elif bare.endswith("-"):
        negative, bare = not negative, bare[:-1]
    if not any(pattern.fullmatch(bare) for pattern in (_POINT_RE, _COMMA_RE, _EXPONENT_RE)):
        return None
    return Amount(bare, negative, unit, scale)


# "$" with its country before it, and words that make a number a rough one.
_COUNTRY_RE = re.compile(r"^(?:US|CA|AU|NZ|HK|SG|A|C|R)(?=\s?\$)")
_ROUGHLY_RE = re.compile(
    r"^(?:approx(?:imately)?|ca|circa|about|around|roughly|nearly|almost|over|under|up\s+to"
    r"|more\s+than|less\s+than|at\s+(?:least|most)|etwa|rund|env(?:iron)?)\b\.?",
    re.IGNORECASE,
)


def _holds_a_number(cell: str) -> bool:
    """Whether a cell that couldn't be read is a number (or a date) all the same: "12-15",
    "~7", "10p", "ca. 500", but not "see note 3" or "INV-100"."""

    if _IDENTIFIER_RE.match(cell):
        return False
    rest = _UNIT_RE.sub(" ", _COUNTRY_RE.sub("", cell))
    rest = _ROUGHLY_RE.sub("", re.sub(r"^[\W_]+", "", rest))
    return re.match(r"[\W_]*\d", rest) is not None


def _refuse_unread(cells: Sequence[str], column: str, what: str) -> None:
    """No figure without them: 500 and a "1,5,00" added up to 500, "exact"."""

    unread = list(dict.fromkeys(cell for cell in cells if _holds_a_number(cell)))
    if unread:
        shown = ", ".join(f"'{cell[:_SAMPLE_CHARS]}'" for cell in unread[:3])
        more = f" and {len(unread) - 3} more" if len(unread) > 3 else ""
        raise TableQueryError(f"'{column}' has cells that can't be read as {what}: {shown}{more}.")


def _with_a_digit(cells: Sequence[str]) -> list[str]:
    return [cell for cell in cells if any(char.isdigit() for char in cell)]


def _surely(amounts: Sequence[Amount]) -> tuple[bool, bool]:
    """Whether some amount can only have a decimal comma, and some only a point."""

    return (
        any(_SURELY_COMMA_RE.search(amount.digits) for amount in amounts),
        any(_SURELY_POINT_RE.search(amount.digits) for amount in amounts),
    )


def _decimal_comma(amounts: Sequence[Amount], column: str, table: Table) -> bool:
    """Whether a column writes its decimals with a comma: "1.234" alone doesn't say, and
    then the rest of the file does."""

    comma, point = _surely(amounts)
    if comma and point:
        raise TableQueryError(
            f"The numbers in '{column}' are written in two ways (1,234.5 and 1.234,5), so "
            "they can't be added up safely."
        )
    if comma or point:
        return comma
    # A tab says neither how numbers are written; semicolons go with decimal commas, but
    # also stand where "65,829" has its thousands comma: read as 65.829, a sum was a
    # thousandth of the real one.
    unclear = "."
    if table.separator == ";":
        unclear = "" if _votes(table) else ","
    elif table.decimal_comma is not None:
        unclear = ""
    if unclear and any(
        unclear in amount.digits and _ONE_GROUP_RE.fullmatch(amount.digits) for amount in amounts
    ):
        raise TableQueryError(
            f"'{column}' has numbers like 1{unclear}234, and nothing in the file says whether "
            "that is a thousand or a decimal."
        )
    return bool(table.decimal_comma)


def _writes_decimal_comma(table: Table) -> bool | None:
    """How a text file writes its numbers: as most of its columns surely do (one may hold
    versions, "2.0"), else as its separator says: a program that writes decimal commas
    puts semicolons between the cells. None when a tab says neither."""

    votes = _votes(table)
    if votes:
        return votes > 0
    return {";": True, ",": False}.get(table.separator)


def _votes(table: Table) -> int:
    """How many more columns surely write a decimal comma than a decimal point."""

    votes = 0
    for index in range(len(_column_names(table))):
        cells = (_cell(row, index) for _, row in table.rows)
        comma, point = _surely([a for cell in cells if cell and (a := parse_amount(cell))])
        votes += comma - point
    return votes


# A spreadsheet keeps fifteen digits; past them is the float's noise (0.30000000000000004).
_KEPT_DIGITS = 15


def _value(amount: Amount, comma: bool) -> Decimal | None:
    digits = amount.digits
    digits = digits.replace(".", "").replace(",", ".") if comma else digits.replace(",", "")
    try:
        value = Decimal(digits)
    except InvalidOperation:
        return None
    if "." in digits and len(value.as_tuple().digits) > _KEPT_DIGITS:
        with localcontext() as context:
            context.prec = _KEPT_DIGITS
            value = +value
    if amount.scale:
        value = value.scaleb(amount.scale)
    return -value if amount.negative else value


_ONE_GROUP_RE = re.compile(r"[1-9]\d{0,2}[.,]\d{3}")


def _asked_number(given: Amount, amounts: Sequence[Amount], comma: bool) -> Decimal | None:
    """A number of the request, which whoever asks writes their own way: "more than
    30,000" of a column that writes "44.382,24" is thirty thousand, not thirty. Read as the
    column's when it can be either and the column has three decimals somewhere."""

    if _ONE_GROUP_RE.fullmatch(given.digits):
        mark = "," if comma else "."
        if not any(re.search(rf"\{mark}\d{{3}}$", amount.digits) for amount in amounts):
            digits = re.sub(r"[.,]", "", given.digits)
            return _value(replace(given, digits=digits), False)
    plain = _SURELY_POINT_RE.search(given.digits) is not None
    pointless = _SURELY_COMMA_RE.search(given.digits) is not None
    return _value(given, pointless or (comma and not plain))


_CODES = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR"}


def _alike(unit: str, other: str) -> bool:
    """Whether two amounts can be compared: "€" is "EUR", and a bare number any."""

    return not unit or not other or _same_unit(unit) == _same_unit(other)


def _unit_of(amounts: Sequence[Amount], column: str) -> str:
    """The one unit of a column's amounts, as first written. An amount without a sign
    among euros is taken for euros; a plain 0.25 among percentages isn't one of them."""

    first: dict[str, str] = {}
    for amount in amounts:
        same = _same_unit(amount.unit)
        # "1 hour" and "2 hours" are three hours.
        if same not in first or (_measure(same) and len(amount.unit) > len(first[same])):
            first[same] = amount.unit
    units = set(first.values())
    named = units - {""}
    if len(named) > 1 or (named == {"%"} and "" in units):
        shown = ", ".join(sorted(unit or "no sign" for unit in units))
        raise TableQueryError(
            f"'{column}' mixes units ({shown}) in the rows asked about: filter it to one."
        )
    return next(iter(named), "")


def _written(value: Decimal, unit: str) -> str:
    """``value`` with thousands separated and its unit where the sheet puts it."""

    if unit == _DATE_UNIT:
        at = datetime.datetime.min + int(value) * _SECOND
        if at.time() == datetime.time():
            return at.date().isoformat()
        return at.isoformat(" ").removesuffix(":00")
    text = f"{value:,f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
        whole, _, decimals = text.partition(".")
        if unit and unit != "%" and not _measure(unit) and len(decimals) == 1:
            text = f"{whole}.{decimals}0"
    if text in ("-0", ""):
        text = "0"
    if unit == "%":
        return f"{text}%"
    sign, digits = ("-", text[1:]) if text.startswith("-") else ("", text)
    if not unit:
        return text
    before = len(unit) == 1 and not _measure(unit)
    return f"{sign}{unit}{digits}" if before else f"{text} {unit}"


# --- The calculation -------------------------------------------------------------------

_TOTAL_ROW_RE = re.compile(
    r"(?:(?:grand|overall|sub)[\s-]*)?totals?(?:\s+\d{4})?\s*:?|sub-?totals?\b.*|sums?\s*:?"
    r"|gesamt(?:summe)?\s*:?|summe\s*:?|totale?\s*:?|total\s+g[ée]n[ée]ral\s*:?",
    re.IGNORECASE,
)


# Under a table: "Source: ministry of labour", "* provisional".
_FOOTNOTE_RE = re.compile(
    r"(?:sources?|notes?|quellen?|hinweise?|generated|exported)\b.*|[*\u2020\u00b9].+",
    re.IGNORECASE,
)


def _without_footnotes(
    rows: Sequence[tuple[int, Sequence[str]]],
) -> list[tuple[int, Sequence[str]]]:
    kept = list(rows)
    while kept:
        filled = [cell for each in kept[-1][1] if (cell := _plain(each))]
        if len(filled) != 1 or not _FOOTNOTE_RE.fullmatch(filled[0]):
            break
        kept.pop()
    return kept


# Excel's own subtotals and a pivot table's: "North Total", "Total North".
_BEFORE_TOTAL_RE = re.compile(r"(.+?)\s+(?:sub)?total", re.IGNORECASE)
_AFTER_TOTAL_RE = re.compile(r"(?:sub)?total\s+(.+)", re.IGNORECASE)


def _totalled(label: str) -> list[str]:
    """What a label could be the total of: "North" for "North Total" and "Total North"."""

    found = (each.fullmatch(label) for each in (_BEFORE_TOTAL_RE, _AFTER_TOTAL_RE))
    return [match[1].casefold() for match in found if match]


# A word like "Total" that is one of a column's own values ("Partial", "Total") isn't
# checked against the rows above it for ever.
_MAX_FAILED_TOTALS = 20


def _total_rows(rows: Sequence[tuple[int, Sequence[str]]]) -> set[int]:
    """The numbers of the rows that are totals of others: one named after a value above it
    in the same column ("North Total" under North; "Total Energies" is a company), one
    labelled "Total" that ends the table or adds up rows above it (elsewhere the word can
    be a value: "Partial", "Total"), a first row "Total" that adds up the rows under it
    (exported reports), and a last row with only sums. Where most rows with
    the word add nothing up, one that does is chance, unless it is the last. The rows
    that say an average or the like are theirs too (``_statistic_rows``)."""

    if _opens_with_total(rows):
        return {rows[0][0]} | _total_rows(rows[1:])
    found = _statistic_rows(rows)
    if found:
        return found | _total_rows([each for each in rows if each[0] not in found])
    seen: list[set[str]] = [set() for _ in range(max((len(row) for _, row in rows), default=0))]
    ending = _ending_totals(rows)
    # By column: rows with "Total" there that add up, and how many don't.
    summing: dict[int, list[int]] = {}
    failed: Counter[int] = Counter()
    tried = 0
    for index, (number, row) in enumerate(rows):
        first = True
        for at, each in enumerate(row):
            cell = _plain(each)
            if not cell:
                continue
            if parse_amount(cell) is not None:
                break
            if any(name in seen[at] for name in _totalled(cell)) or (first and index in ending):
                found.add(number)
                break
            if _TOTAL_ROW_RE.fullmatch(cell):
                ends = index == len(rows) - 1
                if (ends or tried < _MAX_FAILED_TOTALS) and _sums_group(rows, index, at, found):
                    found.add(number)
                    if not ends:
                        summing.setdefault(at, []).append(number)
                    break
                tried += 1
                failed[at] += 1
            seen[at].add(cell.casefold())
            first = False
    for at, numbers in summing.items():
        if failed[at] > len(numbers):
            found.difference_update(numbers)
    left = [(number, row) for number, row in rows if number not in found]
    if len(left) >= 3 and not _cell(left[-1][1], 0) and all(_cell(row, 0) for _, row in left[:-1]):
        *others, (number, last) = left
        filled = [at for at in range(len(last)) if _cell(last, at)]
        if filled and all(_adds_up([row for _, row in others], last, at) for at in filled):
            found.add(number)
    return found


def sums_up(label: str) -> bool:
    """Whether a cell names a total or another statistic, not a value of its column."""

    return _TOTAL_ROW_RE.fullmatch(label) is not None or bool(_statistic_label([label]))


def _row_label(row: Sequence[str]) -> str:
    return next((cell.casefold() for each in row if (cell := _plain(each))), "")


# What a row under a table says about the rows above it, other than their total.
_STATISTICS: dict[str, Callable[[Sequence[Decimal]], Decimal]] = {
    "average": lambda values: sum(values, Decimal(0)) / len(values),
    "median": statistics.median,
    "maximum": max,
    "minimum": min,
    "count": lambda values: Decimal(len(values)),
}
_STATISTIC_LABELS = {
    **dict.fromkeys(
        ("average", "avg", "avg.", "mean", "durchschnitt", "mittelwert", "moyenne", "promedio"),
        "average",
    ),
    "median": "median",
    **dict.fromkeys(("maximum", "max", "max."), "maximum"),
    **dict.fromkeys(("minimum", "min", "min."), "minimum"),
    "count": "count",
}


# Names as well: one of these alone under a list of people is a person.
_ALSO_NAMES = frozenset(("max", "max.", "min", "min."))


# More labelled rows in a row than a table is summed up with are the table's own.
_MAX_ENDING = 12


def _statistic_label(row: Sequence[str]) -> str:
    """The row's label when it names a statistic, else ""."""

    label = _row_label(row).rstrip(" :")
    return label if label in _STATISTIC_LABELS else ""


def _statistic_rows(rows: Sequence[tuple[int, Sequence[str]]]) -> set[int]:
    """The numbers of the rows a table ends with that say its average, median, largest,
    smallest or count, among any totals: added up with the rest, an "Average" of 7 under
    5, 7 and 9 made their sum 28. Every figure in the row has to be right, and a total
    beside it mustn't count the row in: "Average" can be a rating, Max a person."""

    start = len(rows)
    while start and (
        _statistic_label(rows[start - 1][1])
        or _TOTAL_ROW_RE.fullmatch(_row_label(rows[start - 1][1]))
    ):
        start -= 1
        if len(rows) - start > _MAX_ENDING:
            return set()  # a metrics export: "Max", "Min", ... name its data
    # The last person listed may be a Max, above the rows that do sum the table up: the
    # ending is the longest one whose every statistic is right for the rows above it.
    for at in range(start, len(rows)):
        said = [(label, row) for _, row in rows[at:] if (label := _statistic_label(row))]
        over = [row for _, row in rows[:at]]
        if said and all(
            _says(over, row, _STATISTICS[_STATISTIC_LABELS[label]]) for label, row in said
        ):
            start = at
            break
    above = [row for _, row in rows[:start]]
    ending = rows[start:]
    totals = [row for _, row in ending if not _statistic_label(row)]
    labels = [label for _, row in ending if (label := _statistic_label(row))]
    # A table is summed up by one "Max". Two are people: the first was left out of the
    # list when its figure was the largest so far.
    if len(above) < 2 or len(set(labels)) < len(labels):
        return set()

    def totalled(values: Sequence[Sequence[str]]) -> bool:
        return any(_adds_up(values, total, at) for total in totals for at in range(len(total)))

    without = totalled(above)
    found: set[int] = set()
    for number, row in ending:
        label = _statistic_label(row)
        if not label or not _says(above, row, _STATISTICS[_STATISTIC_LABELS[label]]):
            continue
        if not without:
            alone = len(ending) - len(totals) == 1
            if totalled([*above, row]) or (alone and (label in _ALSO_NAMES or len(above) < 3)):
                continue
        found.add(number)
    return found


def _says(
    rows: Sequence[Sequence[str]],
    said: Sequence[str],
    statistic: Callable[[Sequence[Decimal]], Decimal],
) -> bool:
    """Whether every number of ``said`` is ``statistic`` of its column in ``rows``, rounded
    to the decimals it is written with; read either way."""

    figures = {at: shown for at in range(len(said)) if (shown := parse_amount(_cell(said, at)))}

    def right(at: int, shown: Amount) -> bool:
        amounts = [amount for row in rows if (amount := parse_amount(_cell(row, at)))]
        for comma in (False, True):
            figure = _value(shown, comma)
            values = [each for a in amounts if (each := _value(a, comma)) is not None]
            if figure is None or not values:
                continue
            exponent = int(figure.as_tuple().exponent)
            place = Decimal(1).scaleb(exponent if shown.scale else min(exponent, 0))
            with localcontext() as context:
                context.prec = 60
                exact = statistic(values)
                if figure in (
                    exact.quantize(place, ROUND_HALF_UP),
                    exact.quantize(place, ROUND_HALF_EVEN),
                ):
                    return True
        return False

    return bool(figures) and all(right(at, shown) for at, shown in figures.items())


def _ending_totals(rows: Sequence[tuple[int, Sequence[str]]]) -> set[int]:
    """The positions of the total rows a table ends with ("Subtotal",
    "Total"), when each label is there once: several "Total" rows are a value's."""

    ending: set[int] = set()
    for index in range(len(rows) - 1, -1, -1):
        if not _TOTAL_ROW_RE.fullmatch(_row_label(rows[index][1])):
            break
        ending.add(index)
    times = Counter(_row_label(row) for _, row in rows)
    ending = {index for index in ending if times[_row_label(rows[index][1])] == 1}
    if len(ending) > 1:
        # The last one says what the others are: rows it counts in are values.
        *before, (_, last) = rows
        others = [row for index, (_, row) in enumerate(before) if index not in ending]
        figures = [at for at in range(len(last)) if parse_amount(_cell(last, at))]
        if any(_adds_up([row for _, row in before], last, at) for at in figures) and not any(
            _adds_up(others, last, at) for at in figures
        ):
            return {len(rows) - 1}
    return ending


def _opens_with_total(rows: Sequence[tuple[int, Sequence[str]]]) -> bool:
    """Whether the first row is the total of those under it, less any the table ends with."""

    if len(rows) < 3 or not _TOTAL_ROW_RE.fullmatch(_row_label(rows[0][1])):
        return False
    under = [row for _, row in rows[1:]]
    while len(under) > 2 and sums_up(_row_label(under[-1])):
        under.pop()
    total = rows[0][1]
    return any(_adds_up(under, total, at) for at in range(len(total)))


def _sums_group(
    rows: Sequence[tuple[int, Sequence[str]]], index: int, at: int, totals: set[int]
) -> bool:
    """Whether a figure of row ``index`` is the sum of the rows just above that share its
    cells before column ``at``: those since the last total, or all of them."""

    row = rows[index][1]
    since: list[Sequence[str]] | None = None
    group: list[Sequence[str]] = []
    figures = [each for each in range(at + 1, len(row)) if parse_amount(_cell(row, each))]
    for position in range(index - 1, -1, -1):
        number, above = rows[position]
        if any(_cell(row, each) not in ("", _cell(above, each)) for each in range(at)):
            break
        if number not in totals:
            group.append(above)
        elif since is None:
            since = list(group)
            if any(_adds_up(since, row, each) for each in figures):
                return True
    return any(_adds_up(group, row, each) for each in figures)


def _adds_up(rows: Sequence[Sequence[str]], total: Sequence[str], at: int) -> bool:
    """Whether column ``at`` of ``total`` is the sum of ``rows``', read either way."""

    amounts = [parse_amount(_cell(row, at)) for row in (*rows, total)]
    for comma in (False, True):
        *values, said = [_value(amount, comma) if amount else None for amount in amounts]
        if said and sum((value for value in values if value), Decimal(0)) == said:
            return True
    return False


def calculate(
    query: TableQuery,
    filename: str,
    content: bytes,
    settings: AppSettings,
    *,
    max_groups: int = MAX_GROUPS,
) -> TableResult:
    """Work ``query`` out over ``filename``."""

    _check(query)
    parsed = read_tables(filename, content, settings)
    return calculate_over(query, filename, parsed, max_groups=max_groups)


def _check(query: TableQuery) -> None:
    if len(query.filters) > MAX_FILTERS:
        raise TableQueryError(f"At most {MAX_FILTERS} filters.")
    if query.column is None and query.operation != "count":
        raise TableQueryError(f"Name the column to take the {query.operation} of.")
    if query.group_by_period is not None and query.group_by is None:
        raise TableQueryError(f"Name the column of dates to group by {query.group_by_period}.")
    _check_places(query)
    if query.share_of is not None:
        if query.operation not in ("sum", "count"):
            raise TableQueryError("A share can be taken of a sum or a count.")
        if query.top is not None or query.bottom is not None or query.difference is not None:
            raise TableQueryError("A share can't be combined with top, bottom or difference.")
        if any(each not in query.filters for each in query.share_of):
            raise TableQueryError("share_of takes some of the filters: the whole's own.")
        if query.group_by is None and len(query.share_of) == len(query.filters):
            raise TableQueryError("A share needs a filter that the whole doesn't have.")
    if query.difference is not None:
        if query.group_by is None:
            raise TableQueryError("Name the column (group_by) the two values are in.")
        if query.operation == "range" or query.top is not None or query.bottom is not None:
            raise TableQueryError("A difference can't be combined with range, top or bottom.")


def _check_places(query: TableQuery) -> None:
    count = query.top if query.top is not None else query.bottom
    if count is None:
        if query.nth:
            raise TableQueryError("nth needs top or bottom, which say which place.")
        return
    if query.top is not None and query.bottom is not None:
        raise TableQueryError("Ask for the top or the bottom, not both.")
    if not 1 <= count <= PLACES_MAX:
        raise TableQueryError(f"At most {PLACES_MAX} places.")
    if query.group_by is not None:
        allowed = query.operation != "range"
    else:
        listed = "max" if query.top is not None else "min"
        allowed = query.operation in ((listed,) if query.nth else (listed, "sum", "average"))
    if not allowed:
        raise TableQueryError(
            f"The {'top' if query.top is not None else 'bottom'} rows can't be taken with "
            f"'{query.operation}'."
        )


def calculate_over(
    query: TableQuery, filename: str, parsed: ParsedTables, *, max_groups: int = MAX_GROUPS
) -> TableResult:
    """``calculate`` over tables read before (runs in the parse process, see
    ``tables_kept``)."""

    _check(query)
    tables, notes = parsed
    table = _table_for(query, tables, filename)
    names = _column_names(table)
    _refuse_two_tables(table)
    column = None if query.column is None else _position(query.column, names, table)
    group = None if query.group_by is None else _position(query.group_by, names, table)
    tests = [(_position(each.column, names, table), each) for each in query.filters]
    for index in (column, group, *(at for at, _ in tests)):
        if index is not None and index in table.unsaved_columns:
            raise TableQueryError(
                f"'{names[index]}' holds formulas without a saved value: open the file in a "
                "spreadsheet program and save it, then upload it again."
            )
    matches = [(_test_for(each, index, table), index) for index, each in tests]
    table_rows = _without_footnotes(table.rows) if len(names) > 1 else table.rows
    total_rows = _total_rows(table_rows)
    rows: list[tuple[int, Sequence[str]]] = []
    left_out: list[tuple[int, Sequence[str]]] = []
    unclear: list[str] = []
    for number, row in table_rows:
        if all(test.holds(_cell(row, index)) for test, index in matches):
            (left_out if number in total_rows else rows).append((number, row))
    own_rows = [row for number, row in table_rows if number not in total_rows]
    for at, (test, index) in enumerate(matches):
        if test.unclear is None:
            continue
        # The rows this condition decides on: the others let them through.
        others = [each for place, each in enumerate(matches) if place != at]
        cells = [
            _cell(row, index)
            for row in own_rows
            if all(other.holds(_cell(row, place)) for other, place in others)
        ]
        unclear += test.unclear(cells)
    asks_for_one = any(
        _TOTAL_ROW_RE.fullmatch(value := _plain(each.value))
        or _totalled(value)
        or _statistic_label([value])
        for each in query.filters
        if each.test in ("equals", "contains")
    )
    if asks_for_one and not rows:
        rows, left_out = left_out, []  # "Region is Grand Total": the total row itself

    read_moment: DateReader | None = None
    if column is not None and query.operation not in _COUNTS:
        held = [_cell(row, column) for row in own_rows]
        if query.operation in ("min", "max") and _holds_dates(held):
            read_moment = _date_reader(held, names[column])
        read: Callable[[str], object] = read_moment or parse_amount
        unread = [cell for _, row in rows if read(cell := _cell(row, column)) is None]
        _refuse_unread(unread, names[column], "dates" if read_moment else "numbers")
        unclear += _with_a_digit(unread)
    if read_moment is not None and column is not None:
        counted = _moments(rows, column, read_moment)
    else:
        counted = _values(query, rows, column, names, table)
    used = [(number, row, value) for (number, row), value in counted if value is not None]
    unit = "" if read_moment is None else _DATE_UNIT
    if query.operation not in _COUNTS and column is not None and read_moment is None:
        amounts = [a for _, row in rows if (a := parse_amount(_cell(row, column))) is not None]
        unit = _unit_of(amounts, names[column])
    groups: tuple[GroupResult, ...] = ()
    ranked: Ranked = []
    if group is not None:
        read_date: DateReader = _date
        if query.group_by_period is not None:
            dates = [_cell(row, group) for row in own_rows]
            read_date = _date_reader(dates, names[group])
            if not any(read_date(cell) for cell in dates):
                raise TableQueryError(
                    f"'{names[group]}' has {_NO_DATES} to group by {query.group_by_period}."
                )
            undated = [cell for _, row in rows if read_date(cell := _cell(row, group)) is None]
            _refuse_unread(undated, names[group], "dates")
            unclear += _with_a_digit(undated)
        ranked = _ranked(query, counted, group, names[group], max_groups, read_date)
        groups = tuple(
            GroupResult(label, _work_out(query.operation, values, unit), len(values))
            for label, values in ranked
        )
    left_unread = tuple(dict.fromkeys(cell[:_SAMPLE_CHARS] for cell in unclear))
    if left_unread:
        shown = ", ".join(f"'{cell}'" for cell in left_unread[:_HELD_BY])
        notes.append(f"Left out, as words with a number in them: {shown}.")
    values = [value for _, _, value in used]
    whole = TableResult(
        filename=filename,
        sheet=table.name,
        # The names as the sheet has them, whatever case they were asked in.
        query=TableQuery(
            operation=query.operation,
            column=None if column is None else names[column],
            sheet=table.name,
            filters=tuple(
                TableFilter(names[index], each.test, each.value) for index, each in tests
            ),
            group_by=None if group is None else names[group],
            group_by_period=query.group_by_period,
            top=query.top,
            bottom=query.bottom,
            nth=query.nth,
            share_of=None
            if query.share_of is None
            else tuple(
                replace(each, column=names[_position(each.column, names, table)])
                for each in query.share_of
            ),
            difference=query.difference,
        ),
        value=_work_out(query.operation, values, unit),
        rows_matched=len(rows),
        rows_skipped=len(rows) - len(used),
        total_rows=len(left_out),
        rows=row_ranges([number for number, _, _ in used]),
        page=table.page,
        groups=groups,
        held_by=_held_by(query, used, names),
        notes=tuple(notes),
        dates=read_moment is not None,
        unclear=left_unread,
        figure=_figure(query.operation, values),
        group_figures={
            label: figure
            for label, values in ranked
            if (figure := _figure(query.operation, values)) is not None
        },
        unit=unit,
        # "range": the two values it lies between.
        parts=(_written(max(values), unit), _written(min(values), unit))
        if query.operation == "range" and group is None and values
        else (),
        below_zero=any(value < 0 for value in values),
    )
    if query.share_of is not None:
        of = replace(query, filters=query.share_of, group_by=None, share_of=None)
        of = replace(of, group_by_period=None, sheet=table.name)
        return _share(whole, calculate_over(of, filename, parsed, max_groups=max_groups))
    if query.difference is not None:
        return _difference(whole, ranked)
    if query.top is None and query.bottom is None:
        return whole
    if group is not None:
        return _first_groups(whole, ranked)
    return _first_rows(whole, used, names)


Ranked = list[tuple[str, list[Decimal]]]


def _first_rows(
    whole: TableResult,
    used: Sequence[tuple[int, Sequence[str], Decimal]],
    names: Sequence[str],
) -> TableResult:
    """The ``top`` or ``bottom`` rows of ``whole``'s."""

    query, unit = whole.query, whole.unit
    count = query.top or query.bottom or 0
    ordered = sorted(used, key=lambda each: each[2], reverse=query.top is not None)
    taken = ordered[:count]
    if query.nth:
        if len(ordered) < count:
            have = "1 row has" if len(ordered) == 1 else f"{len(ordered)} rows have"
            raise TableQueryError(f"Only {have} a value to rank.")
        taken = taken[-1:]
    if not taken:
        return replace(whole, value=None)
    last = taken[-1][2]
    years = not unit and all(value in _YEARS for _, _, value in used)
    written = [str(int(value)) if years else _written(value, unit) for _, _, value in taken]
    if query.operation in ("min", "max"):
        value: str | None = "; ".join(written[:_LISTED_ROWS])
    else:
        value = _work_out(query.operation, [value for _, _, value in taken], unit)
    same = sum(1 for _, _, value in ordered if value == last)
    return replace(
        whole,
        value=value,
        parts=tuple(written[:_LISTED_ROWS]),
        held_by=tuple(_row_in_words(row, names) for _, row, _ in taken[:_LISTED_ROWS]),
        tied=same - sum(1 for _, _, value in taken if value == last),
    )


# Rows and groups of "the top 50" that are named.
_LISTED_ROWS = 50


def _first_groups(whole: TableResult, ranked: Ranked) -> TableResult:
    """The ``top`` or ``bottom`` groups of ``whole``'s, which are largest first."""

    query, unit = whole.query, whole.unit
    count = query.top or query.bottom or 0
    # Rows with nothing in the column are no group of their own here.
    named = [each for each in ranked if each[1] and each[0] not in (NO_DATE, _EMPTY)]
    ordered = named if query.top is not None else named[::-1]
    taken = ordered[:count]
    if query.nth:
        if len(ordered) < count:
            raise TableQueryError(f"'{query.group_by}' has only {len(ordered)} groups to rank.")
        taken = taken[-1:]
    groups = tuple(
        GroupResult(label, _work_out(query.operation, values, unit), len(values))
        for label, values in taken
    )
    if query.nth:
        value = groups[0].value
    elif query.operation in ("sum", "count"):
        together = [value for _, values in taken for value in values]
        value = _work_out(query.operation, together, unit)
    else:
        # Averages don't add up: each on its own.
        value = "; ".join(group.value or "" for group in groups[:_LISTED_ROWS]) or None
    last = _ranking(query.operation, taken[-1][1]) if taken else None
    same = sum(1 for _, values in ordered if _ranking(query.operation, values) == last)
    within = sum(1 for _, values in taken if _ranking(query.operation, values) == last)
    return replace(whole, value=value, groups=groups, tied=same - within)


def _share(part: TableResult, whole: TableResult) -> TableResult:
    """``part`` as a percentage of ``whole``, and each of its groups too."""

    of = whole.figure
    if part.below_zero or whole.below_zero:
        raise TableQueryError("A share can't be taken of amounts below zero.")
    if of is None or part.figure is None or of <= 0:
        raise TableQueryError("There is nothing to take a share of.")
    if part.unit and whole.unit and not _alike(part.unit, whole.unit):
        raise TableQueryError("The part and the whole have different units.")

    def percentage(value: Decimal) -> str:
        with localcontext() as context:
            context.prec = 60
            exact = value / of * 100
            # One row in 100,000 isn't 0%.
            places = 2 if not exact else max(2, 1 - exact.adjusted())
            return _written(round(exact, min(places, 10)), "%")

    shares = [
        replace(group, value=percentage(part.group_figures[group.group]), amount=group.value)
        for group in part.groups
        # Without a number there is no share.
        if group.value is not None
    ]
    return replace(
        part,
        value=percentage(part.figure),
        groups=tuple(shares),
        parts=(part.value or "0", whole.value or "0"),
        notes=tuple(dict.fromkeys((*part.notes, *whole.notes))),
        unclear=tuple(dict.fromkeys((*part.unclear, *whole.unclear))),
    )


def _difference(whole: TableResult, ranked: Ranked) -> TableResult:
    """How far the two groups asked about are apart."""

    query = whole.query
    assert query.difference is not None
    if whole.dates:
        raise TableQueryError("A difference between dates isn't worked out.")
    found: list[tuple[str, list[Decimal]]] = []
    for asked in query.difference:
        wanted = _plain(asked).casefold()
        named = [each for each in ranked if each[0].casefold() == wanted]
        if not named:
            there = ", ".join(f"'{label}'" for label, _ in ranked[:_SAMPLES])
            raise TableQueryError(f"'{query.group_by}' has no '{asked}' here. It has: {there}.")
        found.append(named[0])
    figures = [_figure(query.operation, values) for _, values in found]
    if found[0] == found[1] or None in figures:
        raise TableQueryError("There are no two figures to compare.")
    both = [value for _, values in found for value in values]
    apart = abs((figures[0] or Decimal(0)) - (figures[1] or Decimal(0)))
    if query.operation in ("average", "median"):
        apart = _rounded(apart, both)
    groups = [
        GroupResult(label, _work_out(query.operation, values, whole.unit), len(values))
        for label, values in found
    ]
    if (figures[1] or Decimal(0)) > (figures[0] or Decimal(0)):
        groups.reverse()
    return replace(
        whole,
        query=replace(query, difference=(found[0][0], found[1][0])),
        value=_written(apart, whole.unit),
        groups=tuple(groups),
    )


Counted = list[tuple[tuple[int, Sequence[str]], Decimal | None]]


def _values(
    query: TableQuery,
    rows: Sequence[tuple[int, Sequence[str]]],
    column: int | None,
    names: Sequence[str],
    table: Table,
) -> Counted:
    """Each row with what it adds: its number, for a count 1, and for a count of different
    values one number per value (as groups are told apart). None, as for an empty cell of
    those two: it is skipped."""

    if query.operation == "count":
        return [
            (row, Decimal(1) if column is None or _cell(row[1], column) else None) for row in rows
        ]
    assert column is not None
    if query.operation == "count_distinct":
        met: dict[str, Decimal] = {}
        cells = [_cell(row, column).casefold() for _, row in rows]
        return [
            (row, met.setdefault(cell, Decimal(len(met))) if cell else None)
            for row, cell in zip(rows, cells, strict=True)
        ]
    amounts = [parse_amount(_cell(row, column)) for _, row in rows]
    comma = _decimal_comma([amount for amount in amounts if amount], names[column], table)
    return [
        (row, None if amount is None else _value(amount, comma))
        for row, amount in zip(rows, amounts, strict=True)
    ]


# Dates are compared as their seconds, and written as dates again (``_written``).
_DATE_UNIT = "date"
_SECOND = datetime.timedelta(seconds=1)


def _holds_dates(cells: Sequence[str]) -> bool:
    return any(looks_like_a_date(cell) for cell in cells) and not any(
        parse_amount(cell) for cell in cells
    )


def _moments(
    rows: Sequence[tuple[int, Sequence[str]]], column: int, read_date: DateReader
) -> Counted:
    counted: Counted = []
    for row in rows:
        at = read_date(_cell(row[1], column))
        counted.append(
            (row, None if at is None else Decimal((at - datetime.datetime.min) // _SECOND))
        )
    return counted


# Whole numbers that are most likely years, when a column holds nothing else.
_YEARS = range(1900, 2101)


def _work_out(operation: Operation, values: Sequence[Decimal], unit: str) -> str | None:
    figure = _figure(operation, values)
    if figure is None:
        return None
    if operation in _COUNTS:
        return f"{int(figure):,}"
    if operation in ("min", "max") and not unit and all(each in _YEARS for each in values):
        return str(int(figure))  # The newest model year is 2024, not 2,024 or 2024.0.
    if operation in ("average", "median"):
        figure = _rounded(figure, values)
    return _written(figure, unit)


def _figure(operation: Operation, values: Sequence[Decimal]) -> Decimal | None:
    """The figure itself, unrounded; None when there is no value to take it of."""

    if operation == "count":
        return Decimal(len(values))
    if operation == "count_distinct":
        return Decimal(len(set(values)))
    if not values:
        return None
    with localcontext() as context:
        context.prec = 60
        if operation == "range":
            return max(values) - min(values)
        if operation in ("min", "max"):
            return min(values) if operation == "min" else max(values)
        if operation == "sum":
            return sum(values, Decimal(0))
        return _middle(operation, values)


def _rounded(average: Decimal, values: Sequence[Decimal]) -> Decimal:
    """No more decimals than are worth reading, and never fewer than the sheet has."""

    places = max(2, *(-int(value.as_tuple().exponent) for value in values))
    if average:
        # One fault in 1,000 rows is 0.001, not an "exact" 0.
        places = max(places, 1 - average.adjusted())
    with localcontext() as context:
        context.prec = 60
        return round(average, min(places, 10))


def _middle(operation: Operation, values: Sequence[Decimal]) -> Decimal:
    """The average or the median of ``values``."""

    if operation == "median":
        return statistics.median(values)
    return sum(values, Decimal(0)) / len(values)


NO_DATE = "(no date)"
_EMPTY = "(empty)"
_NO_DATES = "no dates written YYYY-MM-DD, 31/12/2026, 31.12.2026 or 3 March 2026"


def in_period(at: datetime.date, period: Period) -> str:
    """The month, quarter or year of a date: "2026-03", "2026-Q1", "2026"."""

    if period == "month":
        return f"{at.year:04d}-{at.month:02d}"
    if period == "quarter":
        return f"{at.year:04d}-Q{(at.month + 2) // 3}"
    return f"{at.year:04d}"


def _ranked(
    query: TableQuery,
    counted: Counted,
    group: int,
    name: str,
    max_groups: int,
    read_date: DateReader,
) -> Ranked:
    """Each group's name and values, the largest first."""

    shown: dict[str, str] = {}
    members: dict[str, list[Decimal]] = {}
    for (_, row), value in counted:
        label = _cell(row, group)
        if query.group_by_period is not None:
            # A row without a date is still a row of the sheet, and is shown as such.
            at = read_date(label)
            label = in_period(at, query.group_by_period) if at is not None else NO_DATE
        key = label.casefold()
        shown.setdefault(key, label or _EMPTY)
        members.setdefault(key, [])
        if value is not None:
            members[key].append(value)
    if len(members) > max_groups:
        raise TableQueryError(
            f"'{name}' has {len(members)} different values; at most {max_groups} groups."
        )
    # The largest first, whatever they are worked out as: "which region sold most".
    ranked = sorted(
        members.items(), key=lambda each: _ranking(query.operation, each[1]), reverse=True
    )
    return [(shown[key], values) for key, values in ranked]


def _ranking(operation: Operation, values: Sequence[Decimal]) -> tuple[bool, Decimal]:
    """Where a group comes among the others; one without numbers comes last."""

    if not values:
        return operation in _COUNTS, Decimal(0)
    if operation == "count_distinct":
        return True, Decimal(len(set(values)))
    if operation in ("min", "max"):
        return True, min(values) if operation == "min" else max(values)
    return True, _figure(operation, values) or Decimal(0)


_HELD_BY = 3
_ROW_CHARS = 300


def _held_by(
    query: TableQuery,
    used: Sequence[tuple[int, Sequence[str], Decimal]],
    names: Sequence[str],
) -> tuple[str, ...]:
    if query.operation not in ("min", "max") or query.group_by is not None or not used:
        return ()
    if query.top is not None or query.bottom is not None:
        return ()  # ``_first_rows`` names them.
    best = (min if query.operation == "min" else max)(value for _, _, value in used)
    rows = [row for _, row, value in used if value == best][:_HELD_BY]
    return tuple(_row_in_words(row, names) for row in rows)


def _row_in_words(row: Sequence[str], names: Sequence[str]) -> str:
    return "; ".join(
        f"{name}: {cell}" for index, name in enumerate(names) if (cell := _cell(row, index))
    )[:_ROW_CHARS]


def _table_for(query: TableQuery, tables: Sequence[Table], filename: str) -> Table:
    if query.sheet is not None:
        wanted = _plain(query.sheet)[:_NAME_CHARS].casefold()
        found = [table for table in tables if _plain(table.name).casefold() == wanted]
        # The sheet of that name, when its tables have names of their own.
        found = found or [table for table in tables if _plain(table.sheet).casefold() == wanted]
        if not found:
            raise TableQueryError(f"'{filename}' has no sheet '{query.sheet}': {_listed(tables)}.")
        if len(found) == 1:
            return found[0]
        fitting = _fitting(query, found)
        if len(fitting) != 1:
            raise TableQueryError(
                f"'{query.sheet}' holds {len(found)} tables: name one ({_listed(found)})."
            )
        return fitting[0]
    if len(tables) == 1:
        return tables[0]
    fitting = _fitting(query, tables)
    if len(fitting) != 1:
        raise TableQueryError(f"Name the sheet of '{filename}': {_listed(tables)}.")
    return fitting[0]


def _fitting(query: TableQuery, tables: Sequence[Table]) -> list[Table]:
    """The tables with every column the request names."""

    needed = [query.column, query.group_by, *(each.column for each in query.filters)]
    return [
        table
        for table in tables
        if all(
            _plain(name)[:_NAME_CHARS].casefold()
            in {each.casefold() for each in _column_names(table)}
            for name in needed
            if name is not None
        )
    ]


def _refuse_two_tables(table: Table) -> None:
    """No figure over a sheet that seems to hold a second table under a blank row:
    ("Region | Q1" over 10 and 12, "Product | Price" over 5) summed to 27, "exact". Notes, a
    source or a total there are no table."""

    apart = "Put each table on a sheet of its own."
    if table.unsure:
        raise TableQueryError(
            f"'{table.name}' was told from another table on its sheet only by a blank row, "
            f"so a figure may leave rows out. {apart}"
        )
    if table.is_list:
        return
    rows = [(0, table.header), *table.rows]

    def after_blank(at: int) -> bool:
        if table.after_blank is None:
            return rows[at][0] > rows[at - 1][0] + 1
        return rows[at][0] in table.after_blank

    for at in range(2, len(rows)):
        if not after_blank(at):
            continue
        below = rows[at : at + _LOOKED_AT]
        # Up to the next blank row.
        end = next((i for i in range(1, len(below)) if after_blank(at + i)), None)
        found = names_under(rows[: min(at, _LOOKED_AT)], below[:end], _is_value)
        if found is not None:
            number, names = below[found[0]]
            shown = ", ".join(f"'{cell[:_SAMPLE_CHARS]}'" for cell in names if cell.strip())
            raise TableQueryError(
                f"'{table.name}' seems to hold a second table from row {number} ({shown}), whose "
                f"numbers can't be told from the first one's. {apart}"
            )


_LOOKED_AT = 200


def _is_value(cell: str) -> bool:
    plain = _plain(cell)
    return parse_amount(plain) is not None or looks_like_a_date(plain)


def _listed(tables: Sequence[Table]) -> str:
    return "it has " + ", ".join(f"'{table.name}'" for table in tables[:20])


def _position(name: str, names: Sequence[str], table: Table) -> int:
    asked = _plain(name)[:_NAME_CHARS]
    for wanted, among in (
        (asked, list(names)),
        (asked.casefold(), [each.casefold() for each in names]),
    ):
        found = [index for index, each in enumerate(among) if each == wanted]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise TableQueryError(f"'{table.name}' has {len(found)} columns named '{name}'.")
    listed = ", ".join(f"'{each}'" for each in names[:40])
    raise TableQueryError(f"'{table.name}' has no column '{name}': it has {listed}.")


@dataclass(frozen=True)
class _Test:
    """A condition: whether a cell's text meets it, and, of the cells it decided on,
    those left out that may well meet it (it raises when they surely hold a value)."""

    holds: Callable[[str], bool]
    unclear: Callable[[Sequence[str]], list[str]] | None = None


def _test_for(each: TableFilter, index: int, table: Table) -> _Test:
    """``each`` as a test of a cell's text. Numbers compare as numbers, dates as dates,
    and anything else can only be equal or contained."""

    wanted = _plain(each.value)
    folded = wanted.casefold()
    if each.test == "contains":
        return _Test(lambda cell: folded in cell.casefold())
    cells = [cell for _, row in table.rows if (cell := _cell(row, index))]
    amounts = [amount for cell in cells if (amount := parse_amount(cell)) is not None]
    # The value is written by whoever asks: read as the column writes its numbers, or
    # plainly when it can only be plain ("12.5" asked of a column of "12,5").
    given = parse_amount(wanted)
    # "Is not n/a" compares no numbers, however the column writes them.
    comma = given is not None and _decimal_comma(amounts, each.column, table)
    limit: Decimal | None = None
    if given is not None:
        limit = _asked_number(given, amounts, comma)

    def number(cell: str) -> Decimal | None:
        amount = parse_amount(cell)
        # "More than USD 100" says nothing about a cell of EUR 150.
        if amount is None or given is None or not _alike(amount.unit, given.unit):
            return None
        return _value(amount, comma)

    as_written = any(folded == cell.casefold() for cell in cells)
    day: datetime.datetime | None = None
    read_date: DateReader = _date
    if looks_like_a_date(wanted):
        try:
            read_date = _date_reader(cells, each.column)
            # Asked the column's way, with the year first, or in one that needs no guess.
            day = read_date(wanted) or _date(wanted) or _date_reader([wanted], "")(wanted)
        except TableQueryError:
            # A cell written just so is found as text.
            if each.test not in ("equals", "not_equals") or not as_written:
                raise

    def as_asked(at: datetime.datetime) -> datetime.datetime:
        # Asked for a day, a cell with a time counts by its day.
        return at if ":" in wanted else at.replace(hour=0, minute=0, second=0, microsecond=0)

    if day is not None and not as_written and not any(read_date(cell) for cell in cells):
        raise TableQueryError(f"'{each.column}' has {_NO_DATES} to compare.")

    if each.test in ("equals", "not_equals"):
        same = each.test == "equals"

        def equal(cell: str) -> bool:
            if cell.casefold() == folded:
                return same
            if day is not None and (at := read_date(cell)) is not None:
                return (as_asked(at) == day) == same
            amount = parse_amount(cell)
            if amount is None or given is None or limit is None:
                return not same
            # "EUR 100" isn't "USD 100"; a bare 100 is either.
            alike = _alike(amount.unit, given.unit)
            return (alike and _value(amount, comma) == limit) == same

        return _Test(equal)

    compare: Callable[[Any, Any], bool] = {
        "greater": lambda a, b: a > b,
        "greater_or_equal": lambda a, b: a >= b,
        "less": lambda a, b: a < b,
        "less_or_equal": lambda a, b: a <= b,
    }[each.test]
    if day is not None:

        def undated(cells: Sequence[str]) -> list[str]:
            left = [cell for cell in cells if read_date(cell) is None]
            _refuse_unread(left, each.column, "dates")
            return _with_a_digit(left)

        return _Test(
            lambda cell: (at := read_date(cell)) is not None and compare(as_asked(at), day),
            undated,
        )
    if limit is None or given is None:
        raise TableQueryError(f"'{each.value}' is neither a number nor a date (YYYY-MM-DD).")
    if not any(_alike(amount.unit, given.unit) for amount in amounts):
        raise TableQueryError(f"'{each.column}' has no numbers to compare with {each.value}.")

    def uncounted(cells: Sequence[str]) -> list[str]:
        read = {cell: parse_amount(cell) for cell in cells}
        left = [cell for cell, amount in read.items() if amount is None]
        _refuse_unread(left, each.column, "numbers")
        found = [amount for amount in read.values() if amount is not None]
        # "Over 5" of 3 and 10 kg and 500 g. (Of dollars and euros it is the figures.)
        if any(_measure(amount.unit) for amount in (*found, given)):
            _unit_of([*found, given], each.column)
        return _with_a_digit(left)

    return _Test(
        lambda cell: (value := number(cell)) is not None and compare(value, limit), uncounted
    )


_TIME = r"(?:(?:,\s*|[T\s]\s*)(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([ap])\.?m\.?)?)?"
_YEAR_FIRST_RE = re.compile(rf"(\d{{4}})([-/.])(\d{{1,2}})\2(\d{{1,2}}){_TIME}", re.IGNORECASE)
_YEAR_LAST_RE = re.compile(rf"(\d{{1,2}})([-/.])(\d{{1,2}})\2(\d{{4}}){_TIME}", re.IGNORECASE)

# "3 March 2026", "3. März 2026", "03-Mar-26"; "March 3rd, 2026"; "2026-Mar-03".
_NAMED_DATE_RES = tuple(
    re.compile(pattern + _TIME, re.IGNORECASE)
    for pattern in (
        rf"(?P<d>\d{{1,2}})(?:st|nd|rd|th|er|º)?[\s./-]+(?:(?:of|de|di)\s+)?(?P<m>{MONTH_NAME})"
        r"[\s.,/-]+(?:(?:of|de|del|di)\s+)?(?P<y>\d{4}|\d{2})",
        rf"(?P<m>{MONTH_NAME})[\s./-]+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\s,/-]+(?P<y>\d{{4}})",
        rf"(?P<y>\d{{4}})[\s./-]+(?P<m>{MONTH_NAME})[\s./-]+(?P<d>\d{{1,2}})",
    )
)

_MIDNIGHT = (None, None, None, None)
DateReader = Callable[[str], "datetime.datetime | None"]


def looks_like_a_date(text: str) -> bool:
    return (
        _date(text) is not None
        or _YEAR_LAST_RE.fullmatch(text) is not None
        or _has_short_year(text)
    )


def _date(text: str) -> datetime.datetime | None:
    """A date that needs no guess: with its year first, or its month's name."""

    return _year_first(text) or _named_date(text)


def _named_parts(text: str) -> re.Match[str] | None:
    return next((f for pattern in _NAMED_DATE_RES if (f := pattern.fullmatch(text))), None)


def _named_date(text: str, years: Sequence[int] = ()) -> datetime.datetime | None:
    """A date with its month's name. One of two digits for a year ("03-Mar-26") is of the
    century that puts it within fifty years of every one of ``years``, if just one does."""

    found = _named_parts(text)
    if found is None:
        return None
    year = found["y"]
    if len(year) == 2:
        near = [
            each
            for each in (1900 + int(year), 2000 + int(year))
            if years and all(abs(each - other) < 50 for other in years)
        ]
        if len(near) != 1:
            return None
        year = str(near[0])
    return _moment(year, str(month_number(found["m"])), found["d"], found.groups()[-4:])


def _has_short_year(text: str) -> bool:
    found = _named_parts(text)
    return found is not None and len(found["y"]) == 2 and 1 <= int(found["d"]) <= 31


def _year_first(text: str) -> datetime.datetime | None:
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return datetime.datetime.fromisoformat(text).replace(tzinfo=None)
        except ValueError:
            pass
    found = _YEAR_FIRST_RE.fullmatch(text)
    return _moment(found[1], found[3], found[4], found.groups()[4:]) if found else None


def _moment(
    year: str, month: str, day: str, time: Sequence[str | None]
) -> datetime.datetime | None:
    hour, minute, second = (int(part or 0) for part in time[:3])
    half = (time[3] or "").lower()
    if half and not 1 <= hour <= 12:
        return None
    if half:
        hour = hour % 12 + 12 * (half == "p")
    try:
        return datetime.datetime(int(year), int(month), int(day), hour, minute, second)
    except ValueError:
        return None


def _date_reader(cells: Sequence[str], column: str) -> DateReader:
    """How a column writes its dates: 31/12/2026 says the day comes first, 12/31/2026 the
    month. Refused when no date says, or they are written in two ways; and when a year has
    two digits and no other date says of which century."""

    split = [found for cell in cells if (found := _YEAR_LAST_RE.fullmatch(cell))]
    years = {at.year for cell in cells if (at := _date(cell))} | {int(each[4]) for each in split}
    # The first and the last say what they all do.
    span = (min(years), max(years)) if years else ()
    for cell in cells:
        if _has_short_year(cell) and _named_date(cell, span) is None:
            raise TableQueryError(
                f"'{column}' has dates like {cell}, and nothing says of which century."
            )
    if not split:
        return lambda cell: _year_first(cell) or _named_date(cell, span)
    # 31/02/2026 is no day, and says nothing about the others.
    pairs = {
        (int(found[1]), int(found[3]))
        for found in split
        if _moment(found[4], found[3], found[1], _MIDNIGHT)
        or _moment(found[4], found[1], found[3], _MIDNIGHT)
    }
    day_first = any(one > 12 for one, _ in pairs)
    month_first = any(two > 12 for _, two in pairs)
    if (
        (day_first and month_first)
        or len({found[2] for found in split}) > 1
        or any(_year_first(cell) for cell in cells)
    ):
        raise TableQueryError(f"The dates in '{column}' are written in two ways.")
    if not day_first and not month_first and any(one != two for one, two in pairs):
        raise TableQueryError(
            f"'{column}' has dates like {split[0][0]}, and none says whether the day or the "
            "month comes first."
        )

    def read(cell: str) -> datetime.datetime | None:
        found = _YEAR_LAST_RE.fullmatch(cell)
        if found is None:
            return _named_date(cell, span)
        day, month = (found[3], found[1]) if month_first else (found[1], found[3])
        return _moment(found[4], month, day, found.groups()[4:])

    return read


_MAX_RANGES = 20


def row_ranges(numbers: Sequence[int]) -> str:
    """``[4, 5, 6, 9]`` as "4-6, 9" (the first _MAX_RANGES ranges)."""

    ranges: list[list[int]] = []
    for number in numbers:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    shown = [f"{a}" if a == b else f"{a}-{b}" for a, b in ranges[:_MAX_RANGES]]
    return ", ".join(shown) + (", …" if len(ranges) > _MAX_RANGES else "")


def describe_query(query: TableQuery) -> str:
    """``query`` in words: sum of "Q1" where "Region" is "North", for each "Month"."""

    said = _OPERATION_WORDS[query.operation]
    places = _places(query)
    if places and query.group_by is None:
        # "3rd highest value of", "sum of the 3 highest values of".
        values = f"{places} value{'' if query.nth or places[:2] == '1 ' else 's'}"
        said = values if query.operation in ("min", "max") else f"{said} of the {values}"
    if query.column is not None:
        joined = {"count": "with a value in", "count_distinct": "in"}.get(query.operation, "of")
        said += f' {joined} "{query.column}"'
    said += _where(query.filters)
    if query.share_of is not None:
        said = f"share of the {said}"
    if query.group_by is None:
        return said
    period = f"{query.group_by_period} of " if query.group_by_period else ""
    if query.difference is not None:
        one, other = query.difference
        return (
            f'difference between "{one}" and "{other}" ({period}"{query.group_by}") in the {said}'
        )
    if places:
        # "The 3 highest results (sum of ...)"
        results = "" if query.nth or places[:2] == "1 " else " results"
        said = f"{places}{results} ({said})" if results else f"{places} {said}"
        return f'{period}"{query.group_by}" with the {said}'
    return f'{said}, for each {period}"{query.group_by}"'


def _where(filters: Sequence[TableFilter]) -> str:
    return " where " * bool(filters) + " and ".join(
        f'"{each.column}" {_TEST_WORDS[each.test]} "{each.value}"' for each in filters
    )


def _places(query: TableQuery) -> str:
    """ "3rd highest", "3 lowest", or "" when every row or group is meant."""

    count = query.top if query.top is not None else query.bottom
    if count is None:
        return ""
    end = "highest" if query.top is not None else "lowest"
    if not query.nth:
        return f"{count} {end}"
    return end if count == 1 else f"{_nth(count)} {end}"


def _nth(count: int) -> str:
    ending = "th" if count % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(count % 10)
    return f"{count}{ending or 'th'}"


def _first_ones(result: TableResult) -> list[str]:
    """The result of ``top`` and ``bottom`` in words."""

    query, what = result.query, describe_query(result.query)
    ends = "highest first" if query.top is not None else "lowest first"
    if result.value is None and not result.groups:
        return [f"The {what} has no numbers."]
    if query.group_by is None:
        if query.nth:
            said = [f"The {what} is {result.value}.", f"It is in the row ({result.held_by[0]})."]
        elif query.operation in ("min", "max"):
            said = [f"The {what} are, {ends}: {'; '.join(result.parts)}."]
            said.append(f"Their rows: {' and '.join(f'({row})' for row in result.held_by)}.")
        else:
            said = [f"The {what} is {result.value}.", f"They are: {'; '.join(result.parts)}."]
        others = "other row" if result.tied == 1 else "other rows"
    else:
        listed = "; ".join(f"{group.group}: {group.value}" for group in result.groups)
        said = [f"The {what} is {listed}." if query.nth else f"The {what}, {ends}: {listed}."]
        if query.operation in ("sum", "count") and len(result.groups) > 1:
            said.append(f"Together: {result.value}.")
        others = "other" if result.tied == 1 else "others"
    if result.tied:
        last = "this one" if query.nth else "the last of them"
        verb = "has" if result.tied == 1 else "have"
        said.append(f"{result.tied} {others} {verb} the same value as {last}.")
    return said


def _share_in_words(result: TableResult) -> list[str]:
    query = result.query
    assert query.share_of is not None
    plain = replace(query, share_of=None, group_by=None, group_by_period=None)
    part, whole = result.parts
    of = f"all rows{_where(query.share_of)}"
    what = describe_query(plain)
    if not result.groups:
        return [f"The {what} is {part}, which is {result.value} of the {whole} of {of}."]
    shown = result.groups[:DESCRIBED_GROUPS]
    listed = "; ".join(f"{each.group}: {each.value} ({each.amount})" for each in shown)
    left = f"; and {len(result.groups) - len(shown)} more" * (len(result.groups) > len(shown))
    return [
        f'The share of each "{query.group_by}" in the {what}, largest first: {listed}{left}.',
        f"The whole is {whole}, of {of}.",
    ]


def _difference_in_words(result: TableResult) -> list[str]:
    query, (more, less) = result.query, result.groups
    plain = describe_query(replace(query, difference=None, group_by=None, group_by_period=None))
    return [
        f"The {plain} is {more.value} for {more.group} and {less.value} for {less.group}.",
        f"The difference is {result.value}.",
    ]


DESCRIBED_GROUPS = 50


def _range_in_words(result: TableResult) -> list[str]:
    most, least = result.parts
    plain = replace(result.query, operation="max")
    highest = describe_query(plain)
    lowest = describe_query(replace(plain, operation="min"))
    return [
        f"The {highest} is {most} and the {lowest} is {least}.",
        f"The difference is {result.value}.",
    ]


def _is_plain(query: TableQuery) -> bool:
    return query.share_of is None and query.difference is None and not _places(query)


def describe_result(result: TableResult) -> str:
    """The result in words, a plain statement first: put as "Calculated from every row:
    sum of ... = ...", llama3.1:8b set it aside and added up the rows it was shown."""

    what, value = describe_query(result.query), result.value
    if result.dates:
        date = "latest date" if result.query.operation == "max" else "earliest date"
        what = what.replace(_OPERATION_WORDS[result.query.operation], date, 1)
    said = [f"The {what} is {value}." if value else f"The {what} has no numbers."]
    if result.query.share_of is not None:
        said = _share_in_words(result)
    elif result.query.difference is not None:
        said = _difference_in_words(result)
    elif _places(result.query):
        said = _first_ones(result)
    elif result.query.operation == "range" and result.parts:
        said = _range_in_words(result)
    elif result.groups and result.query.group_by_period:
        said = _described_periods(what, result.groups)
    elif result.groups:
        shown = result.groups[:DESCRIBED_GROUPS]
        listed = [f"{group.group}: {group.value or 'no numbers'}" for group in shown]
        if len(result.groups) > len(shown):
            # "Which one has the lowest": the end of a long list is still said.
            last = result.groups[-1]
            listed.append(
                f"and {len(result.groups) - len(shown)} more, the smallest being "
                f"{last.group}: {last.value or 'no numbers'}"
            )
        order = "latest" if result.dates else "largest"
        said = [f"The {what}, {order} first: {'; '.join(listed)}."]
    plain = _is_plain(result.query)
    if plain and result.groups and value and result.query.operation in ("sum", "count"):
        # No average of all rows beside each product's: as "All together: 54.17",
        # llama3.1:8b, and once gpt-4o-mini, gave it for "the average price per product".
        said.append(f"The grand total is {value}.")
    if plain and result.groups and result.query.operation == "count_distinct":
        # No total: a customer of two regions is counted in both.
        said.append(f"There are {value} different values over all rows.")
    if plain and result.held_by:
        rows = " and the row ".join(f"({row})" for row in result.held_by)
        said.append(f"It is in the row {rows}.")
    counted = f"{result.rows_used} row{'' if result.rows_used == 1 else 's'} used"
    if result.rows_skipped:
        what_for = "value" if result.query.operation in _COUNTS else "number"
        counted += f", {result.rows_skipped} without a {what_for} skipped"
    if result.total_rows:
        counted += f"; {result.total_rows} total row{'s' * (result.total_rows > 1)} left out"
    if result.unclear:
        left = ", ".join(f'"{cell}"' for cell in result.unclear[:3])
        more = f" and {len(result.unclear) - 3} more" if len(result.unclear) > 3 else ""
        said.append(
            f'Calculated from the sheet "{result.sheet}" ({counted}), without the cells '
            f"that say {left}{more}: look at those rows too."
        )
        return " ".join(said)
    said.append(
        f'This is exact: calculated from every row of the sheet "{result.sheet}" ({counted}).'
    )
    return " ".join(said)


def _described_periods(what: str, groups: Sequence[GroupResult]) -> list[str]:
    """Months, quarters or years in their own order, and which was the largest: "revenue
    per month" is read as a course of time, "the best month" as one of them."""

    def shown(group: GroupResult) -> str:
        return f"{group.group}: {group.value or 'no numbers'}"

    ordered = sorted(groups, key=lambda group: (group.group == NO_DATE, group.group))
    listed = [shown(group) for group in ordered[-DESCRIBED_GROUPS:]]
    if len(ordered) > len(listed):
        listed.insert(0, f"{len(ordered) - len(listed)} earlier ones left out")
    said = [f"The {what}, in order: {'; '.join(listed)}."]
    # ``groups`` is largest first.
    ranked = [group for group in groups if group.value and group.group != NO_DATE]
    if len(ranked) > 1:
        said.append(f"The largest is {shown(ranked[0])}. The smallest is {shown(ranked[-1])}.")
    return said


def as_calculation(result: TableResult) -> Calculation:
    return Calculation(
        query=result.query,
        value=result.value,
        rows_used=result.rows_used,
        rows_skipped=result.rows_skipped,
        text=describe_result(result),
    )

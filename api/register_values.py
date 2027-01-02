"""A register's values compared as amounts, dates and text, for its filters and sorting.

Every value is what a model copied out of a document, each document writing it its own way,
so a comparison has three outcomes: yes, no, and "can't tell". Only a certain no may hide a
row: a register that dropped the documents it wasn't sure of would be worse than none.
"Can't tell" are values that aren't an amount or a date as they stand ("40,000 EUR per
year"), other currencies, and ones with two readings that disagree ("1.234", 03/04/2026).
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from api.extraction_types import fold_name
from api.figure_dates import _NAME, _NAMES
from api.named_rows import HYPHENS
from api.table_query import (
    _ONE_GROUP_RE,
    _SURELY_COMMA_RE,
    _SURELY_POINT_RE,
    Amount,
    _measure,
    _same_unit,
    _value,
    parse_amount,
)

Operator = Literal[">=", "<=", "=", "~", ">", "<"]

# What a filter may be written as: "value >= 40,000 EUR". A field's name has none of the
# operators' characters.
_FILTER_RE = re.compile(r"\s*([\w -]*\w)\s*(>=|<=|=|~|>|<)\s*(\S.*?)\s*", re.DOTALL)
MAX_FILTERS = 10
MAX_FILTER_CHARS = 300
# A value longer than this is a sentence, not an amount or a date.
_MAX_VALUE_CHARS = 80


class FilterError(ValueError):
    """The filter can't be used as written; the message says why."""


@dataclass(frozen=True)
class RegisterFilter:
    field: str
    operator: Operator
    value: str


@dataclass(frozen=True)
class Reading:
    """One way to read a value: from ``low`` to ``high`` (alike, but for a month or a
    year), with an amount's unit."""

    low: Decimal
    high: Decimal
    unit: str = ""


# --- Amounts -------------------------------------------------------------------------------

# Written with three decimals, so "1.234" of one is no thousand.
_THREE_DECIMALS = frozenset(("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"))


@dataclass(frozen=True)
class Notation:
    """How some values of a column are sure to write their decimals. Each document writes
    its own way: it settles only what the value itself leaves open."""

    comma: bool = False
    point: bool = False


def notation_of(texts: Sequence[str]) -> Notation:
    digits = [amount.digits for text in texts if (amount := _amount(text))]
    return Notation(
        any(_SURELY_COMMA_RE.search(each) for each in digits),
        any(_SURELY_POINT_RE.search(each) for each in digits),
    )


# "US$ 500": the country before the sign, which alone is read as US dollars.
_DOLLARS_RE = re.compile(r"(?<![A-Z])(US|CA|AU|NZ|HK|SG|A|C)\s?\$")
_DOLLARS = {"A": "AUD", "C": "CAD"}


def _amount(text: str) -> Amount | None:
    if len(text) > _MAX_VALUE_CHARS:
        return None
    named = _DOLLARS_RE.sub(lambda sign: f"{_DOLLARS.get(sign[1], sign[1] + 'D')} ", text)
    return parse_amount(named.strip())


def _decimal_commas(amount: Amount, notation: Notation) -> tuple[bool, ...]:
    """Whether its comma is a decimal one: one answer, or both when it can be either (the
    thousands reading first)."""

    digits = amount.digits
    if _SURELY_COMMA_RE.search(digits):
        return (True,)
    if _SURELY_POINT_RE.search(digits) or not _ONE_GROUP_RE.fullmatch(digits):
        return (False,)
    # "40,000" or "1.234": the comma parts thousands where it is no decimal comma, the
    # point where the comma is.
    thousands = "." in digits
    unit = _same_unit(amount.unit)
    money = bool(unit) and unit != "%" and not _measure(unit)
    if amount.scale or unit in _THREE_DECIMALS:
        sure = False
    elif money and digits.endswith("00"):
        sure = True
    elif thousands:
        sure = notation.comma and not notation.point
    else:
        sure = not notation.comma
    return (thousands,) if sure else (thousands, not thousands)


def amount_readings(text: str, notation: Notation) -> list[Reading]:
    amount = _amount(text)
    if amount is None:
        return []
    values = (_value(amount, comma) for comma in _decimal_commas(amount, notation))
    return [Reading(value, value, amount.unit) for value in values if value is not None]


# --- Dates ---------------------------------------------------------------------------------

_ORDINAL = r"(?:st|nd|rd|th|er|º|\.)?"
_OF = r"(?:(?:of|de|del|di)\s+)?"
_TIME = r"(?:[T\s,]+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[ap]\.?m\.?|Z|UTC)?)?"
_YEAR = r"((?:19|20)\d\d)"
_YEAR_FIRST_RE = re.compile(rf"{_YEAR}([-/.])(\d{{1,2}})(?:\2(\d{{1,2}}){_TIME})?", re.IGNORECASE)
_YEAR_LAST_RE = re.compile(
    rf"(?:(\d{{1,2}})\s?[./-]\s?)?(\d{{1,2}})\s?[./-]\s?{_YEAR}{_TIME}", re.IGNORECASE
)
_DAY_MONTH_RE = re.compile(
    rf"(?:(\d{{1,2}}){_ORDINAL}[\s-]*{_OF})?({_NAME})\.?[\s,-]*{_OF}{_YEAR}{_TIME}", re.IGNORECASE
)
_MONTH_DAY_RE = re.compile(
    rf"({_NAME})\.?\s+(\d{{1,2}}){_ORDINAL}[\s,]+{_YEAR}{_TIME}", re.IGNORECASE
)
_CJK_RE = re.compile(rf"{_YEAR}\s?[年년]\s?(\d{{1,2}})\s?[月월](?:\s?(\d{{1,2}})\s?[日일])?")
_WEEKDAY_RE = re.compile(
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+|"
    r"(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag),?\s+(?:den\s+)?",
    re.IGNORECASE,
)


def _period(year: str, month: int | None, day: str | None) -> Reading | None:
    try:
        first = datetime.date(int(year), month or 1, int(day) if day else 1)
    except ValueError:
        return None
    if day:
        last = first
    elif month:
        last = (first.replace(day=28) + datetime.timedelta(days=4)).replace(
            day=1
        ) - datetime.timedelta(days=1)
    else:
        last = datetime.date(int(year), 12, 31)
    return Reading(Decimal(first.toordinal()), Decimal(last.toordinal()))


def date_readings(text: str) -> list[Reading]:
    """What a value that is a date and nothing else can mean; none for "30 days after 1
    March 2026", or a day with no year."""

    text = _WEEKDAY_RE.sub("", " ".join(text.split()), count=1).strip(" .")
    if len(text) > _MAX_VALUE_CHARS:
        return []
    found: list[Reading | None] = []
    if match := _YEAR_FIRST_RE.fullmatch(text):
        found = [_period(match[1], int(match[3]), match[4])]
    elif match := _YEAR_LAST_RE.fullmatch(text):
        first, second, year = match.groups()
        # 03/04/2026 is the 3rd of April or the 4th of March: either.
        found = [_period(year, int(second), first)]
        if first and first != second:
            found.append(_period(year, int(first), second))
    elif match := _DAY_MONTH_RE.fullmatch(text):
        found = [_period(match[3], _NAMES[match[2].lower()], match[1])]
    elif match := _MONTH_DAY_RE.fullmatch(text):
        found = [_period(match[3], _NAMES[match[1].lower()], match[2])]
    elif match := _CJK_RE.fullmatch(text):
        found = [_period(match[1], int(match[2]), match[3])]
    elif re.fullmatch(_YEAR, text):
        found = [_period(text, None, None)]
    return [each for each in found if each is not None]


# --- Text ----------------------------------------------------------------------------------


def folded(text: str) -> str:
    """Compared without case, accents, or the kind of space, quote and hyphen."""

    plain = unicodedata.normalize("NFKD", text.translate(HYPHENS)).casefold()
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return " ".join(plain.translate(_QUOTES).split())


_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


# --- Filters -------------------------------------------------------------------------------


def named_field(name: str, fields: Sequence[str]) -> str | None:
    """The field meant by ``name``, as an extraction compares them ("start_date" is
    "Start date")."""

    return next((each for each in fields if fold_name(each) == fold_name(name)), None)


def parse_filter(text: str, fields: Sequence[str]) -> RegisterFilter:
    """``text`` ("value >= 40,000 EUR", "party ~ acme") as a filter on one of ``fields``."""

    match = _FILTER_RE.fullmatch(text) if len(text) <= MAX_FILTER_CHARS else None
    if match is None:
        raise FilterError(
            "A filter is a field, one of >= <= > < = ~ (contains), and a value: "
            "'value >= 40,000 EUR'."
        )
    name, operator, value = match.groups()
    field = named_field(name, fields)
    if field is None:
        raise FilterError(f"This register has no field '{name}'. It has: {', '.join(fields)}.")
    ordered = operator in (">=", "<=", ">", "<")
    if ordered and not (date_readings(value) or amount_readings(value, Notation())):
        raise FilterError(
            f"'{value}' is neither an amount (40,000 EUR) nor a date with its year (2026-03-01)."
        )
    return RegisterFilter(field, operator, value)  # type: ignore[arg-type]


def _at_least(value: Reading, wanted: Reading) -> bool | None:
    return True if value.low >= wanted.low else False if value.high < wanted.low else None


def _at_most(value: Reading, wanted: Reading) -> bool | None:
    return True if value.high <= wanted.high else False if value.low > wanted.high else None


def _not(outcome: bool | None) -> bool | None:
    return None if outcome is None else not outcome


def _equal(value: Reading, wanted: Reading) -> bool | None:
    if value.low >= wanted.low and value.high <= wanted.high:
        return True
    return False if value.high < wanted.low or value.low > wanted.high else None


_COMPARE: dict[str, Callable[[Reading, Reading], bool | None]] = {
    ">=": _at_least,
    "<=": _at_most,
    ">": lambda value, wanted: _not(_at_most(value, wanted)),
    "<": lambda value, wanted: _not(_at_least(value, wanted)),
    "=": _equal,
}


def _comparable(value: Reading, wanted: Reading) -> bool:
    # A filter without a unit asks about the number alone; one with a unit can't be held
    # against another, or against a value that names none.
    return not wanted.unit or _same_unit(value.unit) == _same_unit(wanted.unit)


def matches(text: str, wanted: RegisterFilter, notation: Notation) -> bool | None:
    """Whether a value fits a filter; None when it can't be told."""

    if wanted.operator == "~":
        return folded(wanted.value) in folded(text)
    if wanted.operator == "=" and folded(text) == folded(wanted.value):
        return True
    asked_dates = date_readings(wanted.value)
    asked_amounts = amount_readings(wanted.value, Notation())
    if not asked_dates and not asked_amounts:
        return False
    # A bare "2026" asked for is a year or a number: whichever the value is.
    pairs = [
        (value, asked)
        for values, wants in (
            (date_readings(text), asked_dates),
            (amount_readings(text, notation), asked_amounts),
        )
        for value in values
        for asked in wants
    ]
    compare = _COMPARE[wanted.operator]
    outcomes = {compare(*pair) if _comparable(*pair) else None for pair in pairs}
    return outcomes.pop() if len(outcomes) == 1 else None


# --- Sorting -------------------------------------------------------------------------------


def sort_keys(texts: Sequence[str | None]) -> list[tuple[str, Decimal, str] | None]:
    """Each value's place in its column, by what most of its values are: dates, amounts
    (each currency on its own) or text. None: no value, or one that is not what the others
    are; those go last whichever way the column is sorted."""

    given = [text for text in texts if text]
    notation = notation_of(given)
    dates = {text: read[0] for text in given if (read := date_readings(text))}
    amounts = {text: read[0] for text in given if (read := amount_readings(text, notation))}
    kind = max((dates, amounts), key=lambda each: sum(text in each for text in given))
    if sum(text in kind for text in given) * 2 < len(given):
        return [("", Decimal(0), folded(text)) if text else None for text in texts]
    return [
        None
        if text is None or text not in kind
        else (_same_unit(kind[text].unit), kind[text].low, folded(text))
        for text in texts
    ]

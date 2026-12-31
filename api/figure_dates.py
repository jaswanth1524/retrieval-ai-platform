"""The dates a text names, in the languages answers come in: which month stands beside
which day and which year, so "5 March" isn't taken for "5 April"."""

from __future__ import annotations

import re
from collections.abc import Set

from api.number_scales import SCALES

MONTHS = (
    *("January", "February", "March", "April", "May", "June", "July"),
    *("August", "September", "October", "November", "December"),
)
# English, German, French, Spanish, Portuguese, Italian, Dutch, Swedish and Russian; a
# month in any other language is no month here, and nothing is compared with it.
_NAMES = {
    name: number
    for number, names in enumerate(
        (
            "january jan januar jänner janvier janv enero ene janeiro gennaio januari "
            "январь января январе",
            "february feb februar février fevrier févr febrero fevereiro febbraio februari "
            "февраль февраля феврале",
            "march mar märz mär mars marzo março maart март марта марте",
            "april apr avril avr abril abr aprile апрель апреля апреле",
            "may mai mayo maio maggio mei maj май мая мае",
            "june jun juni juin junio junho giugno июнь июня июне",
            "july jul juli juillet juil julio julho luglio июль июля июле",
            "august aug août aout agosto augustus augusti август августа августе",
            "september sep sept septembre septiembre setembro settembre сентябрь сентября сентябре",
            "october oct oktober okt octobre octubre outubro ottobre октябрь октября октябре",
            "november nov novembre noviembre novembro ноябрь ноября ноябре",
            "december dec dezember dez décembre decembre déc diciembre dic dezembro dicembre "
            "декабрь декабря декабре",
        ),
        start=1,
    )
    for name in names.split()
}
_NAME = rf"(?<!\w)(?:{'|'.join(sorted(_NAMES, key=len, reverse=True))})(?!\w)"
_NAME_RE = re.compile(_NAME, re.IGNORECASE)
# The same for a spreadsheet's dates (``table_query``).
MONTH_NAME = _NAME


def month_number(name: str) -> int:
    """3 for "March", "mars" and "Mar"."""

    return _NAMES[name.lower()]


_DAY = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th|er|º|\.)?"
_JOINS = (
    r"\s*(?:[-–—,&/]|\b(?:to|and|or|until|bis|und|oder|au|et|ou|al|a|y|e|o|en|tot|och|по|и)\b)\s*"
)
# "3–5 March", "the 5th of March", "5. März", "5 de marzo": the days before a month.
_DAYS_BEFORE_RE = re.compile(
    rf"(?<![\w.,:/-])({_DAY}(?:{_JOINS}{_DAY}){{0,5}})\s+(?:(?:of|de|di)\s+)?$", re.IGNORECASE
)
# "March 5th", "March 3–5": those after it, not a year, a time, a decimal, an amount ("in
# March 5 million") or the day of another month ("March, 28 May").
_NOT_A_DAY = rf"\w|[:.,/-]\d|\s*(?:%|(?:{'|'.join(SCALES)})\b)|\s+(?:of\s+|de\s+)?{_NAME}"
_DAYS_AFTER_RE = re.compile(
    rf"\.?\s+({_DAY}(?:{_JOINS}{_DAY}){{0,5}})(?!{_NOT_A_DAY})", re.IGNORECASE
)
_YEAR_AFTER_RE = re.compile(r"[.,]?\s*(?:(?:of|de|del|di)\s+)?((?:19|20)\d\d)(?!\w)", re.IGNORECASE)
# "2026-03-05", "2026-03": the month is the middle one.
_ISO_RE = re.compile(
    r"(?<![\w-])((?:19|20)\d\d)-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?(?![\d-])"
)
# "05/03/2026", "5.3.2026", "03/2026": either may be the month.
_NUMERIC_RE = re.compile(r"(?<![\w./-])(?:(\d{1,2})[./-])?(\d{1,2})[./-]((?:19|20)\d\d)(?!\w)")
# How far before a month its days may stand: "1st, 5th, 12th, 19th and 26th of ".
_BEFORE_MAX_CHARS = 40


def dates_claimed(text: str) -> set[str]:
    """What ``text`` says of a month: "5 March" for a day of it, "March 2026" for a month
    of a year alone."""

    found: set[str] = set()
    for month, days, year in _dates(text):
        if days:
            # The one beside the month: "rooms 3 and 5 March" names one date.
            found.add(f"{days[0]} {month}")
        elif year:
            found.add(f"{month} {year}")
    return found


def dates_stated(text: str) -> set[str]:
    """What ``text`` may be cited for: every reading of its dates, and "March" for a month
    with no year beside it, which may be of any year."""

    found: set[str] = set()
    for month, days, year in _dates(text):
        found.update(f"{day} {month}" for day in days)
        found.add(f"{month} {year}" if year else month)
    for numeric in _NUMERIC_RE.finditer(text):
        first, second, year = numeric.groups()
        readings = ((first, second), (second, first)) if first else ((None, second),)
        for day, number in readings:
            if 1 <= int(number) <= 12:
                found.add(f"{MONTHS[int(number) - 1]} {year}")
                if day:
                    found.add(f"{int(day)} {MONTHS[int(number) - 1]}")
    return found


def _dates(text: str) -> list[tuple[str, list[str], str | None]]:
    """Each month named, with the days (the nearest first) and the year beside it."""

    found: list[tuple[str, list[str], str | None]] = []
    for name in _NAME_RE.finditer(text):
        start, end = name.span()
        before = _DAYS_BEFORE_RE.search(text[max(0, start - _BEFORE_MAX_CHARS) : start])
        after = _DAYS_AFTER_RE.match(text, end)
        days = re.findall(r"[1-9]\d?", before[1])[::-1] if before else []
        if after is not None:
            days += re.findall(r"[1-9]\d?", after[1])
        year = _YEAR_AFTER_RE.match(text, end) or (
            _YEAR_AFTER_RE.match(text, after.end()) if after is not None else None
        )
        # "Up to 5 may be carried over."
        if name.group(0) == "may" and year is None:
            continue
        found.append((MONTHS[_NAMES[name.group(0).lower()] - 1], days, year[1] if year else None))
    for iso in _ISO_RE.finditer(text):
        found.append((MONTHS[int(iso[2]) - 1], [str(int(iso[3]))] if iso[3] else [], iso[1]))
    return found


def another_date(claimed: str, stated: Set[str]) -> bool:
    """Whether ``stated`` has another month where ``claimed`` (see ``dates_claimed``) has
    its own. One with no month beside that day or year says nothing against it."""

    first, _, second = claimed.partition(" ")
    if second in MONTHS:
        return any(f"{first} {month}" in stated for month in MONTHS)
    return first not in stated and any(f"{month} {second}" in stated for month in MONTHS)

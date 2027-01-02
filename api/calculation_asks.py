"""The second highest, the top three, a share of the whole and a difference, put into the
calculation a model filled in.

The model says what is counted (column, conditions, groups). Which place is meant, and what
a share is a share of, is read from the question's own words (``question_ranks``): small
models leave it out, or answer "the top three" with the total of every row. Where the two
don't fit together there is no calculation, and the question gets its normal answer.
"""

from __future__ import annotations

import re
from dataclasses import replace

from api.calculation import Operation, TableFilter, TableQuery
from api.figure_dates import MONTH_NAME, month_number
from api.question_conditions import alternatives_asked, is_vague, lists_dates
from api.question_ranks import (
    Place,
    asked_place,
    asks_for_difference,
    asks_for_several_places,
    asks_for_share,
    of_the_extremes,
)
from api.sheet_words import every_value, holds_dates, holds_numbers, samples, singular
from api.table_query import DESCRIBED_GROUPS, SheetColumns, _value, parse_amount


def as_asked(query: TableQuery, question: str, sheet: SheetColumns | None) -> TableQuery | None:
    """``query`` with the place or the share the question asks for; None when it asks for
    something the calculation can't say."""

    share = asks_for_share(question) and not _holds_shares(query, sheet)
    place = asked_place(question)
    if asks_for_several_places(question) or (share and place is not None):
        return None
    if query.operation == "range":
        return None  # nobody asked for a difference
    if share:
        return _as_share(query, question, sheet)
    if place is not None:
        return _as_place(query, place, question, sheet)
    return query


# --- "Or", and two values of one column -------------------------------------------------


def for_each_named(
    query: TableQuery, question: str, sheet: SheetColumns | None
) -> TableQuery | None:
    """A result for each of a column's values when the question names several: "the North and
    South regions" came as rows that are North and are South, or as North's alone. None when
    the column has more values than a result lists: one of those named could be missing."""

    if query.operation not in ("sum", "count", "average") or query.top or query.bottom:
        return query
    for each in query.filters:
        column = each.column
        alike = [other for other in query.filters if other.column == column]
        others = {other.value.casefold() for other in query.filters if other.column != column}
        if (
            query.group_by not in (None, column)
            or query.share_of is not None
            or sheet is None
            or holds_dates(sheet, column)
            or holds_numbers(sheet, column)
            or any(other.test not in ("equals", "contains") for other in alike)
        ):
            continue
        held = every_value(sheet, column)
        named = {value.casefold() for value in held if _named_whole(question, value)}
        named |= {v for other in alike if _said_in(question, v := other.value.casefold())}
        named -= others
        # "Desk" and "Desk lamp" are one thing said, not two.
        named = {v for v in named if not any(v != other and v in other for other in named)}
        if len(named) > 1:
            if len(held) > DESCRIBED_GROUPS:
                return None
            kept = tuple(other for other in query.filters if other.column != column)
            return replace(query, filters=kept, group_by=column)
    return query


def _named_whole(question: str, value: str) -> bool:
    """Whether the question has every word of ``value``, whole: "Southwest" begins like
    "Southeast". A single letter as it is written: grade "A" isn't "a"."""

    if len(value) == 1:
        return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", question) is not None
    words = _words(value)
    return bool(words) and words <= _words(question)


def joined_as_asked(query: TableQuery, question: str, sheet: SheetColumns | None) -> bool:
    """Whether the conditions, applied together, can be what the question asks. For "the
    revenue from the North and South regions" both models asked for rows that are North and
    are South: no rows, "calculated from every row"."""

    conditions = query.filters
    for at, one in enumerate(conditions):
        for other in conditions[at + 1 :]:
            if one.column == other.column and _never_both(one, other, sheet):
                return False
    if is_vague(question):
        # "The second half of January": each model has another first day for it.
        return False
    if query.group_by is not None:
        return True  # "did North or South sell more?": a result for each
    if lists_dates(question) and any(holds_dates(sheet, each.column) for each in conditions):
        return False
    denied = [each for each in conditions if each.test == "not_equals"]
    # "Neither paid nor open" is both at once, rightly.
    return not alternatives_asked(question) or len(denied) > alternatives_asked(question)


def _never_both(one: TableFilter, other: TableFilter, sheet: SheetColumns | None) -> bool:
    """Whether no row can pass two conditions on one column."""

    tests = {one.test, other.test}
    if tests <= {"equals", "contains"}:
        first, second = one.value.casefold(), other.value.casefold()
        if first in second or second in first:
            return False
        held = [cell.casefold() for cell in samples(sheet, one.column)]
        return tests != {"contains"} or not any(first in c and second in c for c in held)
    low = [each for each in (one, other) if each.test.startswith("greater")]
    high = [each for each in (one, other) if each.test.startswith("less")]
    if len(low) != 1 or len(high) != 1:
        return False
    if holds_dates(sheet, one.column):
        days = [_ISO_DAY_RE.fullmatch(each.value.strip()) for each in (low[0], high[0])]
        return all(days) and low[0].value.strip() > high[0].value.strip()
    least, most = (parse_amount(each.value) for each in (low[0], high[0]))
    if least is None or most is None:
        return False
    lowest, highest = _value(least, False), _value(most, False)
    return lowest is not None and highest is not None and lowest > highest


_ISO_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


# --- The second highest, the top three -------------------------------------------------

_TOGETHER_RE = re.compile(
    r"\b(?:totals?|sum|add(?:ed|s)?\s+up|together|altogether|combined|in\s+all"
    r"|summe|gesamt\w*|insgesamt|zusammen|somme|ensemble|suma|juntos|juntas|insieme)\b",
    re.IGNORECASE,
)
_AVERAGE_RE = re.compile(
    r"\b(?:averages?|mean|durchschnitt\w*|moyenne|promedio|media)\b", re.IGNORECASE
)
_EACH_RE = re.compile(
    r"\b(?:each|every|list|which|name|individually|jeweils|chacune?|cada)\b", re.IGNORECASE
)
# "The top three in each region" is a ranking for every region.
_IN_EACH_RE = re.compile(
    r"\b(?:in|for|of|within|from|at)\s+(?:each|every)\b|\bper\b|\b(?:pro|je|par|por|cada)\b",
    re.IGNORECASE,
)


def _as_place(
    query: TableQuery, place: Place, question: str, sheet: SheetColumns | None
) -> TableQuery | None:
    end = _end_in(query, place, sheet)
    if end is None or _ranked_by_another(query, question, sheet):
        return None
    if query.group_by is None:
        named = _ranked_group(question, place, sheet, query.column)
        if named is not None:
            # "The top two sales reps" are two reps, not their two largest orders.
            operation: Operation = "sum" if query.operation in ("max", "min") else query.operation
            query = replace(query, group_by=named, operation=operation)
    if query.group_by is not None:
        if _IN_EACH_RE.search(question):
            return None
        filters = tuple(each for each in query.filters if each.column != query.group_by)
        if query.group_by_period is None:
            query = replace(query, filters=filters)
    else:
        row: Operation = "max" if end == "top" else "min"
        if query.operation not in ("max", "min", "sum", "average"):
            return None
        if place.nth:
            if query.operation in ("sum", "average"):
                return None  # the third highest total, without what it is the total of
            query = replace(query, operation=row)
        elif _AVERAGE_RE.search(question):
            query = replace(query, operation="average")
        elif _TOGETHER_RE.search(question):
            query = replace(query, operation="sum")
        elif query.operation != "sum" or _EACH_RE.search(question):
            query = replace(query, operation=row)
        if query.operation == "average" and not _AVERAGE_RE.search(question):
            return None
    if end == "top":
        return replace(query, top=place.count, nth=place.nth)
    return replace(query, bottom=place.count, nth=place.nth)


def _end_in(query: TableQuery, place: Place, sheet: SheetColumns | None) -> str | None:
    """Which end of the column a place counts from. "The second oldest machine" is an early
    date of purchase, and a large age; "the three latest orders" say nothing of amounts."""

    dates = holds_dates(sheet, query.column) and query.operation in ("max", "min")
    if place.of == "age":
        flipped = "bottom" if place.end == "top" else "top"
        return flipped if dates else place.end
    if (place.of == "date") != dates:
        return None
    return place.end


def _ranked_by_another(query: TableQuery, question: str, sheet: SheetColumns | None) -> bool:
    """Whether the question names another column of numbers: "the units in the three largest
    orders by revenue" ranks by one and adds up the other."""

    if sheet is None:
        return False
    own = _words(query.column or "")
    asked = _words(question)
    used = {query.column, query.group_by, *(each.column for each in query.filters)}
    # "Orders" are the rows, not their numbers in a first column called "Order".
    first = sheet.columns[0][0] if sheet.columns else None
    if first is not None and first not in sheet.repeated:
        used.add(first)
    others = [name for name, _ in sheet.columns if name not in used and holds_numbers(sheet, name)]
    return any((words := _words(name)) and words <= asked and not words <= own for name in others)


def _words(text: str) -> set[str]:
    words = re.findall(r"[^\W_]+", text.casefold())
    return {
        re.sub(r"ies$", "y", word) if word.endswith("ies") else singular(word) for word in words
    }


def _ranked_group(
    question: str, place: Place, sheet: SheetColumns | None, column: str | None
) -> str | None:
    """The column whose values are ranked: "the top two sales reps", "which region came
    second". Only one that several rows can share."""

    if sheet is None:
        return None
    after = question[place.at :].split("?")[0]
    nouns = re.findall(r"[^\W\d_][\w-]*", after)[:_NOUN_WORDS]
    asked = _WHICH_RE.search(question)
    if asked is not None:
        nouns += re.findall(r"[^\W\d_][\w-]*", asked[1])
    said = _words(" ".join(nouns))
    named = [
        name
        for name, _ in sheet.columns
        if name in sheet.repeated
        and name != column
        and not holds_numbers(sheet, name)
        and not holds_dates(sheet, name)
        and _words(name) <= said
    ]
    return named[0] if len(named) == 1 else None


_NOUN_WORDS = 5
_WHICH_RE = re.compile(
    r"\b(?:which|what|who|welche\w*|quel\w*)\s+((?:[\w-]+\s*){1,4})", re.IGNORECASE
)


# --- A share of the whole --------------------------------------------------------------

_SHARE_COLUMN_RE = re.compile(
    r"%|\b(?:per\s?cent\w*|pct|shares?|proportion|ratio|anteil\w*|prozent\w*)\b", re.IGNORECASE
)
# "What percentage of the orders in the West region are open?": the orders in the West are
# the whole, and "open" is the part.
_OF_WHAT_RE = re.compile(
    r"(?:\b(?:per\s?cent(?:age)?|share|proportion|fraction|part)|%)\s+of\s+(?P<whole>[^?!;]+?)\s+"
    r"(?:was|were|is|are|came|comes?|did|does|do|has|have|had|went|goes|go|belong(?:s|ed)?)\b"
    r"|\bof\s+(?P<first>[^?!;,]+),\s*(?:what|which|how\s+large)\b",
    re.IGNORECASE,
)


def _holds_shares(query: TableQuery, sheet: SheetColumns | None) -> bool:
    """Whether the column holds percentages itself: "the average percentage of fat"."""

    return _SHARE_COLUMN_RE.search(query.column or "") is not None or any(
        "%" in cell for cell in samples(sheet, query.column)
    )


def _as_share(query: TableQuery, question: str, sheet: SheetColumns | None) -> TableQuery | None:
    if query.operation not in ("sum", "count"):
        return None
    if query.group_by is not None:
        return replace(query, share_of=query.filters)
    found = _OF_WHAT_RE.search(question)
    said = "" if found is None else found["whole"] or found["first"]
    whole: list[TableFilter] = []
    part: list[TableFilter] = []
    dated: list[TableFilter] = []
    for each in query.filters:
        if holds_dates(sheet, each.column):
            dated.append(each)
        else:
            (whole if _said_in(said, each.value) else part).append(each)
    if found is None and len(part) > 1:
        return None  # which of them the whole has too can't be told
    if part:
        # "What share of the revenue came from East in March?": of March's.
        whole += dated
    return replace(query, share_of=tuple(whole)) if part or dated else None


def _said_in(text: str, value: str) -> bool:
    """Whether ``text`` names ``value``, in another form of the word too ("French" for
    "France", "cancellations" for "Cancelled")."""

    words = [word.casefold() for word in re.findall(r"[^\W_]+", text)]
    return all(
        any(word == each or (len(each) > 3 and word[:4] == each[:4]) for word in words)
        for each in re.findall(r"[^\W_]+", value.casefold())
    )


# --- A difference ----------------------------------------------------------------------


def as_difference(
    query: TableQuery, question: str, sheet: SheetColumns | None
) -> TableQuery | None:
    """What lies between the highest and the lowest, or between two values of a column that
    the question names."""

    if asks_for_share(question) or asked_place(question) or asks_for_several_places(question):
        return None
    if of_the_extremes(question):
        if query.group_by is not None or query.operation not in ("range", "max", "min"):
            return None
        return replace(query, operation="range", difference=None)
    if query.difference is None or query.group_by is None:
        return None
    if query.operation not in ("sum", "count", "average", "median", "count_distinct"):
        return None
    one, other = (_compared(each, query) for each in query.difference)
    if one == other or not (_names(question, one) and _names(question, other)):
        return None
    compared = {one.casefold(), other.casefold()}
    filters = tuple(
        each
        for each in query.filters
        # "Where the region is East, and is West": the two it compares.
        if each.column != query.group_by
        or (each.test != "equals" or each.value.casefold() not in compared)
        and query.group_by_period is None
    )
    return replace(query, filters=filters, difference=(one, other))


_DAY_RE = re.compile(r"(\d{4})-(\d{2})(?:-\d{2})?")


def _compared(value: str, query: TableQuery) -> str:
    """ "2026-01-01" as the month, quarter or year it stands for."""

    found = _DAY_RE.fullmatch(value.strip())
    if found is None or query.group_by_period is None:
        return value.strip()
    if query.group_by_period == "year":
        return found[1]
    if query.group_by_period == "quarter":
        return f"{found[1]}-Q{(int(found[2]) + 2) // 3}"
    return f"{found[1]}-{found[2]}"


def _names(question: str, value: str) -> bool:
    """Whether the question names what is compared: a month by its name or its number."""

    period = re.fullmatch(r"(\d{4})(?:-(?:Q(?P<quarter>\d)|(?P<month>\d{2})))?", value)
    if period is None:
        return _said_in(question, value)
    if period["month"] is not None:
        months = {month_number(name) for name in re.findall(rf"\b{MONTH_NAME}\b", question, re.I)}
        named = int(period["month"]) in months or value in question
    elif period["quarter"] is not None:
        ordinal = ("first", "second", "third", "fourth")[(int(period["quarter"]) - 1) % 4]
        named = (
            re.search(rf"\bQ{period['quarter']}\b|\b{ordinal}\b", question, re.IGNORECASE)
            is not None
        )
    else:
        return period[1] in question
    years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", question))
    # Without a year in the question, the sheet's own: a wrong one holds nothing.
    return named and (not years or period[1] in years)


def asks_for_more(question: str) -> bool:
    """A question whose words ask for a place, a share or a difference."""

    return (
        asked_place(question) is not None
        or asks_for_share(question)
        or asks_for_difference(question)
    )

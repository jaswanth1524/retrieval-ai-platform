"""A figure worked out over a whole sheet, as an answer's passage carries it.

``table_query`` works it out; the answering prompt, the number checks, the trace and the
citation all read it from here. Plain values only, so it goes through the answer cache,
a trace and a saved chat and back (``from_dict``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

# Conditions one calculation takes.
MAX_FILTERS = 5
# What a sheet, a column or a condition's value may be called in one.
NAME_MAX_CHARS = 500

Operation = Literal["sum", "average", "median", "min", "max", "count", "count_distinct", "range"]
# How many rows or groups one calculation may take from an end.
PLACES_MAX = 1000
# What the dates of a grouping column are put together by.
Period = Literal["month", "quarter", "year"]
FilterTest = Literal[
    "equals", "not_equals", "contains", "greater", "greater_or_equal", "less", "less_or_equal"
]


@dataclass(frozen=True)
class TableFilter:
    column: str
    test: FilterTest
    value: str


@dataclass(frozen=True)
class TableQuery:
    operation: Operation
    # None only for "count": the rows themselves.
    column: str | None = None
    # None: the only sheet that has the columns.
    sheet: str | None = None
    filters: tuple[TableFilter, ...] = ()
    group_by: str | None = None
    # With ``group_by`` naming a column of dates: one result per month, quarter or year.
    group_by_period: Period | None = None
    # Only the rows with the ``top`` largest values (or the ``bottom`` smallest): "max" and
    # "min" list them, "sum" and "average" take them together. With ``group_by`` it is the
    # groups. ``nth``: the last of them alone, so ``top=3`` is the third largest.
    top: int | None = None
    bottom: int | None = None
    nth: bool = False
    # A share, for "sum" and "count": what the rows that pass ``filters`` are of the rows that
    # pass these, which are some of ``filters``. Empty: of all rows.
    share_of: tuple[TableFilter, ...] | None = None
    # Two values of ``group_by``: how far their results are apart.
    difference: tuple[str, str] | None = None


@dataclass(frozen=True)
class Calculation:
    query: TableQuery
    value: str | None
    rows_used: int
    rows_skipped: int
    # The result in words: what the prompt's passage says, and what an answer's
    # sentences are checked against.
    text: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Calculation:
        """Back from its ``dataclasses.asdict`` form."""

        query = dict(data["query"])
        query["filters"] = tuple(TableFilter(**each) for each in query.get("filters") or ())
        if query.get("share_of") is not None:
            query["share_of"] = tuple(TableFilter(**each) for each in query["share_of"])
        if query.get("difference") is not None:
            query["difference"] = tuple(query["difference"])
        return cls(**{**data, "query": TableQuery(**query)})

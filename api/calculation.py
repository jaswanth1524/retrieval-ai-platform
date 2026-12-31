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

Operation = Literal["sum", "average", "median", "min", "max", "count", "count_distinct"]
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
        return cls(**{**data, "query": TableQuery(**query)})

"""Pass 51: a calculated figure is right or refused (api/table_query.py)."""

from __future__ import annotations

import pytest

from api.calculation import TableFilter, TableQuery
from api.table_query import TableQueryError, TableResult, calculate, describe_result
from tests.factories import make_test_settings


def _run(
    text: str, operation: str = "sum", column: str | None = "V", **rest: object
) -> TableResult:
    query = TableQuery(operation, column, **rest)  # type: ignore[arg-type]
    return calculate(query, "t.csv", text.encode(), make_test_settings())


def _where(column: str, test: str, value: str) -> tuple[TableFilter, ...]:
    return (TableFilter(column, test, value),)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("rows", "total", "left_out"),
    [
        # Two people called Max, the first with the largest figure so far: it was 82.
        ("Anna,36\nBen,16\nMax,36\nMax,30\n", "118", 0),
        ("Anna,2\nBen,5\nCount,2\nCount,9\n", "18", 0),
        # One Max among the people and the sheet's own under them.
        ("Anna,36\nBen,16\nMax,40\nTotal,92\nAverage,30.67\nMax,40\nMin,16\n", "92", 4),
        ("Anna,36\nBen,16\nMax,40\nMax,40\nMin,16\n", "92", 2),
    ],
)
def test_people_called_max_are_no_statistic(rows: str, total: str, left_out: int) -> None:
    found = _run("Name,V\n" + rows)
    assert (found.value, found.total_rows) == (total, left_out)

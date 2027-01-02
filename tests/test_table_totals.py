"""Rows that already hold a total or an average are not added up again."""

from __future__ import annotations

import json
import time
from typing import Any, cast

import pytest

from api.calculation import TableFilter, TableQuery
from api.named_rows import _names
from api.question_calculations import plan_calculation
from api.table_query import SheetColumns, calculate
from tests.factories import make_test_settings


@pytest.mark.parametrize(
    ("question", "operation", "column", "group_by", "asked"),
    [
        # Found live: llama3.1:8b took the largest single row of each region.
        ("Which region had the largest Q1 in total?", "max", "Q1", "Region", "sum"),
        ("Which region had the highest total Q1?", "max", "Q1", "Region", "sum"),
        ("Which region has the total Q1 that is lowest?", "min", "Q1", "Region", "sum"),
        # A largest row is what these ask for.
        ("What is the largest Q1 in each region?", "max", "Q1", "Region", "max"),
        ("What is the highest order total per region?", "max", "Order total", "Region", "max"),
        ("What is the largest Q1 in each region, and the total?", "max", "Q1", "Region", "max"),
        ("What is the largest Q1 in total?", "max", "Q1", None, "max"),
        ("Which region had the largest Q1 total on average?", "average", "Q1", "Region", "average"),
    ],
)
def test_the_group_with_the_largest_total_is_a_sum(
    question: str, operation: str, column: str, group_by: str | None, asked: str
) -> None:
    reply = json.dumps(
        {
            "calculate": True,
            "sheet": "S",
            "operation": operation,
            "column": column,
            "filters": [],
            "group_by": group_by,
        }
    )

    class Planner:
        def complete(self, messages: object, settings: object) -> str:
            return reply

    sheets = [SheetColumns("S", (("Region", ("North",)), (column, ("5",))), rows=9)]
    query = plan_calculation(question, "q.xlsx", sheets, cast(Any, Planner()), make_test_settings())
    assert query is not None
    assert (query.operation, query.column, query.group_by) == (asked, column, group_by)


_SALES = "Region,Sales\nNorth,5\nSouth,7\nEast,9\n"


@pytest.mark.parametrize(
    "ending",
    [
        "Average,7\n",
        "Total,21\nAverage,7\n",
        "Average,7\nTotal,21\n",
        "Maximum,9\nMinimum,5\nMean:,7.0\nCount,3\n",
        "Median,7\n",
    ],
)
def test_a_row_that_says_the_average_is_not_added_up(ending: str) -> None:
    settings = make_test_settings()
    content = (_SALES + ending).encode()
    total = calculate(TableQuery(operation="sum", column="Sales"), "s.csv", content, settings)
    assert (total.value, total.total_rows) == ("21", ending.count("\n"))
    count = calculate(TableQuery(operation="count", column=None), "s.csv", content, settings)
    assert count.value == "3"


def test_a_rounded_average_is_known_and_a_person_called_max_is_kept() -> None:
    settings = make_test_settings()
    query = TableQuery(operation="sum", column="Hours")
    rounded = b"Name,Hours\nAnna,5\nBen,7\nCleo,8\nAverage,6.67\n"
    assert calculate(query, "h.csv", rounded, settings).value == "20"
    people = b"Name,Hours\nAnna,5\nBen,7\nMax,4\n"
    assert calculate(query, "h.csv", people, settings).value == "16"


def test_a_number_is_not_named_by_a_longer_one() -> None:
    assert not _names("100", "what costs 100.50?")
    assert not _names("100", "what costs 1,100?")
    assert _names("100", "what costs 100, or 200?") and _names("100", "is it 100.")


@pytest.mark.parametrize(
    ("rows", "total"),
    [
        ("Anna,5\nBen,7\nMax,7", "19"),  # a person, not the largest
        ("Anna,5\nBen,7\nMax,7\nTotal,19", "19"),  # the total counts Max in
        ("Anna,5\nBen,7\nMax,7\nTotal,12", "12"),  # and here it doesn't
        ("Anna,5\nBen,7\nMax,7\nMin,5", "12"),
        ("Anna,5\nBen,7\nCleo,9\nMax,4\nAverage,6.25\nTotal,25", "25"),  # both
        ("Anna,5\nBen,7\nCleo,9\nMax,4\nAverage,6.25", "25"),
        ("Excellent,12\nGood,14\nAverage,13", "39"),  # a rating
        ("Excellent,12\nGood,15\nFair,11\nAverage,12", "50"),  # near the average isn't it
        ("Excellent,12\nGood,15\nFair,9\nAverage,12\nTotal,48", "48"),
    ],
)
def test_a_value_that_looks_like_a_statistic_is_added_up(rows: str, total: str) -> None:
    content = f"Name,Hours\n{rows}\n".encode()
    query = TableQuery(operation="sum", column="Hours")
    assert calculate(query, "h.csv", content, make_test_settings()).value == total


def test_every_figure_of_a_statistic_row_has_to_be_right() -> None:
    content = b"Name,Hours,Pay\nAnna,5,10\nBen,7,20\nCleo,9,30\nAverage,7,900\n"
    query = TableQuery(operation="sum", column="Hours")
    assert calculate(query, "h.csv", content, make_test_settings()).value == "28"


def test_the_average_row_itself_can_be_asked_for() -> None:
    query = TableQuery("max", "Sales", filters=(TableFilter("Region", "equals", "Average"),))
    result = calculate(query, "s.csv", (_SALES + "Average,7\n").encode(), make_test_settings())
    assert result.value == "7"


def test_a_long_sheet_of_statistics_is_data_and_read_quickly() -> None:
    """A metrics export: every row is a "Max", a "Min"... Each was tried as the start of
    the table's ending, over every row above it."""

    labels = ("Max", "Min", "Average", "Count")
    lines = [f"{labels[index % 4]},{index * 7 % 101}" for index in range(4000)]
    content = ("Metric,Value\n" + "\n".join(lines) + "\n").encode()
    started = time.monotonic()
    result = calculate(TableQuery("count"), "m.csv", content, make_test_settings())
    assert result.value == "4,000"
    assert time.monotonic() - started < 5


def test_a_tiny_average_is_not_rounded_to_zero() -> None:
    rows = "".join(f"r{i},{1 if i == 500 else 0}\n" for i in range(1000))
    query = TableQuery(operation="average", column="Faults")
    assert (
        calculate(query, "f.csv", f"Part,Faults\n{rows}".encode(), make_test_settings()).value
        == "0.001"
    )

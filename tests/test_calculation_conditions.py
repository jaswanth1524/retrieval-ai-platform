"""A question's "or" in the conditions of a calculation, which all apply together.

The replies are the ones gpt-4o-mini and llama3.1:8b gave."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from api.calculation import TableQuery
from api.question_calculations import plan_calculation
from api.table_query import describe_tables
from tests.factories import make_test_settings

SHEET = b"""Order,Order date,Region,Product,Units,Revenue,Status
1001,2026-01-02,North,Desk lamp,6,$273.00,Paid
1002,2026-01-23,South,Whiteboard,9,"$1,125.00",Open
1003,2026-02-04,South,Office chair,12,"$1,512.00",Open
1004,2026-03-04,West,Desk lamp,2,$91.00,Cancelled
1005,2026-03-09,West,Whiteboard,1,$125.00,Paid
1006,2026-03-11,North,Office chair,3,$378.00,Paid
"""
Condition = tuple[str, str, str]


def _plan(
    question: str, conditions: list[Condition], sheet: bytes = SHEET, **reply: Any
) -> TableQuery | None:
    filters = [{"column": c, "test": t, "value": v} for c, t, v in conditions]

    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            counted = {"calculate": True, "operation": "count", "column": None}
            return json.dumps({**counted, "filters": filters, "group_by": None, **reply})

    settings = make_test_settings()
    sheets = describe_tables("orders.csv", sheet, settings)
    return plan_calculation(question, "orders.csv", sheets, cast(Any, Model()), settings)


@pytest.mark.parametrize(
    ("question", "conditions"),
    [
        (
            "How many orders are open or come from the North region?",
            [("Status", "equals", "Open"), ("Region", "equals", "North")],
        ),
        (
            "How many orders had fewer than 3 or more than 10 units?",
            [("Units", "less", "3"), ("Units", "greater", "10")],
        ),
        (
            "How many orders had fewer than 3 and how many more than 10 units?",
            [("Units", "less", "3"), ("Units", "greater", "10")],
        ),
        (
            "How many orders were placed in January and March 2026?",
            [
                ("Order date", "greater_or_equal", "2026-01-01"),
                ("Order date", "less", "2026-04-01"),
            ],
        ),
        (
            "How many orders were placed in the second half of January 2026?",
            [
                ("Order date", "greater_or_equal", "2026-01-15"),
                ("Order date", "less", "2026-02-01"),
            ],
        ),
    ],
)
def test_conditions_that_are_not_the_questions_are_no_calculation(
    question: str, conditions: list[Condition]
) -> None:
    assert _plan(question, conditions) is None


@pytest.mark.parametrize(
    ("question", "conditions"),
    [
        (
            "How many orders were neither paid nor open?",
            [("Status", "not_equals", "Paid"), ("Status", "not_equals", "Open")],
        ),
        (
            "How many orders had between 3 and 10 units?",
            [("Units", "greater_or_equal", "3"), ("Units", "less_or_equal", "10")],
        ),
        ("How many orders had 10 units or more?", [("Units", "greater_or_equal", "10")]),
        (
            "How many orders were placed between January and March 2026?",
            [
                ("Order date", "greater_or_equal", "2026-01-01"),
                ("Order date", "less", "2026-04-01"),
            ],
        ),
    ],
)
def test_conditions_that_are_stay_as_they_were(question: str, conditions: list[Condition]) -> None:
    planned = _plan(question, conditions)
    assert planned is not None
    assert [(each.column, each.test, each.value) for each in planned.filters] == conditions


@pytest.mark.parametrize(
    ("question", "conditions", "column"),
    [
        (
            "How many orders came from the North and South regions?",
            [("Region", "equals", "North"), ("Region", "equals", "South")],
            "Region",
        ),
        (
            "How many orders did the South and the West region each place?",
            [("Region", "equals", "South")],
            "Region",
        ),
        (
            "How many orders were for desk lamps and whiteboards together?",
            [("Product", "contains", "Desk lamp"), ("Product", "contains", "Whiteboard")],
            "Product",
        ),
    ],
)
def test_two_values_of_a_column_are_a_result_for_each(
    question: str, conditions: list[Condition], column: str
) -> None:
    planned = _plan(question, [("Units", "greater", "1"), *conditions])
    assert planned is not None
    assert (planned.group_by, [each.column for each in planned.filters]) == (column, ["Units"])


def test_a_place_goods_left_and_one_they_went_to_are_no_two_of_one() -> None:
    sheet = b"From,To,Units\nNorth,South,4\nSouth,North,5\nNorth,South,1\nSouth,West,2\n"
    conditions = [("From", "equals", "North"), ("To", "equals", "South")]
    planned = _plan("How many went from North to South?", conditions, sheet=sheet)
    assert planned is not None
    assert planned.group_by is None and len(planned.filters) == 2


def test_a_value_that_only_begins_like_the_one_named_is_not_named() -> None:
    sheet = b"Order,Region,Units\n1,Southeast,4\n2,Southwest,5\n3,Southeast,1\n4,Southwest,2\n"
    conditions = [("Region", "equals", "Southeast")]
    planned = _plan("How many orders came from the Southeast region?", conditions, sheet=sheet)
    assert planned is not None
    assert planned.group_by is None and len(planned.filters) == 1


def test_an_or_between_groups_is_a_result_for_each() -> None:
    planned = _plan("Were there more orders in North or South?", [], group_by="Region")
    assert planned is not None and planned.group_by == "Region"

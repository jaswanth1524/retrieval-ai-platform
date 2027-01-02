"""A question's "or" in the conditions of a calculation, which all apply together.

The replies are the ones gpt-4o-mini and llama3.1:8b gave."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from api.calculation import TableQuery
from api.question_calculations import plan_calculation
from api.table_query import TableQueryError, calculate_over, describe_tables, read_tables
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


def _many(count: int) -> bytes:
    names = [f"{wood} {thing}" for wood in WOODS for thing in THINGS][:count]
    rows = [f"{at},{name},{at}" for at, name in enumerate(names * 2, start=1)]
    return "\n".join(["Order,Product,Units", *rows]).encode()


WOODS = "Ash Birch Cedar Douglas Elm Fir Gum Hazel Ivory Juniper".split()
THINGS = "Lamp Desk Shelf Chair Stool Bench Table Rack".split()


@pytest.mark.parametrize("given", [1, 2])
@pytest.mark.parametrize(("products", "group"), [(20, "Product"), (80, None)])
def test_a_second_value_is_seen_and_listed_or_there_is_no_result(
    given: int, products: int, group: str | None
) -> None:
    """A result lists 50 groups, and the model is shown 12 values of a column."""

    named = ["Birch Rack", "Cedar Lamp"]
    conditions = [("Product", "equals", value) for value in named[:given]]
    asked = "How many orders were for Birch Rack and Cedar Lamp?"
    planned = _plan(asked, conditions, sheet=_many(products))
    assert (planned and planned.group_by) == group


@pytest.mark.parametrize(("rows", "said"), [(1, "Only 1 row has"), (2, "Only 2 rows have")])
def test_too_few_rows_to_rank_are_counted_in_plain_words(rows: int, said: str) -> None:
    sheet = "\n".join(["Order,Units", *(f"{at},{at * 3}" for at in range(1, rows + 1))]).encode()
    parsed = read_tables("orders.csv", sheet, make_test_settings())
    third = TableQuery(operation="max", column="Units", top=3, nth=True)
    with pytest.raises(TableQueryError, match=said):
        calculate_over(third, "orders.csv", parsed)


def test_a_grade_is_not_the_article() -> None:
    sheet = b"Order,Grade,Units\n1,A,4\n2,B,5\n3,A,1\n4,B,2\n"
    one = _plan("How many orders of grade B did a customer place?", GRADE_B, sheet=sheet)
    both = _plan("How many orders were of grade A and B?", GRADE_B, sheet=sheet)
    assert one is not None and one.group_by is None
    assert both is not None and both.group_by == "Grade"


GRADE_B: list[Condition] = [("Grade", "equals", "B")]


def test_an_or_between_groups_is_a_result_for_each() -> None:
    planned = _plan("Were there more orders in North or South?", [], group_by="Region")
    assert planned is not None and planned.group_by == "Region"

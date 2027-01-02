"""The second highest, the top three, a share, a difference: read from the question."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, cast

import pytest

from api.question_calculations import asks_for_calculation, plan_calculation
from api.question_ranks import (
    Place,
    asked_place,
    asks_for_difference,
    asks_for_several_places,
    asks_for_share,
    of_the_extremes,
)
from api.table_query import SheetColumns
from tests.factories import make_test_settings

SALES = (
    SheetColumns(
        "Sales",
        (
            ("Customer", ("Ana", "Ben", "Cara")),
            ("Region", ("East", "West")),
            ("Amount", ("900", "650")),
            ("Fat", ("12%", "3%")),
            ("Date", ("2026-01-04", "2026-02-11")),
        ),
        rows=5,
        repeated=frozenset({"Customer", "Region", "Date"}),
    ),
)


NUMBERED = (replace(SALES[0], columns=(("Sale", ("1001", "1002")), *SALES[0].columns)),)


def _planned(question: str, sheets: Any = SALES, **reply: Any) -> Any:
    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            said = {"calculate": True, "sheet": "Sales", "filters": [], "group_by": None}
            return json.dumps({**said, **reply})

    return plan_calculation(question, "s.csv", sheets, cast(Any, Model()), make_test_settings())


@pytest.mark.parametrize(
    ("question", "place"),
    [
        ("What is the second highest amount?", Place(2, "top", True)),
        ("What was the third-largest sale?", Place(3, "top", True)),
        ("What is the 2nd lowest price?", Place(2, "bottom", True)),
        ("Who sold the second most units?", Place(2, "top", True)),
        ("Which region came second in total revenue?", Place(2, "top", True)),
        ("What is the average of the two highest amounts?", Place(2, "top")),
        ("What is the total of the top 3 sales?", Place(3, "top")),
        ("List the ten cheapest items.", Place(10, "bottom")),
        ("Which two suppliers delivered the least timber?", Place(2, "bottom")),
        ("In which 2 months were the most parcels sent?", Place(2, "top")),
        ("Was ist der zweithöchste Betrag?", Place(2, "top", True)),
        ("Was kosten die drei größten Bestellungen?", Place(3, "top")),
        ("Quelles sont les trois plus grandes ventes ?", Place(3, "top")),
        ("¿Cuál es la segunda venta más alta?", Place(2, "top", True)),
        ("What is the highest amount?", None),
        ("What was the highest revenue in the second quarter?", None),
        ("What were the largest 2026 orders?", None),
        ("When is the second reminder sent?", None),
        ("How many of the 5 machines cost more than 400?", None),
        ("Which product sold the most units in the first 3 months?", None),
    ],
)
def test_the_place_a_question_names(question: str, place: Place | None) -> None:
    assert asked_place(question) == place


def test_what_is_a_share_and_a_difference() -> None:
    assert asks_for_share("What percentage of the orders were returned?")
    assert asks_for_share("What is East's share of the total?")
    assert not asks_for_share("How many shares were sold?")
    assert not asks_for_share("What is the average fat percentage?")
    assert asks_for_difference("How much more did East sell than West?")
    assert asks_for_difference("How much did sales grow from January to February?")
    assert not asks_for_difference("How many deliveries weighed more than 400 kg?")
    assert not asks_for_difference("How many different customers are there?")
    assert of_the_extremes("What is the difference between the highest and the lowest amount?")
    assert not of_the_extremes("What is the difference between East and West?")
    assert asks_for_several_places("What are the second and third highest amounts?")
    assert asks_for_several_places("What is the total of the top 10% of the sales?")


@pytest.mark.parametrize(
    "question",
    [
        "What is the total of the second and third largest sales?",
        "What is the total amount of the top 10% of the sales?",
        "What is the second last amount?",
    ],
)
def test_what_cannot_be_worked_out_is_no_calculation(question: str) -> None:
    """The largest row, or the total of every row, came back as "exact"."""

    assert _planned(question, operation="sum", column="Amount") is None
    assert _planned(question, operation="max", column="Amount") is None


def test_a_share_that_a_column_holds_is_its_own_figure() -> None:
    asked = "What is the average percentage of fat?"
    assert _planned(asked, operation="average", column="Fat") is not None
    assert _planned(asked, operation="average", column="Amount") is None


@pytest.mark.parametrize(
    ("question", "operation", "expected"),
    [
        ("What is the second highest amount?", "max", {"operation": "max", "top": 2, "nth": True}),
        ("What is the third lowest amount?", "max", {"operation": "min", "bottom": 3, "nth": True}),
        ("What is the average of the two highest amounts?", "average", {"top": 2, "nth": False}),
        ("What is the total of the top 3 sales?", "max", {"operation": "sum", "top": 3}),
        ("What were the three largest sales worth?", "sum", {"operation": "sum", "top": 3}),
        ("List the three largest sales.", "sum", {"operation": "max", "top": 3}),
        (
            "What is the difference between the highest and the lowest amount?",
            "max",
            {"operation": "range"},
        ),
    ],
)
def test_the_place_is_read_from_the_question(
    question: str, operation: str, expected: dict[str, Any]
) -> None:
    """llama3.1:8b gave the largest row for the third, and every row's total for the top
    three, each "exact"."""

    query = _planned(question, operation=operation, column="Amount")
    assert query is not None and {each: getattr(query, each) for each in expected} == expected


def test_people_are_ranked_by_their_totals() -> None:
    asked = "How much did the top two customers spend?"
    query = _planned(asked, operation="max", column="Amount")
    assert (query.operation, query.group_by, query.top, query.nth) == ("sum", "Customer", 2, False)
    query = _planned("Which region came second in amount?", operation="sum", column="Amount")
    assert (query.group_by, query.top, query.nth) == ("Region", 2, True)


def test_a_place_that_does_not_fit_the_column_is_no_calculation() -> None:
    dated = _planned("When was the second latest sale?", operation="max", column="Date")
    assert (dated.top, dated.nth) == (2, True)
    for question, operation, column in (
        ("What was the date of the third largest sale?", "max", "Date"),
        ("What was the amount of the second latest sale?", "max", "Amount"),
        ("What is the third highest total?", "sum", "Amount"),
        ("What is the top 2 amount in each region?", "max", "Amount"),
        ("What is the average fat of the two sales with the highest amount?", "average", "Fat"),
        ("How many sales are among the top three?", "count", "Amount"),
    ):
        assert _planned(question, operation=operation, column=column) is None, question


def test_a_sheets_own_row_numbers_are_no_other_figure() -> None:
    asked = "What is the third highest amount of the sales in the East?"
    query = _planned(asked, NUMBERED, operation="max", column="Amount", filters=[EAST])
    assert query is not None and (query.top, query.nth) == (3, True)


EAST = {"column": "Region", "test": "equals", "value": "East"}
ANA = {"column": "Customer", "test": "equals", "value": "Ana"}
MARCH = [
    {"column": "Date", "test": "greater_or_equal", "value": "2026-03-01"},
    {"column": "Date", "test": "less", "value": "2026-04-01"},
]


@pytest.mark.parametrize(
    ("question", "filters", "whole"),
    [
        ("What share of the total amount came from the East region?", [EAST], ()),
        ("What is East's share of the total?", [EAST], ()),
        ("What percentage of the sales in the East are Ana's?", [EAST, ANA], ("Region",)),
        ("Of Ana's sales, what percentage was made in the East?", [EAST, ANA], ("Customer",)),
        ("What percentage of the amount came from Ana in March?", [ANA, *MARCH], ("Date", "Date")),
        ("What percentage of the amount was made in March?", MARCH, ()),
    ],
)
def test_what_a_share_is_a_share_of(
    question: str, filters: list[dict[str, str]], whole: tuple[str, ...]
) -> None:
    query = _planned(question, operation="sum", column="Amount", filters=filters)
    assert tuple(each.column for each in query.share_of) == whole


def test_a_share_that_is_not_clear_is_no_calculation() -> None:
    both = [EAST, ANA]
    asked = "Wie viel Prozent der Verkäufe im Osten sind von Ana?"
    assert _planned(asked, operation="sum", column="Amount", filters=both) is None
    plain = "What percentage of the amount came from the East?"
    assert _planned(plain, operation="sum", column="Amount") is None
    assert _planned(plain, operation="average", column="Amount", filters=[EAST]) is None
    top = "What share of the amount came from the top three customers?"
    assert _planned(top, operation="sum", column="Amount", group_by="Customer") is None


def test_two_groups_are_compared() -> None:
    asked = "How much more did East sell than West in 2026?"
    reply = {"operation": "sum", "column": "Amount", "group_by": "Region"}
    query = _planned(asked, **reply, difference=["East", "West"], filters=[EAST])
    assert query.difference == ("East", "West") and query.filters == ()
    # The model left the two out, named one that wasn't asked about, or said the plain sum.
    assert _planned(asked, **reply) is None
    assert _planned(asked, **reply, difference=["East", "North"]) is None
    assert _planned(asked, **reply, difference=["East"]) is None
    assert _planned("What did East sell in total?", operation="range", column="Amount") is None


def test_two_months_are_compared() -> None:
    asked = "How much did sales grow from January to February 2026?"
    reply = {"operation": "sum", "column": "Amount", "group_by": "Date", "group_by_period": "month"}
    query = _planned(asked, **reply, difference=["2026-01-01", "2026-02"])
    assert query.difference == ("2026-01", "2026-02") and query.filters == ()
    assert _planned(asked, **reply, difference=["2026-01", "2026-03"]) is None
    assert _planned(asked, **reply, difference=["2025-01", "2025-02"]) is None


def test_other_questions_keep_their_prompt() -> None:
    """A rule in every prompt had small models add conditions to questions they got right."""

    seen: list[str] = []

    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            seen.append(json.dumps(messages))
            return '{"calculate": false}'

    for question in ("What is the total amount?", "What is the second highest amount?"):
        plan_calculation(question, "s.csv", SALES, cast(Any, Model()), make_test_settings())
    assert "second or third highest" not in seen[0] and "difference" not in seen[0]
    assert "second or third highest" in seen[1]


@pytest.mark.parametrize(
    "question",
    [
        "What percentage of the orders were returned?",
        "What is the difference in revenue from East and West?",
        "Which customer came second in revenue?",
    ],
)
def test_these_questions_ask_for_a_calculation(question: str) -> None:
    assert asks_for_calculation(question)

"""The second highest, the top three, a share, a difference: read from the question."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from api.question_calculations import plan_calculation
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


def _planned(question: str, **reply: Any) -> Any:
    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            said = {"calculate": True, "sheet": "Sales", "filters": [], "group_by": None}
            return json.dumps({**said, **reply})

    return plan_calculation(question, "s.csv", SALES, cast(Any, Model()), make_test_settings())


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
    ("question", "operation"),
    [
        ("What is the second highest amount?", "max"),
        ("What was the amount of the third largest sale?", "max"),
        ("What is the average of the two highest amounts?", "average"),
        ("What is the total of the top 3 sales?", "sum"),
        ("What is the difference between the highest and the lowest amount?", "max"),
        ("What share of the total amount came from the East region?", "sum"),
    ],
)
def test_the_plain_figure_is_never_given_for_another(question: str, operation: str) -> None:
    assert _planned(question, operation=operation, column="Amount") is None

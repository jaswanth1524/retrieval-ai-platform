"""What is allowed is written in a rule, and a sheet of what happened doesn't say it: "the
most a hotel in Oslo may cost" was answered with the priciest bill."""

from __future__ import annotations

import pytest

from api.question_calculations import asks_for_calculation


@pytest.mark.parametrize(
    "question",
    [
        "What is the most a project may ask for?",
        "What is the most a hotel in Oslo may cost?",
        "What is the longest a tool may be borrowed?",
        "What's the highest amount a team lead can approve?",
        "What is the maximum weight a parcel must not exceed?",
        "What is the largest order allowed per customer?",
        "What is the minimum deposit I can pay?",
        "What is the lowest temperature permitted in the store?",
    ],
)
def test_the_most_that_is_allowed_is_no_calculation(question: str) -> None:
    assert not asks_for_calculation(question)


@pytest.mark.parametrize(
    "question",
    [
        "What is the highest amount requested by a project?",
        "Which region sold the most in May?",
        "What was the largest order in may 2026?",
        "Can you tell me the highest price?",
        "What is the highest total you can find?",
        "What does the cheapest can of paint cost?",
        "What is the most expensive can in the list?",
        "What was the largest order of May and June?",
        "How many orders were allowed through?",
        "What is the total that must be paid?",
        "How many tools can be rented?",
    ],
)
def test_what_happened_still_is_one(question: str) -> None:
    assert asks_for_calculation(question)

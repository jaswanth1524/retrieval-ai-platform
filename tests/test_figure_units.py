"""The units beside an answer's figures, against the passages it cites."""

from __future__ import annotations

import random

import pytest

from api.citation_checks import unsupported_numbers
from api.verify import check_sentence
from tests.helpers.answers import passage_of

LEAVE = "The leave for a family event is {} in the current policy"
BUDGET = "The budget for the building project is {} in total"
MEETING = "The yearly staff meeting starts {} in the main conference room"
STORE = "The cold store is kept at {} during the summer"

WRONG = [
    (BUDGET, "$2.5B", "$2.5M"),
    (BUDGET, "$2.5B", "$2.5 million"),
    (BUDGET, "$2.5M", "$2.5 billion"),
    (LEAVE, "30 hours", "30 days"),
    (LEAVE, "thirty (30) hours", "30 days"),
    (LEAVE, "a 30-hour period", "30 days"),
    (LEAVE, "25 days", "25 weeks"),
    (LEAVE, "30 Stunden", "30 days"),
    (LEAVE, "10 days", "2 weeks"),
    (LEAVE, "1.5 days", "90 minutes"),
    (BUDGET, "€500", "$500"),
    (BUDGET, "500 euros", "$500"),
    (BUDGET, "USD 5 million", "€5 million"),
    (BUDGET, "5 kg", "5 g"),
    (BUDGET, "10 MB", "10 GB"),
    (BUDGET, "reported for Q3 2026", "reported for Q1 2026"),
    (BUDGET, "for the third quarter of 2026", "for Q1 2026"),
    (BUDGET, "for H2 2026", "for H1 2026"),
    (BUDGET, "5% per year", "5% per month"),
    (BUDGET, "€50 a year", "€50 monthly"),
    (LEAVE, "25 days per year", "25 days per month"),
    (STORE, "5 degrees", "-5 degrees"),
    (MEETING, "at 9:30 am", "at 9:30 pm"),
    (MEETING, "at 9 am", "at 9 pm"),
    (MEETING, "from 9:30 am to 5 pm", "at 9:30 pm"),
]

RIGHT = [
    # Equal amounts in other units.
    (LEAVE, "1.5 hours", "90 minutes"),
    (LEAVE, "90 minutes", "1.5 hours"),
    (LEAVE, "2 years", "24 months"),
    (LEAVE, "24 months", "2 years"),
    (LEAVE, "two weeks", "14 days"),
    (LEAVE, "1 hour 30 minutes", "90 minutes"),
    (LEAVE, "90 minutes", "1 hour and 30 minutes"),
    (LEAVE, "an hour and a half", "90 minutes"),
    (LEAVE, "within a year", "12 months"),
    (BUDGET, "5 kg", "5,000 g"),
    (BUDGET, "$2.5B", "2,500,000,000 dollars"),
    # A unit that isn't there, or isn't known, is no other unit.
    (LEAVE, "30", "30 days"),
    (LEAVE, "Days: 30; Hours: 8", "30 days"),
    (LEAVE, "20 to 30 days", "20 days"),
    (LEAVE, "Vacation 25 Hours per week 40", "25 days"),
    (LEAVE, "10 working days", "10 days"),
    (LEAVE, "30 Tage", "30 days"),
    (BUDGET, "¥500", "500 yuan"),
    (BUDGET, "500 pounds", "£500"),
    (BUDGET, "CHF 500", "500 francs"),
    (BUDGET, "$5 (EUR 5)", "€5"),
    (BUDGET, "5 to 10 million euros", "5 million euros"),
    (BUDGET, "5%, charged monthly,", "5% per month"),
    (BUDGET, "50 euros a month", "€50 per month"),
    (MEETING, "at 21:30", "at 9:30 pm"),
    (MEETING, "at 9:30", "at 9:30 am"),
    (MEETING, "at noon", "at 12 pm"),
    (MEETING, "from 9 to 11 am", "at 9 am"),
    (BUDGET, "for January to March 2026", "for Q1 2026"),
    (BUDGET, "for Q1-Q3 2026", "for Q2 2026"),
    (BUDGET, "for each quarter, Q4 2026 included,", "for Q2 2026"),
    (STORE, "5 degrees below zero", "-5 degrees"),
    (STORE, "−5 degrees", "-5 degrees"),
]


def _status(passage: str, claim: str) -> str:
    return check_sentence(claim, lambda _: [passage_of(passage)]).status


@pytest.mark.parametrize(("said", "passage", "claim"), WRONG)
def test_a_figure_with_another_unit_is_flagged(said: str, passage: str, claim: str) -> None:
    assert _status(said.format(passage) + ".", said.format(claim)) == "numbers_differ"


@pytest.mark.parametrize(("said", "passage", "claim"), RIGHT)
def test_an_equal_amount_or_an_unknown_unit_is_backed(said: str, passage: str, claim: str) -> None:
    assert _status(said.format(passage) + ".", said.format(claim)) == "supported"


def test_the_figure_is_named_with_the_unit_that_is_wrong() -> None:
    check = check_sentence(
        LEAVE.format("30 days"), lambda _: [passage_of(LEAVE.format("30 hours"))]
    )
    assert check.missing_numbers == ("30 days",)
    # A figure the passage doesn't have at all is named as before.
    check = check_sentence(
        LEAVE.format("40 days"), lambda _: [passage_of(LEAVE.format("30 hours"))]
    )
    assert check.missing_numbers == ("40",)


def test_two_cited_passages_each_back_their_unit() -> None:
    passages = [
        passage_of("Staff may take 30 days of leave for a family event."),
        passage_of("The notice for a family event is 30 hours."),
    ]
    answer = "Staff may take 30 days of leave for a family event, with 30 hours of notice [1][2]."
    assert unsupported_numbers(answer, passages) == 0
    assert unsupported_numbers(answer.replace("[1][2]", "[1]"), passages) == 1


def test_a_quarter_the_question_names_is_no_figure_of_the_answer() -> None:
    passage = passage_of("From Q3 2026 staff may work from home two days a week.")
    answer = "In Q4 2026 staff may work from home two days a week [1]."
    assert unsupported_numbers(answer, [passage], "May staff work from home in Q4 2026?") == 0
    assert unsupported_numbers(answer, [passage], "May staff work from home?") == 1


def test_a_claim_repeating_its_passage_is_always_backed() -> None:
    """Any mix of figures and units, whatever stands beside them."""

    choose = random.Random(55)
    parts = (
        "30 days|30 hours|a 30-day period|30|1 hour 30 minutes|90 min|$500|€500|500 USD|£500|"
        "$2.5B|€5m|5 m|2.5 million dollars|5 kg|5 g|10 GB|10MB|Q1 2026|Q3|H1|first quarter of 2026"
        "|-5|- 5|(5)|−5%|5% per month|50 a year|€50/month|per day|9:30 am|9.30 pm|9 am|21:30|noon|"
        "10 working days|half an hour|two and a half years|1,200 km|1.200 €|days|hours|per|to|and|;"
        "|thirty (30)|years|3,5 hours|24 h|2026-03-05|within a year|twenty thousand five hundred"
    ).split("|")
    for _ in range(4000):
        text = " ".join(choose.choice(parts) for _ in range(choose.randint(3, 25)))
        said = f"The yearly building budget {text} applies"
        assert unsupported_numbers(f"{said} [1].", [passage_of(f"{said}.")]) == 0, said

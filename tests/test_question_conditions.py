"""What a question's own "or", "not" and parts of a year say of its conditions."""

from __future__ import annotations

import pytest

from api.question_conditions import (
    alternatives_asked,
    denials,
    denies_a_figure,
    is_vague,
    lists_dates,
    names_part_of_year,
    part_of_year,
)


@pytest.mark.parametrize(
    ("question", "count"),
    [
        ("Which contracts end in 2026 or 2028?", 1),
        ("Which are worth less than 10,000 or more than 60,000 EUR?", 1),
        ("¿Qué contratos terminan en 2026 o 2028?", 1),
        ("Welche Verträge enden weder 2026 noch 2027?", 1),
        # Bounds, and words that only look like "or".
        ("Which contracts end in 2027 or later?", 0),
        ("Which are worth 100,000 EUR or more a year?", 0),
        ("Which leases end on or before 1 April 2027?", 0),
        ("Welche Verträge sind noch gültig?", 0),
        ("Quels contrats ne sont pas payés ?", 0),
        ("Qual é o total do ano?", 0),
    ],
)
def test_an_or_between_two_conditions_is_counted(question: str, count: int) -> None:
    assert alternatives_asked(question) == count


@pytest.mark.parametrize(
    ("question", "count", "of_a_figure"),
    [
        ("Which contracts do not end in 2027?", 1, True),
        ("Welche Verträge enden nicht 2027?", 1, True),
        ("Quais contratos não terminam em 2027?", 1, True),
        ("Which contracts don't renew automatically and end in 2027?", 1, False),
        ("Which contracts end in 2027, except Fern's?", 1, False),
        ("Which contracts end no later than June 2027?", 0, False),
        ("Which are worth not more than 61,000 EUR?", 0, False),
        ("What does contract no. 5 say?", 0, False),
        ("Quais contratos terminam no próximo ano?", 0, False),
    ],
)
def test_what_a_question_denies(question: str, count: int, of_a_figure: bool) -> None:
    assert (denials(question), denies_a_figure(question)) == (count, of_a_figure)


@pytest.mark.parametrize(
    ("question", "days"),
    [
        ("Which contracts end in Q2 2027?", ("2027-04-01", "2027-06-30")),
        ("Which contracts end in the last quarter of 2027?", ("2027-10-01", "2027-12-31")),
        ("Which contracts end in the first half of 2028?", ("2028-01-01", "2028-06-30")),
        ("Which contracts end in Q1 2027 or Q3 2027?", None),
        ("Which contracts end in Q2?", None),
        ("Which contracts end in Q2 of fiscal year 2027?", None),
    ],
)
def test_the_days_of_a_part_of_a_year(question: str, days: tuple[str, str] | None) -> None:
    found = part_of_year(question)
    assert (found and tuple(day.isoformat() for day in found)) == days
    assert names_part_of_year(question)


@pytest.mark.parametrize(
    ("question", "vague"),
    [
        ("Which contracts end in early 2027?", True),
        ("Which contracts end before mid-2027?", True),
        ("Which contracts end in spring 2027?", True),
        ("What was the revenue in the second half of January 2026?", True),
        ("Which contracts allow early termination?", False),
        ("Which payments fall due in March 2027?", False),
        ("How many spring mattresses were sold in 2026?", False),
    ],
)
def test_times_without_a_first_and_last_day(question: str, vague: bool) -> None:
    assert is_vague(question) is vague


@pytest.mark.parametrize(
    ("question", "listed"),
    [
        ("How many orders were placed in January and March 2026?", True),
        ("How many orders were placed in 2026 and 2028?", True),
        ("How many orders were placed between January and March 2026?", False),
        ("How many orders were placed in March, 2026?", False),
    ],
)
def test_dates_listed_are_no_range(question: str, listed: bool) -> None:
    assert lists_dates(question) is listed

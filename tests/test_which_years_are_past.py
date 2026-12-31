"""Only an earlier year makes a question one about the past. This year's rate, or form
2040, used to put a replaced policy first (ARCHIVED_DOCUMENT_PENALTY was left out)."""

from __future__ import annotations

import datetime

import pytest

from api import passage_selection
from api.passage_selection import asks_about_the_past, without_recency_for_the_past
from tests.factories import make_test_settings


@pytest.fixture(autouse=True)
def _in_2026(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passage_selection, "today", lambda: datetime.date(2026, 5, 4))


@pytest.mark.parametrize(
    ("question", "past"),
    [
        ("What is the mileage rate in 2026?", False),
        ("Which rate goes on form 2040?", False),
        ("What will leave be in 2027?", False),
        ("What was the mileage rate in 2025?", True),
        ("What did membership cost in 1998?", True),
        ("How did the rate change from 2024 to 2026?", True),
        ("What was the previous rate in 2026?", True),
    ],
)
def test_only_an_earlier_year_is_the_past(question: str, past: bool) -> None:
    assert asks_about_the_past(question) is past


def test_the_year_is_looked_up_at_each_question(monkeypatch: pytest.MonkeyPatch) -> None:
    question = "What is the mileage rate in 2026?"
    settings = make_test_settings(archived_document_penalty=0.3)
    assert without_recency_for_the_past(settings, question) is settings
    monkeypatch.setattr(passage_selection, "today", lambda: datetime.date(2027, 1, 1))
    assert without_recency_for_the_past(settings, question).archived_document_penalty == 0

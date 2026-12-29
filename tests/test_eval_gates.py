"""What the eval gates may not let through."""

from __future__ import annotations

import pytest

from eval.answer_eval import states_fact


@pytest.mark.parametrize(
    ("answer", "fact", "states"),
    [
        ("It costs 160 euros [1].", "60 euros", False),
        ("It costs 1,160 euros [1].", "160 euros", False),
        ("You get 25 days [1].", "5 days", False),
        ("You get 2.5 days [1].", "5 days", False),
        ("There are 120 seats [1].", "12", False),
        ("It weighs 12.5 kg [1].", "12", False),
        ("There are 12 seats [1].", "12", True),
        ("There are 12, all told [1].", "12", True),
        ("The total is 12.", "12", True),
        ("It costs €60 [1].", "60", True),
        ("The 28-day limit applies [1].", "28", True),
        ("It weighs 12kg [1].", "12", True),
        ("The limit is one hundred eighty euros [1].", "eighty euros", True),
    ],
)
def test_a_fact_with_a_figure_is_matched_whole(answer: str, fact: str, states: bool) -> None:
    assert states_fact(answer, [fact]) is states

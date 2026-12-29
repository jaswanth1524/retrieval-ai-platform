"""Pass 53: figures written another way, and the other finds of a second bug hunt."""

from __future__ import annotations

import pytest

from api.reranking import RerankedChunk
from api.verify import check_sentence


def _passage(text: str, filename: str = "a.md") -> RerankedChunk:
    return RerankedChunk(
        point_id="1",
        filename=filename,
        page=1,
        section="S",
        chunk_id="c1",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


def _status(passage: str, claim: str) -> str:
    return check_sentence(claim, lambda _: [_passage(passage)]).status


@pytest.mark.parametrize(
    ("passage", "claim"),
    [
        ("2 million euros", "2,000,000 euros"),
        ("2,000,000 euros", "2 million euros"),
        ("€2.5m", "€2,500,000"),
        ("10k euros", "10,000 euros"),
        ("three million euros", "3,000,000 euros"),
        ("1,5 Mio. euros", "1,500,000 euros"),
    ],
)
def test_an_amount_in_millions_is_the_one_written_out(passage: str, claim: str) -> None:
    said = "The budget for the building project was {} in total."
    assert _status(said.format(passage), said.format(claim)) == "supported"
    assert _status(said.format(passage), said.format("7,000,000 euros")) == "numbers_differ"


@pytest.mark.parametrize(
    ("passage", "claim"),
    [("14:30", "2:30 pm"), ("2:30 p.m.", "14:30"), ("2 pm", "14:00"), ("12 am", "00:00")],
)
def test_a_time_after_noon_is_the_same_on_either_clock(passage: str, claim: str) -> None:
    said = "The weekly meeting starts at {} in the main conference room."
    assert _status(said.format(passage), said.format(claim)) == "supported"
    assert _status(said.format(passage), said.format("5:45 pm")) == "numbers_differ"


@pytest.mark.parametrize(
    ("passage", "claim"),
    [
        ("Half of the deposit is refunded", "50% of the deposit is refunded"),
        ("A quarter of the deposit is refunded", "25% of the deposit is refunded"),
        ("The filters are changed twice a year", "The filters are changed 2 times a year"),
        ("The store keeps a dozen spare laptops", "The store keeps 12 spare laptops"),
        ("The warranty lasts two and a half years", "The warranty lasts 2.5 years"),
        ("Each lunch break lasts half an hour", "Each lunch break lasts 30 minutes"),
    ],
)
def test_a_figure_said_in_a_word_is_found(passage: str, claim: str) -> None:
    rest = " under the current office policy."
    assert _status(passage + rest, claim + rest) == "supported"


def test_the_first_half_of_a_year_is_no_fifty_percent() -> None:
    passage = "Sales in the first half of the year grew in every region."
    assert _status(passage, "Sales in the first half of the year grew 50% in every region.") == (
        "numbers_differ"
    )

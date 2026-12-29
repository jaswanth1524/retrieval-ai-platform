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

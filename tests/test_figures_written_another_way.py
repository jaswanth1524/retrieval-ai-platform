"""A figure of an answer is found in its passage however either one writes it."""

from __future__ import annotations

import dataclasses
import json

import pytest

from api.calculation import TableFilter, TableQuery
from api.citation_checks import unsupported_numbers
from api.extraction import ExtractionField, parse_extraction
from api.named_rows import named_rows
from api.table_query import calculate
from api.verify import check_sentence
from tests.factories import make_test_settings
from tests.helpers.answers import passage_of


def _status(passage: str, claim: str) -> str:
    return check_sentence(claim, lambda _: [passage_of(passage)]).status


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


@pytest.mark.parametrize(
    ("passage", "claim", "status"),
    [
        # Its "5" was found in "0.5": ten times the fee passed as backed.
        ("0.5%", "5%", "numbers_differ"),
        ("2.5 %", "5 percent", "numbers_differ"),
        ("0,5 %", "5%", "numbers_differ"),
        ("5%", "5%", "supported"),
        ("five percent", "5%", "supported"),
        ("5 to 10.5%", "5%", "supported"),
        ("12.4%", "12%", "supported"),
        # As a sheet stores it.
        ("0.05", "5%", "supported"),
        ("0.15", "15%", "supported"),
    ],
)
def test_a_percentage_is_not_found_in_another_ones_decimals(
    passage: str, claim: str, status: str
) -> None:
    said = "The fee for a late payment is {} of the invoice total."
    assert _status(said.format(passage), said.format(claim)) == status


def test_a_wrong_percentage_is_named_once() -> None:
    said = "The fee for a late payment is {} of the invoice total."
    check = check_sentence(said.format("7%"), lambda _: [passage_of(said.format("5%"))])
    assert check.missing_numbers == ("7",)
    check = check_sentence(said.format("5%"), lambda _: [passage_of(said.format("0.5%"))])
    assert check.missing_numbers == ("5%",)


def test_a_non_breaking_hyphen_names_the_same_row() -> None:
    """gpt-5-mini writes "M\u2011102", and so does Word."""

    rows = "\n".join(f"Asset: M-10{n}; Site: Porto; Cost: {n}00" for n in range(1, 5))
    found = named_rows("What did M\u2011102 cost?", [passage_of(rows)])
    assert [row for _, row in found] == ["Asset: M-102; Site: Porto; Cost: 200"]


def test_a_non_breaking_hyphen_meets_the_same_condition() -> None:
    query = TableQuery("sum", "V", filters=(TableFilter("Asset", "equals", "M\u2011102"),))
    sheet = b"Asset,V\nM-101,1\nM-102,2\nM-102,3\n"
    assert calculate(query, "t.csv", sheet, make_test_settings()).value == "5"


def _extracted(reply: str) -> list[tuple[str, str | None]]:
    passages = [
        passage_of("The supplier is Acme Ltd. The total is 40 euros."),
        dataclasses.replace(passage_of("The start date is 1 May 2026."), chunk_id="c2"),
    ]
    fields = [ExtractionField(name) for name in ("Supplier", "Total", "Start date")]
    return [(each.status, each.value) for each in parse_extraction(reply, fields, passages)]


def test_a_section_number_in_a_json_reply_is_no_source() -> None:
    reply = {"Supplier": {"value": "Acme Ltd", "source": "Section 1, page 2"}}
    assert _extracted(json.dumps(reply))[0] == ("unsupported", "Acme Ltd")


def test_a_percentage_in_a_heading_backs_the_claim() -> None:
    passage = dataclasses.replace(
        passage_of("New members pay less for the first order of the season."),
        section="20% discount",
    )
    for said, status in (("20%", "supported"), ("30%", "numbers_differ")):
        claim = f"New members pay {said} less for the first order of the season [1]."
        assert check_sentence(claim, lambda _: [passage]).status == status
        assert unsupported_numbers(claim, [passage]) == (status == "numbers_differ")


def test_a_number_of_thousands_of_digits_is_no_error() -> None:
    said = "The total budget of the building project is {}."
    endless = "1" * 5000 + "k"
    assert _status(said.format(endless), said.format("5 euros")) == "numbers_differ"
    assert _status(said.format("5 euros"), said.format(endless)) in ("supported", "numbers_differ")


def test_two_and_a_half_percent_is_not_five() -> None:
    said = "The fee for a late payment is {} of the invoice total."
    passage = said.format("two and a half percent")
    assert _status(passage, said.format("5%")) == "numbers_differ"
    assert _status(passage, said.format("2.5%")) == "supported"

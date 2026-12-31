"""Pass 53: figures written another way, and the other finds of a second bug hunt."""

from __future__ import annotations

import argparse
import csv
import dataclasses
import datetime
import io
import json
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
import pytest

from api.calculation import TableFilter, TableQuery
from api.citation_checks import unsupported_numbers
from api.document_ops import held_by_another_source
from api.documents import chunking_fingerprint, parse_document_bytes
from api.extraction import ExtractionField, parse_extraction
from api.named_rows import named_rows
from api.passage_selection import asks_about_the_past
from api.reranking import RerankedChunk
from api.sitemap import SitemapPages, read_sitemap
from api.table_query import calculate
from api.url_fetch import FetchedDocument
from api.verify import check_sentence
from cli.document_commands import cmd_extract
from tests.factories import make_test_settings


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
    check = check_sentence(said.format("7%"), lambda _: [_passage(said.format("5%"))])
    assert check.missing_numbers == ("7",)
    check = check_sentence(said.format("5%"), lambda _: [_passage(said.format("0.5%"))])
    assert check.missing_numbers == ("5%",)


def test_a_non_breaking_hyphen_names_the_same_row() -> None:
    """gpt-5-mini writes "M\u2011102", and so does Word."""

    rows = "\n".join(f"Asset: M-10{n}; Site: Porto; Cost: {n}00" for n in range(1, 5))
    found = named_rows("What did M\u2011102 cost?", [_passage(rows)])
    assert [row for _, row in found] == ["Asset: M-102; Site: Porto; Cost: 200"]


def test_a_non_breaking_hyphen_meets_the_same_condition() -> None:
    query = TableQuery("sum", "V", filters=(TableFilter("Asset", "equals", "M\u2011102"),))
    sheet = b"Asset,V\nM-101,1\nM-102,2\nM-102,3\n"
    assert calculate(query, "t.csv", sheet, make_test_settings()).value == "5"


def _feed(items: str) -> bytes:
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


def _read_feed(content: bytes) -> SitemapPages:
    url = "https://example.com/feed.xml"
    page = FetchedDocument("feed.xml", content, url)
    return read_sitemap(url, lambda _: page, same_host=True, limit=10)


def test_a_page_listed_once_for_each_of_its_parts_is_fetched_once() -> None:
    """A changelog's feed links each release to "/changelog#v2": the same page, which was
    fetched and stored for every one of them."""

    found = _read_feed(
        _feed(
            "<item><link>/changelog#v2</link><pubDate>07 Dec 2026 10:00:00 GMT</pubDate></item>"
            "<item><link>/changelog#v1</link><pubDate>07 Nov 2026 10:00:00 GMT</pubDate></item>"
            "<item><link>/about</link></item>"
        )
    )
    assert found.urls == ["https://example.com/changelog", "https://example.com/about"]
    assert found.left_out == 1
    # The latest change counts, not the last one listed.
    assert found.lastmods == {"https://example.com/changelog": 1796637600.0}


def test_a_page_stored_under_a_link_to_its_part_is_still_its_own() -> None:
    identity = SimpleNamespace(content_identity=lambda *_: ("hash", "https://example.com/a#v1"))
    settings = make_test_settings()
    for url, another in (("https://example.com/a", False), ("https://example.com/b", True)):
        assert held_by_another_source(identity, settings, "a.html", url) is another  # type: ignore[arg-type]


def test_a_feed_item_with_only_a_permalink_is_listed() -> None:
    found = _read_feed(
        _feed(
            "<item><guid>https://example.com/a</guid></item>"
            '<item><guid isPermaLink="false">https://example.com/no</guid></item>'
            "<item><link>/b</link><guid>https://example.com/b?id=1</guid></item>"
            "<item><guid>tag-7</guid></item>"
        )
    )
    assert found.urls == ["https://example.com/a", "https://example.com/b"]


def _sheet(value: object, number_format: str) -> str:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Item", "Shown"])
    sheet.append(["Bolt", value])
    sheet["B2"].number_format = number_format
    out = io.BytesIO()
    book.save(out)
    return parse_document_bytes("s.xlsx", out.getvalue())[0].text.split("Shown: ")[1]


@pytest.mark.parametrize(
    ("value", "number_format", "shown"),
    [
        (7, "00000", "00007"),
        (1234, "000000", "001234"),
        (123456, "0000", "123456"),
        (7, "0", "7"),
        (-7, "000", "-007"),
        (7.5, "000", "7.5"),
        (7, "General", "7"),
    ],
)
def test_a_code_keeps_the_zeros_its_format_shows(
    value: float, number_format: str, shown: str
) -> None:
    """Part 00007 and postal code 01234 were indexed as 7 and 1234."""

    assert _sheet(value, number_format) == shown


def test_only_excel_files_are_read_again_for_it() -> None:
    settings = make_test_settings()
    changed = {chunking_fingerprint(settings, name) for name in ("a.xlsx", "a.XLSM")}
    assert len(changed) == 1
    assert chunking_fingerprint(settings, "a.csv") not in changed


@pytest.mark.parametrize(
    ("hours", "shown"), [(30, "30:00:00"), (1.5, "1:30:00"), (100.25, "100:15:00")]
)
def test_a_duration_over_a_day_reads_in_hours(hours: float, shown: str) -> None:
    """30 hours under [h]:mm:ss was indexed as "1 day, 6:00:00"."""

    assert _sheet(datetime.timedelta(hours=hours), "[h]:mm:ss") == shown


def test_a_spreadsheet_never_runs_what_a_document_said() -> None:
    """The UI's export did this already; ``docrag extract`` wrote the formula as it was."""

    rows = [
        {
            "filename": "a.md",
            "values": [
                {"field": "Name", "value": '=HYPERLINK("http://x")', "status": "found"},
                {"field": "Change", "value": "-5.5%", "status": "found"},
            ],
        }
    ]
    job = {"fields": ["Name", "Change"], "rows": rows, "state": "done"}
    with patch("cli.document_commands.follow_extraction", return_value=job):
        out = io.StringIO()
        client = SimpleNamespace(start_extraction=lambda *_: {"extraction_id": "1"})
        args = argparse.Namespace(field=["Name", "Change"], doc=["a.md"], poll=0, format="csv")
        assert cmd_extract(client, args, out) == 0  # type: ignore[arg-type]
    written = list(csv.reader(io.StringIO(out.getvalue())))[1]
    assert written[:3] == ["a.md", '\'=HYPERLINK("http://x")', "-5.5%"]


@pytest.mark.parametrize(
    ("question", "past"),
    [
        ("How old must I be to join?", False),
        ("Can a 16-year-old use the saw?", False),
        ("May people 65 or older join for free?", False),
        ("Do I need the original receipt?", False),
        ("Is prior approval needed before booking?", False),
        ("Whom do I tell prior to travelling?", False),
        ("What was the old policy?", True),
        ("What did the older version say?", True),
        ("What was the original rule?", True),
        ("How old was the old policy?", True),
        ("What did the 2019 policy say?", True),
    ],
)
def test_an_age_or_an_original_receipt_is_no_question_about_the_past(
    question: str, past: bool
) -> None:
    """Such a question lost what keeps archived documents behind the current ones."""

    assert asks_about_the_past(question) is past


def _extracted(reply: str) -> list[tuple[str, str | None]]:
    passages = [
        _passage("The supplier is Acme Ltd. The total is 40 euros."),
        dataclasses.replace(_passage("The start date is 1 May 2026."), chunk_id="c2"),
    ]
    fields = [ExtractionField(name) for name in ("Supplier", "Total", "Start date")]
    return [(each.status, each.value) for each in parse_extraction(reply, fields, passages)]


ALL_FOUND = [("found", "Acme Ltd"), ("found", "40 euros"), ("found", "1 May 2026")]


@pytest.mark.parametrize("cited", ['"[1]"', '"1"', '["1"]', '"Source 1"', "1", "[1]"])
@pytest.mark.parametrize("key", ["source", "sources", "citation", "citations"])
def test_a_json_reply_may_name_its_source_in_any_way(key: str, cited: str) -> None:
    """Only a bare number counted: the value was marked as backed by nothing."""

    reply = {
        name: {"value": said, key: json.loads(cited)}
        for name, said in (("Supplier", "Acme Ltd"), ("Total", "40 euros"))
    }
    assert _extracted(json.dumps(reply))[:2] == ALL_FOUND[:2]


def test_a_section_number_in_a_json_reply_is_no_source() -> None:
    reply = {"Supplier": {"value": "Acme Ltd", "source": "Section 1, page 2"}}
    assert _extracted(json.dumps(reply))[0] == ("unsupported", "Acme Ltd")


@pytest.mark.parametrize(
    "reply",
    [
        "| Field | Value |\n|---|---|\n| Supplier | Acme Ltd [1] |\n| **Total** | 40 euros [1] |\n"
        "| Start date | 1 May 2026 [2] |",
        "| Field | Value | Source |\n|:--|:--|--|\n| Supplier | Acme Ltd | [1] |\n"
        "| Total | 40 euros | [1] |\n| Start date | 1 May 2026 | [2] |",
        '[{"field": "Supplier", "value": "Acme Ltd", "source": 1}, {"field": "Total", "value": '
        '"40 euros", "source": 1}, {"name": "start_date", "value": "1 May 2026", "source": 2}]',
        '{"fields": [{"field": "Supplier", "value": "Acme Ltd", "source": 1}, {"field": "Total", '
        '"value": "40 euros", "source": 1}, {"field": "Start date", "value": "1 May 2026 [2]"}]}',
    ],
)
def test_a_table_or_a_list_of_fields_is_read(reply: str) -> None:
    """Every field read as "not found"."""

    assert _extracted(reply) == ALL_FOUND


@pytest.mark.parametrize(
    "said",
    ["N/A", "n/a.", "None", "Not specified", "not mentioned", "Unknown", "-", "Not stated [1]"],
)
def test_a_field_said_to_be_missing_is_not_a_value(said: str) -> None:
    """The table showed "N/A" as what the document says, with no source."""

    assert _extracted(f"Supplier: {said}")[0] == ("not_found", None)


def test_none_with_its_source_is_a_value() -> None:
    assert _extracted("Supplier: None [1]")[0] == ("found", "None")
    assert _extracted("Supplier: Unknown Pleasures Ltd [1]")[0][0] == "found"


def test_the_comma_between_two_citations_is_no_part_of_the_value() -> None:
    assert _extracted("Total: 40 euros [1], [2]")[1] == ("found", "40 euros")
    # 50 is in no passage.
    assert _extracted("Total: 40, or 50 [1]")[1] == ("not_in_source", "40, or 50")


@pytest.mark.parametrize(
    "reply",
    [
        "| Supplier | Total | Start date |\n|---|---|---|\n"
        "| Acme Ltd [1] | 40 euros [1] | 1 May 2026 [2] |",
        "| Document | Supplier | Total | Start date |\n|---|---|---|---|\n"
        "| a.md | Acme Ltd [1] | 40 euros [1] | 1 May 2026 [2] |",
        "| Field | Value | Source |\n|---|---|---|\n| Supplier | Acme Ltd | 1 |\n"
        "| Total | 40 euros | 1 |\n| Start date | 1 May 2026 | Source 2 |",
        "| Supplier | Acme Ltd [1] |\n|---|---|\n| Total | 40 euros [1] |\n"
        "| Start date | 1 May 2026 [2] |",
    ],
)
def test_a_table_is_read_whichever_way_it_lies(reply: str) -> None:
    """With the fields as columns, Supplier was "Total Start date"."""

    assert _extracted(reply) == ALL_FOUND


def test_a_percentage_in_a_heading_backs_the_claim() -> None:
    passage = dataclasses.replace(
        _passage("New members pay less for the first order of the season."), section="20% discount"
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


def test_not_available_with_its_source_is_a_value() -> None:
    """ "Parking: not available" can be what the document says."""

    for said in ("Not available", "Not applicable", "Not provided"):
        assert _extracted(f"Supplier: {said} [1]")[0] == ("found", said)
        assert _extracted(f"Supplier: {said}")[0] == ("not_found", None)
    assert _extracted("Supplier: Not specified [1]")[0] == ("not_found", None)


def test_older_than_a_year_is_a_question_about_the_past() -> None:
    assert asks_about_the_past("Which policies are older than 2019?")
    assert not asks_about_the_past("Is anyone older than 65 exempt?")


def test_two_and_a_half_percent_is_not_five() -> None:
    said = "The fee for a late payment is {} of the invoice total."
    passage = said.format("two and a half percent")
    assert _status(passage, said.format("5%")) == "numbers_differ"
    assert _status(passage, said.format("2.5%")) == "supported"


def test_a_duration_keeps_its_fraction_of_a_second() -> None:
    assert _sheet(datetime.timedelta(seconds=83.45), "[mm]:ss.00") == "0:01:23.45"

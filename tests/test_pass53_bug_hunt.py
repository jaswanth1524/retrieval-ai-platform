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

from api.document_ops import held_by_another_source
from api.documents import chunking_fingerprint, parse_document_bytes
from api.extraction import ExtractionField, parse_extraction
from api.passage_selection import asks_about_the_past
from api.sitemap import SitemapPages, read_sitemap
from api.url_fetch import FetchedDocument
from cli.document_commands import cmd_extract
from tests.factories import make_test_settings
from tests.helpers.answers import passage_of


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
        passage_of("The supplier is Acme Ltd. The total is 40 euros."),
        dataclasses.replace(passage_of("The start date is 1 May 2026."), chunk_id="c2"),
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


def test_not_available_with_its_source_is_a_value() -> None:
    """ "Parking: not available" can be what the document says."""

    for said in ("Not available", "Not applicable", "Not provided"):
        assert _extracted(f"Supplier: {said} [1]")[0] == ("found", said)
        assert _extracted(f"Supplier: {said}")[0] == ("not_found", None)
    assert _extracted("Supplier: Not specified [1]")[0] == ("not_found", None)


def test_older_than_a_year_is_a_question_about_the_past() -> None:
    assert asks_about_the_past("Which policies are older than 2019?")
    assert not asks_about_the_past("Is anyone older than 65 exempt?")


def test_a_duration_keeps_its_fraction_of_a_second() -> None:
    assert _sheet(datetime.timedelta(seconds=83.45), "[mm]:ss.00") == "0:01:23.45"

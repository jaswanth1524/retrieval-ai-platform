"""Spreadsheets read with what their cells mean: a title row, percentages, currencies, codes
and durations."""

from __future__ import annotations

import datetime
import io
from typing import Any

import openpyxl
import pytest

from api.documents import (
    CHUNKER_VERSION,
    PARSER_REVISIONS,
    chunking_fingerprint,
    parse_document_bytes,
)
from api.parsers.common import EmptyDocumentError, collect_parse_warnings, looks_numeric
from tests.factories import make_test_settings


def _read(name: str, content: bytes, **settings: Any) -> list[tuple[str, str]]:
    sections = parse_document_bytes(name, content, make_test_settings(**settings))
    return [(section.section, section.text) for section in sections]


def _xlsx(fill: Any) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    fill(book.active)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _rows(*rows: list[Any]) -> bytes:
    def fill(sheet: Any) -> None:
        for row in rows:
            sheet.append(row)

    return _xlsx(fill)


def test_a_title_row_is_not_the_header() -> None:
    csv = b"Sales report 2026,,\n,,\nRegion,Q1,Q2\nNorth,10,20\nSouth,5,7\n"
    rows = "Region: North; Q1: 10; Q2: 20\nRegion: South; Q1: 5; Q2: 7"
    assert _read("t.csv", csv) == [("Sales report 2026 · Rows 4-5", rows)]
    book = _rows(
        ["Sales report 2026"], [], ["Region", "Q1", "Q2"], ["North", 10, 20], ["South", 5, 7]
    )
    assert _read("t.xlsx", book) == [("Sheet · Sales report 2026 · Rows 4-5", rows)]


def test_title_rows_the_label_cannot_hold_are_text_of_their_own() -> None:
    csv = b"Sales report,,\nAll figures in thousands,,\nRegion,Q1,Q2\nNorth,10,20\n"
    assert _read("t.csv", csv) == [
        ("Title", "Sales report\nAll figures in thousands"),
        ("Sales report · Rows 4-4", "Region: North; Q1: 10; Q2: 20"),
    ]


def test_a_title_over_two_columns_needs_numbers_under_the_header() -> None:
    assert _read("p.csv", b"Price list,\nItem,Price\nPen,2\nInk,3.50\n") == [
        ("Price list · Rows 3-4", "Item: Pen; Price: 2\nItem: Ink; Price: 3.50")
    ]


@pytest.mark.parametrize(
    "csv",
    [
        b"name,\nAnna,Lee\nBen,Cole\n",  # a header with an unnamed column
        b"name,,\nAnna,30,x\nBen,41,y\n",  # numbers where a header would be
        b",sales\nNorth,1\nSouth,2\n",  # pandas' unnamed first column
        b"Form,\nName,Anna\nCity,Oslo\n",  # a form of names and values
        b"Only a title,,\nRegion,Q1,Q2\n",  # no rows under it
    ],
)
def test_anything_less_clear_is_read_as_before(csv: bytes) -> None:
    from api.parsers.common import split_title_rows

    records = [
        (number, line.split(",")) for number, line in enumerate(csv.decode().splitlines(), 1)
    ]
    assert split_title_rows(records) == ([], records)


def test_numbers_are_told_from_names() -> None:
    assert all(looks_numeric(text) for text in ("-5", "25%", "$1,200.30", "12 EUR", "3.5"))
    assert not any(looks_numeric(text) for text in ("Jan 2026", "Q1", "", "%", "1 2"))


@pytest.mark.parametrize(
    ("value", "number_format", "shown"),
    [
        (0.25, "0%", "25%"),
        (0.075, "0%", "7.5%"),  # never rounded to what the format shows
        (0.07, "0.00%", "7%"),
        (1.0, "0%", "100%"),
        (1200.3, '"$"#,##0.00', "$1200.30"),
        (-40, "$#,##0", "-$40"),
        (15, "#,##0.00\\ [$€-407]", "15 €"),
        (15, "[$£-809]#,##0", "£15"),
        (99, '#,##0 "EUR"', "99 EUR"),
        (99, "[$USD] #,##0", "USD 99"),
        (99, "[$-409]#,##0", "99"),  # a language, not a currency
        (99, '0 "%"', "99"),  # a percent sign as text multiplies nothing
        (0.5, "General", "0.5"),
        (3.0, "0.00", "3"),
    ],
)
def test_a_number_keeps_the_sign_its_format_shows(
    value: float, number_format: str, shown: str
) -> None:
    def fill(sheet: Any) -> None:
        sheet.append(["Item", "Share"])
        sheet.append(["Rent", value])
        sheet["B2"].number_format = number_format

    assert _read("s.xlsx", _xlsx(fill)) == [("Sheet · Row 2", f"Item: Rent; Share: {shown}")]


def test_formulas_saved_without_a_value_are_warned_about() -> None:
    content = _rows(["Item", "Price", "Total"], ["Pen", 2, "=B2*2"], ["Ink", 3, "=B3*2"])
    with collect_parse_warnings() as warnings:
        assert _read("f.xlsx", content)[0][1] == "Item: Pen; Price: 2\nItem: Ink; Price: 3"
    assert any(warning.startswith("2 formula(s) in 'f.xlsx'") for warning in warnings)
    with pytest.raises(EmptyDocumentError, match="formulas have no saved values"):
        _read("g.xlsx", _rows(["=1+1"], ["=2+2"]))


def test_only_the_changed_types_have_another_fingerprint() -> None:
    settings = make_test_settings()
    plain = chunking_fingerprint(settings)
    for name in ("a.pdf", "a.md", "a.txt", "a.json", "a.ipynb", "a.srt", "a"):
        assert chunking_fingerprint(settings, name) == plain
    # Types of one revision share a fingerprint (which types: tests/test_parser_revisions.py).
    marks = {
        revision: {
            chunking_fingerprint(settings, f"A{kind.upper()}")
            for kind, of_kind in PARSER_REVISIONS.items()
            if of_kind == revision
        }
        for revision in set(PARSER_REVISIONS.values())
    }
    assert all(len(each) == 1 for each in marks.values())
    assert len(set.union(*marks.values())) == len(marks)
    assert chunking_fingerprint(settings, "a.docx") != plain
    assert CHUNKER_VERSION == 11  # the whole corpus is not re-embedded for these


def test_an_index_from_before_lists_only_the_changed_types_as_stale() -> None:
    from api.document_ops import staleness
    from api.repository import DocumentMetadata

    settings = make_test_settings()
    before = DocumentMetadata(
        chunk_count=1,
        page_count=1,
        byte_size=None,
        uploaded_at=None,
        chunker_version=CHUNKER_VERSION,
        chunking_fingerprints=frozenset({chunking_fingerprint(settings)}),
    )
    is_stale = staleness(settings, object())
    names = ["a.pdf", "b.docx", "c.md", "d.XLSX"]
    assert [name for name in names if is_stale(name, before)] == ["b.docx", "d.XLSX"]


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


def test_a_duration_keeps_its_fraction_of_a_second() -> None:
    assert _sheet(datetime.timedelta(seconds=83.45), "[mm]:ss.00") == "0:01:23.45"

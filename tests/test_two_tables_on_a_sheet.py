"""Two tables on one sheet are two: the second one's rows aren't read under the first one's
names, nor added to its figures. Where nothing says so for sure, no figure is given."""

from __future__ import annotations

import io
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.table import Table as ExcelTable

from api.calculation import TableQuery
from api.documents import parse_document_bytes
from api.table_query import TableQueryError, calculate
from tests.factories import make_test_settings
from tests.samples import odf_bytes, ods_row

Rows = list[list[Any]]
FIRST: Rows = [["Region", "Q1"], ["North", 10], ["South", 12]]
SECOND: Rows = [["Product", "Price"], ["Pump", 5]]


def _xlsx(rows: Rows, *, bold: tuple[int, ...] = (), tables: tuple[str, ...] = ()) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in rows:
        sheet.append(row)
    for number in bold:
        for cell in sheet[number]:
            cell.font = Font(bold=True)
    for at, ref in enumerate(tables):
        sheet.add_table(ExcelTable(displayName=f"T{at}", ref=ref))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _csv(rows: Rows, separator: str = ",") -> bytes:
    return "\n".join(separator.join(map(str, row)) for row in rows).encode()


def _ods(rows: Rows) -> bytes:
    body = "".join(ods_row(*map(str, row)) if row else ods_row("") for row in rows)
    return odf_bytes("spreadsheet", f'<table:table table:name="Data">{body}</table:table>')


FILES = {
    "a.xlsx": _xlsx,
    "a.csv": _csv,
    "a.tsv": lambda rows: _csv(rows, "\t"),
    "a.ods": _ods,
}


def _figure(name: str, content: bytes, column: str | None, **query: Any) -> str | None:
    asked = TableQuery(operation="sum" if column else "count", column=column, **query)
    return calculate(asked, name, content, make_test_settings()).value


def _sections(content: bytes) -> list[tuple[str, str]]:
    return [(each.section, each.text) for each in parse_document_bytes("a.xlsx", content)]


@pytest.mark.parametrize(
    "marks", [{"bold": (1, 5)}, {"tables": ("A1:B3", "A5:B6")}, {"tables": ("A5:B6",)}]
)
def test_an_excel_sheets_second_table_has_its_own_names_and_figures(marks: Any) -> None:
    content = _xlsx([*FIRST, [], *SECOND], **marks)
    assert _sections(content) == [
        ("Data · Rows 2-3", "Region: North; Q1: 10\nRegion: South; Q1: 12"),
        ("Data · Row 6", "Product: Pump; Price: 5"),
    ]
    assert _figure("a.xlsx", content, "Q1") == "22"
    assert _figure("a.xlsx", content, "Q1", sheet="Data") == "22"
    assert _figure("a.xlsx", content, "Price", sheet="Data (rows 5-6)") == "5"
    # Which rows, of a sheet that holds two tables?
    with pytest.raises(TableQueryError, match=r"'Data' holds 2 tables"):
        _figure("a.xlsx", content, None, sheet="Data")


@pytest.mark.parametrize("name", FILES)
def test_no_figure_when_a_second_table_only_seems_to_be_there(name: str) -> None:
    content = FILES[name]([*FIRST, [], *SECOND])
    for column in ("Q1", None):
        query = {} if column else {"sheet": None}
        with pytest.raises(TableQueryError, match=r"second table|another table|Name the sheet"):
            _figure(name, content, column, **query)


def test_a_second_table_is_named_in_the_refusal() -> None:
    with pytest.raises(TableQueryError, match=r"row 5 \('Product', 'Price'\)"):
        _figure("a.csv", _csv([*FIRST, [], *SECOND]), "Q1")


def test_a_second_table_without_formats_is_still_read_under_its_own_names() -> None:
    assert _sections(_xlsx([*FIRST, [], ["Products 2026"], *SECOND])) == [
        ("Data · Rows 2-3", "Region: North; Q1: 10\nRegion: South; Q1: 12"),
        ("Data · Products 2026 · Row 7", "Product: Pump; Price: 5"),
    ]


ONE_TABLE = {
    "a total": [["Total", 22]],
    "a total and an average": [["Total", 22], ["Average", 11]],
    "a source": [["Source: ministry of labour"]],
    "a note": [["Prepared by", "Ann"]],
    "notes": [["Prepared by", "Ann"], ["Checked by", "Ben"]],
    "another group": [["West", 0]],
    "a gap in the numbers": [["West", "n/a"], ["East", 0]],
    "a word for no number": [["West", "not reported"], ["East", 0]],
    "a remark": [["West", "see note 3"], ["East", 0]],
}


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("more", ONE_TABLE)
def test_what_follows_a_blank_row_is_mostly_the_same_table(name: str, more: str) -> None:
    content = FILES[name]([*FIRST, [], *ONE_TABLE[more]])
    assert _figure(name, content, "Q1") == "22"


def test_a_week_without_a_figure_is_a_row_among_weeks() -> None:
    rows: Rows = [["Week", "Units"], ["Week 1", 4], ["Week 2", 5], [], ["Week 3", "strike"]]
    assert _figure("a.csv", _csv([*rows, ["Week 4", 6]]), "Units") == "15"


@pytest.mark.parametrize(
    "more",
    [
        # A year over amounts, a remark among the numbers, a name of the first table again.
        [["Site", "2025"], ["Pump", 5], ["Hose", 7]],
        [["Site", "Weight"], ["Pump", "see note 3"], ["Hose", 7], ["Tap", 2]],
        [["Note", "all in euro"], [], ["Site", "Q1"], ["Pump", 5]],
    ],
)
def test_a_second_table_is_seen_whatever_its_names_and_gaps_are(more: Rows) -> None:
    with pytest.raises(TableQueryError, match="second table"):
        _figure("a.csv", _csv([*FIRST, [], *more]), "Q1")


def test_excel_tables_side_by_side_are_read_apart() -> None:
    rows: Rows = [
        ["Budget"],
        ["Region", "Q1", "checked", "Product", "Price"],
        ["North", 10, "yes", "Pump", 5],
        ["South", 12, None, "Hose", 7],
        ["Total", 22, None, "Tap", 2],
        [None, None, None, "Bend", 1],
        [],
        ["Written by Ann"],
    ]
    content = _xlsx(rows, tables=("A2:B5", "D2:E6"))
    assert _figure("a.xlsx", content, "Price") == "15"
    assert _figure("a.xlsx", content, "Q1") == "22"
    text = "\n".join(text for _, text in _sections(content))
    assert "Region: North; Q1: 10; checked: yes\n" in text
    assert "Product: Bend; Price: 1" in text and "Written by Ann" in text


def test_lines_above_an_excel_table_are_not_its_names() -> None:
    rows: Rows = [["Company", "Acme"], ["Year", 2026], [], *FIRST]
    content = _xlsx(rows, tables=("A4:B6",))
    assert _figure("a.xlsx", content, "Q1") == "22"
    assert _sections(content)[0] == ("Data · Row 2", "Company: Year; Acme: 2026")


def test_an_excel_table_with_a_blank_row_and_words_in_it_is_one() -> None:
    rows = [*FIRST, [], ["West", "closed for repairs"], ["East", 3]]
    assert _figure("a.xlsx", _xlsx(rows, tables=("A1:B6",)), "Q1") == "25"


REMARKS: Rows = [[], ["West", "closed for repairs"], ["East", 3]]


def _yellow_or_bold(rows: Rows, *, bold: bool) -> bytes:
    book = load_workbook(io.BytesIO(_xlsx(rows)))
    for cell in book.active[5]:
        cell.font = Font(bold=bold)
        cell.fill = PatternFill("solid", fgColor="FFFF00")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_a_marked_row_with_a_remark_never_ends_a_sum_early() -> None:
    # A figure of the rows above it would be 22, and wrong: 25, or none.
    for bold in (False, True):
        with pytest.raises(TableQueryError, match="another table"):
            _figure("a.xlsx", _yellow_or_bold([*FIRST, *REMARKS], bold=bold), "Q1")


def test_two_remarks_in_a_row_never_end_a_sum_early() -> None:
    rows: Rows = [["Region", "Q1", "Q2"], ["North", 10, 1], ["South", 12, 2], []]
    more: Rows = [["West", "closed for repairs", "not counted yet"], ["East", 3, 4]]
    with pytest.raises(TableQueryError, match="another table"):
        _figure("a.xlsx", _xlsx([*rows, *more]), "Q1")


def test_a_hidden_row_is_no_blank_row() -> None:
    rows: Rows = [*FIRST, ["Hidden", 99], *REMARKS[1:]]
    book = load_workbook(io.BytesIO(_xlsx(rows)))
    book.active.row_dimensions[4].hidden = True
    out = io.BytesIO()
    book.save(out)
    assert _figure("a.xlsx", out.getvalue(), "Q1") == "25"
    body = [ods_row(*map(str, row)) for row in rows]
    body[3] = body[3].replace("<table:table-row", '<table:table-row table:visibility="collapse"', 1)
    table = f'<table:table table:name="Data">{"".join(body)}</table:table>'
    assert _figure("a.ods", odf_bytes("spreadsheet", table), "Q1") == "25"


def test_a_column_of_gaps_does_not_take_another_tables_numbers() -> None:
    rows: Rows = [["Region", "Price", "Hours"], ["Lamp", "-", 4], [], ["Customer", "Q1", "Owner"]]
    with pytest.raises(TableQueryError, match="second table"):
        _figure("a.csv", _csv([*rows, ["North", 199, "open"]]), "Price")


def test_a_bold_row_with_an_amount_like_a_year_never_ends_a_sum_early() -> None:
    content = _xlsx([*FIRST, [], ["Oslo", 2041], ["Lamp", 7]], bold=(1, 5))
    with pytest.raises(TableQueryError, match="another table"):
        _figure("a.xlsx", content, "Q1")


def test_a_second_table_with_as_many_remarks_as_numbers_is_seen() -> None:
    more: Rows = [["Site", "Hours"], ["West", "see note 3"], ["Desk", 166]]
    with pytest.raises(TableQueryError, match="second table"):
        _figure("a.csv", _csv([*FIRST, [], *more]), "Q1")

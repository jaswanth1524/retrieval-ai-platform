"""A table's merged title and two-row header, read alike in every file type."""

from __future__ import annotations

import io
from typing import Any

import docx
import openpyxl
import pytest
from pptx import Presentation
from pptx.util import Inches

from api.calculation import TableQuery
from api.documents import chunking_fingerprint, parse_document_bytes
from api.parsers import pdf as pdf_parser
from api.table_query import calculate
from tests.factories import make_test_settings
from tests.samples import odf_bytes

HEADED = {
    "no title": ([], []),
    "a title": ([["Sales 2026"]], []),
    "a title merged across": ([["Sales 2026"]], [(1, 1, 5)]),
    "a merged title and a blank row": ([["Sales 2026"], []], [(1, 1, 5)]),
    "two merged titles": ([["Sales 2026"], ["In thousands"]], [(1, 1, 5), (2, 1, 5)]),
}


SUBHEADS = [
    ["Region", "Q1", "", "Q2", ""],
    ["", "Plan", "Actual", "Plan", "Actual"],
]


FIGURES = [["North", 10, 12, 5, 6], ["South", 20, 21, 7, 8]]


def _headed_xlsx(rows: list[list[Any]], across: list[tuple[int, int, int]], top: int) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append([cell if cell != "" else None for cell in row])
    for row_number, first, last in across:
        sheet.merge_cells(
            start_row=row_number, end_row=row_number, start_column=first, end_column=last
        )
    if top:
        sheet.merge_cells(start_row=top, end_row=top + 1, start_column=1, end_column=1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _headed_ods(rows: list[list[Any]], across: list[tuple[int, int, int]], top: int) -> bytes:
    spans = {(row, first): last - first + 1 for row, first, last in across}
    body = ""
    for number, row in enumerate(rows, start=1):
        body += "<table:table-row>"
        covered = 0
        for column, cell in enumerate(row or [""], start=1):
            if covered:
                covered -= 1
                body += "<table:covered-table-cell/>"
                continue
            if top and (number, column) == (top + 1, 1):
                body += "<table:covered-table-cell/>"
                continue
            wide = spans.get((number, column), 1)
            covered = wide - 1 if len(row) > 1 else 0
            attributes = f' table:number-columns-spanned="{wide}"' if wide > 1 else ""
            if top and (number, column) == (top, 1):
                attributes += ' table:number-rows-spanned="2"'
            text = f"<text:p>{cell}</text:p>" if cell != "" else ""
            body += f"<table:table-cell{attributes}>{text}</table:table-cell>"
        body += "</table:table-row>"
    return odf_bytes("spreadsheet", f'<table:table table:name="Sheet">{body}</table:table>')


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
@pytest.mark.parametrize("above", list(HEADED))
def test_a_two_row_header_is_read_under_any_title(above: str, make: Any) -> None:
    """A title merged across the table went into every column's name, and the "Plan" and
    "Actual" under a merged "Q1" were lost below any title."""

    titles, across = HEADED[above]
    top = len(titles) + 1
    rows = [*titles, *SUBHEADS, *FIGURES]
    content = make(rows, [*across, (top, 2, 3), (top, 4, 5)], top)
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, content)
    assert sections[-1].text == (
        "Region: North; Q1 Plan: 10; Q1 Actual: 12; Q2 Plan: 5; Q2 Actual: 6\n"
        "Region: South; Q1 Plan: 20; Q1 Actual: 21; Q2 Plan: 7; Q2 Actual: 8"
    )
    assert f"Rows {top + 2}-{top + 3}" in sections[-1].section
    assert ("Sales 2026" in sections[-1].section) is bool(titles)
    query = TableQuery(operation="sum", column="Q1 Actual")
    assert calculate(query, name, content, make_test_settings()).value == "33"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_merged_title_is_not_part_of_a_plain_header(make: Any) -> None:
    rows = [["Sales 2026"], ["Region", "Plan", "Actual"], ["North", 10, 12], ["South", 20, 21]]
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, make(rows, [(1, 1, 3)], 0))
    assert sections[-1].text.splitlines()[0] == "Region: North; Plan: 10; Actual: 12"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_wide_merge_in_a_data_row_keeps_its_value_once(make: Any) -> None:
    rows = [["Region", "Plan", "Actual"], ["North", 10, 12], ["Closed", "", ""], ["South", 20, 21]]
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, make(rows, [(3, 1, 3)], 0))
    assert sections[-1].text.splitlines()[1] == "Region: Closed"


def _word_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    document = docx.Document()
    table = document.add_table(len(rows), len(rows[-1]))
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            table.cell(r, c).text = cell
    for top, left, bottom, right in merges:
        table.cell(top, left).merge(table.cell(bottom, right))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _slide_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    shape = slide.shapes.add_table(len(rows), len(rows[-1]), 0, 0, Inches(5), Inches(3))
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            shape.table.cell(r, c).text = cell
    for top, left, bottom, right in merges:
        shape.table.cell(top, left).merge(shape.table.cell(bottom, right))
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _html_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    start = {(top, left): (bottom, right) for top, left, bottom, right in merges}
    hidden = {
        (r, c)
        for top, left, bottom, right in merges
        for r in range(top, bottom + 1)
        for c in range(left, right + 1)
    } - set(start)
    body = ""
    for r, row in enumerate(rows):
        body += "<tr>"
        for c, cell in enumerate(row):
            if (r, c) in hidden:
                continue
            bottom, right = start.get((r, c), (r, c))
            tag = "td" if r >= len(rows) - 2 else "th"
            spans = f' rowspan="{bottom - r + 1}" colspan="{right - c + 1}"'
            body += f"<{tag}{spans}>{cell}</{tag}>"
        body += "</tr>"
    return f"<html><body><h1>Report</h1><table>{body}</table></body></html>".encode()


def _odt_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    start = {(top, left): (bottom, right) for top, left, bottom, right in merges}
    body = ""
    for r, row in enumerate(rows):
        body += "<table:table-row>"
        for c, cell in enumerate(row):
            if any(
                t <= r <= b and left <= c <= right and (r, c) != (t, left)
                for t, left, b, right in merges
            ):
                body += "<table:covered-table-cell/>"
                continue
            bottom, right = start.get((r, c), (r, c))
            body += (
                f'<table:table-cell table:number-rows-spanned="{bottom - r + 1}"'
                f' table:number-columns-spanned="{right - c + 1}">'
                f"<text:p>{cell}</text:p></table:table-cell>"
            )
        body += "</table:table-row>"
    return odf_bytes("text", f'<table:table table:name="T">{body}</table:table>')


TABLES = {
    "t.docx": _word_table,
    "t.pptx": _slide_table,
    "t.html": _html_table,
    "t.odt": _odt_table,
}


@pytest.mark.parametrize("name", list(TABLES))
@pytest.mark.parametrize("titled", [True, False])
def test_a_document_table_reads_its_merged_title_and_two_row_header(
    name: str, titled: bool
) -> None:
    """ "Q1: 10; Q1: 12" said neither which was planned nor which was actual, and a title
    merged across the table named every column."""

    rows = [
        ["Sales 2026", "", "", "", ""],
        ["Region", "Q1", "", "Q2", ""],
        ["", "Plan", "Actual", "Plan", "Actual"],
        ["North", "10", "12", "5", "6"],
        ["South", "20", "21", "7", "8"],
    ][0 if titled else 1 :]
    top = 1 if titled else 0
    merges = [(top, 1, top, 2), (top, 3, top, 4), (top, 0, top + 1, 0)]
    content = TABLES[name](rows, [*merges, (0, 0, 0, 4)] if titled else merges)
    text = "\n".join(section.text for section in parse_document_bytes(name, content))
    assert "Region: North; Q1 Plan: 10; Q1 Actual: 12; Q2 Plan: 5; Q2 Actual: 6" in text
    assert "Region: South; Q1 Plan: 20; Q1 Actual: 21; Q2 Plan: 7; Q2 Actual: 8" in text
    assert text.count("Sales 2026") == (1 if titled else 0)
    assert "Region: Region" not in text


@pytest.mark.parametrize("name", list(TABLES))
def test_a_card_under_a_merged_title_has_no_header(name: str) -> None:
    rows = [["Contact", ""], ["Email", "a@b.example"], ["Phone", "555"], ["Town", "Ely"]]
    content = TABLES[name](rows, [(0, 0, 0, 1)])
    if name == "t.html":  # as pages write them: only the title is a header
        content = content.replace(b'<th rowspan="1" colspan="1">', b"<td>")
    text = "\n".join(section.text for section in parse_document_bytes(name, content))
    assert "Email: Phone" not in text and "a@b.example: " not in text


def test_the_first_row_under_merged_headings_is_data_unless_marked_a_header() -> None:
    rows = [
        ["Name", "", "Address", ""],
        ["Ada", "Lovelace", "Mill Lane", "Ely"],
        ["Alan", "Turing", "High Street", "York"],
        ["Mary", "Shelley", "Park Road", "Bath"],
    ]
    merges = [(0, 0, 0, 1), (0, 2, 0, 3)]
    for name, make in (("t.docx", _word_table), ("t.pptx", _slide_table), ("t.odt", _odt_table)):
        text = parse_document_bytes(name, make(rows, merges))[-1].text
        assert "Name: Ada; Name: Lovelace; Address: Mill Lane; Address: Ely" in text
    marked = [rows[0], ["First", "Last", "Street", "Town"], *rows[2:]]
    text = parse_document_bytes("t.html", _html_table(marked, merges))[-1].text
    assert "Name First: Alan; Name Last: Turing; Address Street: High Street" in text


@pytest.mark.parametrize(
    "table",
    [
        "<tr><th>Hotline</th><th>555 0100</th></tr>",
        "<tr><th></th><th></th></tr><tr><td>Hotline</td><td>555 0100</td></tr>",
    ],
)
def test_an_html_table_of_one_row_keeps_its_text(table: str) -> None:
    page = f"<html><body><h1>Help</h1><p>Call us.</p><table>{table}</table></body></html>"
    text = "\n".join(section.text for section in parse_document_bytes("h.html", page.encode()))
    assert "Hotline; 555 0100" in text


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_the_first_row_of_a_sheet_under_merged_headings_is_data(make: Any) -> None:
    """Ada was made part of the column names ("Name Ada: Alan"), and a count was one
    short; so was the first line of a card."""

    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    people = [
        ["Name", "", "Address", ""],
        ["Ada", "Lovelace", "Mill Lane", "Ely"],
        ["Alan", "Turing", "High Street", "York"],
        ["Mary", "Shelley", "Park Road", "Bath"],
    ]
    content = make(people, [(1, 1, 2), (1, 3, 4)], 0)
    first = parse_document_bytes(name, content)[-1].text.splitlines()[0]
    assert first == "Name: Ada; Name: Lovelace; Address: Mill Lane; Address: Ely"
    count = calculate(TableQuery(operation="count"), name, content, make_test_settings())
    assert count.value == "3"
    card = [["Contact", ""], ["Email", "a@b.example"], ["Phone", "555"], ["Town", "Ely"]]
    text = parse_document_bytes(name, make(card, [(1, 1, 2)], 0))[-1].text
    assert text.splitlines()[0] == "Contact: Email; Contact: a@b.example"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_two_row_header_without_a_first_heading_is_still_one(make: Any) -> None:
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    below = ["Plan", "Actual", "Plan", "Actual"]
    corner = [["", "Q1", "", "Q2", ""], ["", *below], ["North", 1, 2, 3, 4], ["South", 5, 6, 7, 8]]
    text = parse_document_bytes(name, make(corner, [(1, 2, 3), (1, 4, 5)], 0))[-1].text
    assert "col1: North; Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4" in text
    figures = [["Q1", "", "Q2", ""], below, [1, 2, 3, 4], [5, 6, 7, 8]]
    text = parse_document_bytes(name, make(figures, [(1, 1, 2), (1, 3, 4)], 0))[-1].text
    assert text.splitlines()[0] == "Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4"


def _sheet(rows: list[list[Any]], merges: tuple[str, ...] = ()) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    for merge in merges:
        sheet.merge_cells(merge)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


YEAR_ROWS = [["North", 10, 20], ["South", 30, 40]]


@pytest.mark.parametrize("corner", ["Region", None])
def test_years_under_a_title_name_their_columns(corner: str | None) -> None:
    """ "Region | 2024 | 2025" under a title was read as data, for its numbers: every row
    said "Sales report: North; col2: 10", and no column was called 2025."""

    content = _sheet([["Sales report"], [corner, 2024, 2025], *YEAR_ROWS])
    text = "\n".join(section.text for section in parse_document_bytes("t.xlsx", content))
    assert f"{corner or 'col1'}: North; 2024: 10; 2025: 20" in text
    assert "Sales report:" not in text
    result = calculate(
        TableQuery(operation="sum", column="2025"), "t.xlsx", content, make_test_settings()
    )
    assert result.value == "60"


def test_years_under_merged_headings_name_their_columns() -> None:
    header = [["Region", "Sales", None], [None, 2024, 2025]]
    content = _sheet([*header, *YEAR_ROWS], ("A1:A2", "B1:C1"))
    text = "\n".join(section.text for section in parse_document_bytes("t.xlsx", content))
    assert "Region: North; Sales 2024: 10; Sales 2025: 20" in text
    word = _word_table(
        [["Region", "Sales", ""], ["", "2024", "2025"], ["North", "10", "20"], ["Ely", "3", "4"]],
        [(0, 0, 1, 0), (0, 1, 0, 2)],
    )
    text = "\n".join(section.text for section in parse_document_bytes("t.docx", word))
    assert "Region: North; Sales 2024: 10; Sales 2025: 20" in text or (
        "Region | Sales 2024 | Sales 2025" in text
    )


@pytest.mark.parametrize(
    "rows",
    [
        [["Company"], ["Founded", 1999], ["Staff", 40], ["Offices", 3]],
        [["People"], ["Ada", 1990, 2010], ["Bob", 1985, 2012]],
        [["Plots"], ["Ada", 2000, 2000], ["Bob", 1985, 12]],
    ],
    ids=["card", "rows of years", "the same number twice"],
)
def test_a_year_among_the_data_stays_data(rows: list[list[Any]]) -> None:
    """The first row holding a year isn't taken for the header and lost as a row."""

    text = "\n".join(s.text for s in parse_document_bytes("t.xlsx", _sheet(rows)))
    assert f"{rows[0][0]}: {rows[1][0]}; col2: {rows[1][1]}" in text


def test_a_pdf_table_as_rows_reads_its_title_and_two_row_header() -> None:
    """Each row said "Sales 2026: North; col2: 1", and "Plan" and "Actual" were a row."""

    block = pdf_parser._table_to_markdown(
        [
            ["Sales 2026", None, None, None, None],
            ["Region", "Q1", None, "Q2", None],
            [None, "Plan", "Actual", "Plan", "Actual"],
            ["North", "1", "2", "3", "4"],
            ["South", "5", "6", "7", "8"],
        ]
    )
    assert pdf_parser.table_block(block, rows=True).splitlines() == [
        "| Sales 2026 |",
        "| Region: North; Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4 |",
        "| Region: South; Q1 Plan: 5; Q1 Actual: 6; Q2 Plan: 7; Q2 Actual: 8 |",
    ]


def test_a_blank_heading_in_a_pdf_table_stays_one() -> None:
    """What a PDF merges isn't known: a blank after a heading alone changes nothing."""

    block = pdf_parser._table_to_markdown(
        [["Name", "", "Age"], ["Ada", "Lovelace", "36"], ["Alan", "Turing", "41"]]
    )
    assert pdf_parser.table_block(block, rows=True).splitlines() == [
        "| Name: Ada; col2: Lovelace; Age: 36 |",
        "| Name: Alan; col2: Turing; Age: 41 |",
    ]


def test_only_files_that_can_hold_a_pdf_are_reindexed_for_it() -> None:
    """With PDF_TABLE_ROWS on, every other file's fingerprint is what it was."""

    off = make_test_settings(index_email_attachments=True)
    on = make_test_settings(index_email_attachments=True, pdf_table_rows=True)
    prints = {
        name: chunking_fingerprint(on, name) for name in ("a.pdf", "a.eml", "a.rst", "b.json")
    }
    assert prints["a.rst"] == prints["b.json"] == chunking_fingerprint(on, "")
    assert prints["a.pdf"] != prints["a.rst"]
    for name, found in prints.items():
        assert found != chunking_fingerprint(off, name)

"""Spreadsheets with blank cells, merged cells and a second header row."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from api.documents import parse_document_bytes
from api.parsers.common import DocumentSection
from api.parsers.xlsx import parse_xlsx_document
from tests.factories import make_test_settings
from tests.samples import odf_bytes, ods_row, odt_bytes

BLANK_RUN = '<table:table-cell table:number-columns-repeated="2"/>'


def _parse(name: str, content: bytes) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings())


def _row(*cells: str) -> str:
    return ods_row(*cells).replace("</table:table-row>", "")


def test_a_value_after_blank_cells_stays_under_its_own_header() -> None:
    table = (
        _row("Name", "Q1", "Q2", "Total")
        + "</table:table-row>"
        + _row("Ann")
        + BLANK_RUN
        + "<table:table-cell><text:p>9</text:p></table:table-cell></table:table-row>"
    )
    (sheet,) = _parse(
        "sales.ods", odf_bytes("spreadsheet", f'<table:table table:name="S">{table}</table:table>')
    )
    assert sheet.text == "Name: Ann; Total: 9"

    (document,) = _parse("sales.odt", odt_bytes(f"<table:table>{table}</table:table>"))
    assert "Total: 9" in document.text and "Q2: 9" not in document.text


@pytest.mark.parametrize("trailing", [1, 3])
def test_trailing_blank_cells_are_still_padding(trailing: int) -> None:
    pad = f'<table:table-cell table:number-columns-repeated="{1000 * trailing}"/>'
    table = (
        _row("Name", "Role")
        + pad
        + "</table:table-row>"
        + _row("Ada", "Lead")
        + pad
        + "</table:table-row>"
    )
    (sheet,) = _parse(
        "t.ods", odf_bytes("spreadsheet", f'<table:table table:name="T">{table}</table:table>')
    )
    assert sheet.text == "Name: Ada; Role: Lead"


def _merged_xlsx() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Allowances"
    sheet.append(["Region", "City", "Rates", None])
    sheet.merge_cells("C1:D1")
    sheet.append([None, None, "Meal", "Hotel"])
    sheet.append(["Europe", "Paris", 60, 180])
    sheet.append([None, "Berlin", 55, 150])
    sheet.merge_cells("A3:A4")
    sheet.append(["Asia", "Tokyo", 70, 200])
    sheet.append(["Total", None, None, 530])
    sheet.merge_cells("A6:C6")
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _text(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


def test_xlsx_merged_cells_and_a_two_row_header() -> None:
    sections = parse_xlsx_document("t.xlsx", _merged_xlsx())
    text = _text(sections)
    assert "Region: Europe; City: Berlin; Rates Meal: 55; Rates Hotel: 150" in text
    # A data row's merge across columns keeps its value once.
    assert "Region: Total; Rates Hotel: 530" in text
    assert sections[0].section.endswith("Rows 3-6")


def test_an_xlsx_second_row_of_numbers_is_data_not_a_header() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["City", "Rates", None])
    sheet.merge_cells("B1:C1")
    sheet.append(["Paris", 60, 180])
    sheet.append(["Berlin", 55, 150])
    buffer = io.BytesIO()
    workbook.save(buffer)
    text = _text(parse_xlsx_document("n.xlsx", buffer.getvalue()))
    assert "City: Paris; Rates: 60; Rates: 180" in text

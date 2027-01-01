"""Pass 24: what real Office files hold that the parsers used to miss or repeat."""

from __future__ import annotations

import io

from openpyxl import Workbook

from api.parsers.common import DocumentSection
from api.parsers.xlsx import parse_xlsx_document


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

"""A sheet's figures read as Excel shows them, without the float's noise."""

from __future__ import annotations

from api.documents import parse_document_bytes
from tests.samples import xlsx_bytes


def test_numbers_show_the_fifteen_digits_excel_keeps() -> None:
    shown: dict[object, str] = {
        4.35 * 100: "435",
        0.1 + 0.2: "0.3",
        12.5: "12.5",
        123456789.123: "123456789.123",
        1e-7: "1e-07",
        1e20: "100000000000000000000",
        # Whole numbers (codes, card numbers) keep every digit.
        1234567890123456: "1234567890123456",
        "00420": "00420",
    }
    rows: list[list[object]] = [["Item", "Net"], *(["a", value] for value in shown)]
    text = parse_document_bytes("a.xlsx", xlsx_bytes({"S": rows}))[0].text
    assert [line.split("Net: ")[1] for line in text.split("\n")] == list(shown.values())

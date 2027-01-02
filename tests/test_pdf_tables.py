"""Tables on PDF pages, indexed once, and the numbers on a page's first and last lines."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader

from api.documents import parse_document_bytes
from api.parsers import pdf as pdf_parser
from api.parsers.pdf import strip_running_lines_keeping_first
from tests.samples import pdf_bytes

TABLE = "| City | Meal |\n| --- | --- |\n| Paris | 60 |\n| Berlin | 55 |"


def test_a_pdf_table_replaces_its_text_layer_copy_in_place() -> None:
    one_cell_a_line = "Rates\nCity\nMeal\nParis\n60\nBerlin\n55\nAfter the table."
    assert pdf_parser._place_tables(one_cell_a_line, [TABLE]) == (
        f"Rates\n\n[Table]\n{TABLE}\n\nAfter the table."
    )
    a_row_a_line = "Rates\nCity Meal\nParis 60\nBerlin 55\nAfter the table."
    assert pdf_parser._place_tables(a_row_a_line, [TABLE]) == (
        f"Rates\n\n[Table]\n{TABLE}\n\nAfter the table."
    )


def test_a_pdf_table_not_found_in_the_text_is_added_after_it() -> None:
    assert pdf_parser._place_tables("Only prose here.", [TABLE]) == (
        f"Only prose here.\n\n[Table]\n{TABLE}"
    )
    # A cell value on its own among prose is not the table.
    assert pdf_parser._place_tables("Paris\nis lovely", [TABLE]) == (
        f"Paris\nis lovely\n\n[Table]\n{TABLE}"
    )


@pytest.mark.parametrize(
    "lines",
    [
        ["Invoice No: 1042", "Invoice No: 1057", "Invoice No: 1093", "Invoice No: 1101"],
        # In step with the pages, as a book's running head is.
        ["Invoice No: 1042", "Invoice No: 1043", "Invoice No: 1044", "Invoice No: 1045"],
        ["Facture no : 1042", "Facture no : 1043", "Facture no : 1044", "Facture no : 1045"],
        ["INV-1042", "INV-1057", "INV-1093", "INV-1101"],
        ["2024-03-04", "2024-03-05", "2024-03-06", "2024-03-07"],
        ["Site report 2024-03-04", "Site report 2024-03-05"] * 2,
        ["Total: 12", "Total: 40", "Total: 7", "Total: 95"],
        ["Total due: 12", "Total due: 13", "Total due: 14", "Total due: 15"],
        ["14:00", "15:30", "16:45", "17:10"],
        ["Meeting at 14:00", "Meeting at 15:30", "Meeting at 16:45", "Meeting at 17:10"],
        ["14:00 Stand-up", "15:30 Stand-up", "16:45 Stand-up", "17:10 Stand-up"],
    ],
)
@pytest.mark.parametrize("last", [False, True])
def test_a_pdf_keeps_the_numbers_on_its_first_and_last_lines(lines: list[str], last: bool) -> None:
    # ":" and a dash inside "2024-03-04" read as what sets a page number off, so these
    # lines were taken for running footers and dropped from every page.
    names = ["Ada", "Bob", "Cy", "Dee"]
    pages = [
        f"Customer {name}\n{line}" if last else f"{line}\nCustomer {name}"
        for name, line in zip(names, lines, strict=True)
    ]
    sections = parse_document_bytes("invoices.pdf", pdf_bytes(pages))
    assert [section.text for section in sections] == pages


# What a PDF escape stands for in Helvetica's own (Standard) encoding.
_DRAWN = {"—": "\\320", "–": "\\261", "·": "\\264", "•": "\\267"}


def _pdf(pages: list[str]) -> bytes:
    for character, escape in _DRAWN.items():
        pages = [page.replace(character, escape) for page in pages]
    return pdf_bytes(pages)


@pytest.mark.parametrize(
    "footer",
    [
        "{n}",
        "- {n} -",
        "-{n}-",
        "— {n} —",
        "{n}/9",
        "{n} of 9",
        "Page {n}",
        "Page: {n}",
        "Page-{n}",
        "Page No. {n}",
        "Page No: {n}",
        "Page {n} of 9",
        "Seite {n} von 9",
        "p. {n}",
        "ACME | {n}",
        "ACME|{n}",
        "ACME - {n}",
        "ACME — {n}",
        "ACME • {n}",
        "ACME -{n}-",
        "{n} · ACME",
        "{n} | ACME",
        "{n} - ACME",
        "Page {n} | ACME",
        "ACME Handbook {n}",
        "ACME: Page {n}",
        "Handbook 2024 — Page {n}",
        "Handbook 2024—Page {n}",
        "ACME-Page {n} of 9",
        "ACME Handbook | Page {n} of 9",
        "Printed 2024-03-04 | {n}",
    ],
)
def test_a_pdf_still_loses_its_page_numbers(footer: str) -> None:
    bodies = ["Leave is 28 days.", "Pay is monthly.", "Hours are flexible.", "Notice is a month."]
    pages = [f"{body}\n{footer.format(n=n)}" for n, body in enumerate(bodies, start=1)]
    content = _pdf(pages)
    # The builder drew what the test says it did.
    assert PdfReader(io.BytesIO(content)).pages[1].extract_text() == pages[1]
    assert [s.text for s in parse_document_bytes("handbook.pdf", content)] == bodies
    headers = [f"{footer.format(n=n)}\n{body}" for n, body in enumerate(bodies, start=1)]
    assert strip_running_lines_keeping_first(headers)[0] == bodies


def _ruled_table_pdf(rows: list[list[str]], *, before: str = "", after: str = "") -> bytes:
    """A page holding a ruled table; "\\n" in a cell wraps it onto another line."""

    width, line_height, top, left = 150, 14, 700, 72
    paint: list[str] = []
    text: list[str] = []
    if before:
        text.append(f"BT /F1 12 Tf {left} {top + 20} Td ({before}) Tj ET")
    y = top
    for row in rows:
        height = line_height * max(len(cell.split("\n")) for cell in row) + 6
        for column, cell in enumerate(row):
            x = left + column * width
            paint.append(f"{x} {y - height} {width} {height} re S")
            for index, line in enumerate(cell.split("\n")):
                at = y - 12 - index * line_height
                text.append(f"BT /F1 12 Tf {x + 4} {at} Td ({line}) Tj ET")
        y -= height
    if after:
        text.append(f"BT /F1 12 Tf {left} {y - 30} Td ({after}) Tj ET")
    stream = "\n".join([*paint, *text]).encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO(b"%PDF-1.4\n")
    out.seek(0, io.SEEK_END)
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 6\n0000000000 65535 f \n")
    out.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    out.write(b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref)
    return out.getvalue()


WRAPPED = [
    ["City", "Meal allowance\nper day"],
    ["Paris and\nsuburbs", "60 euros\nmaximum"],
    ["Berlin", "55 euros"],
]


def test_a_pdf_table_with_wrapped_cells_is_indexed_once() -> None:
    pytest.importorskip("pdfplumber")
    content = _ruled_table_pdf(WRAPPED, before="Travel rates", after="Rates apply from May.")
    (section,) = parse_document_bytes("rates.pdf", content)
    assert section.text.count("euros") == 2 and section.text.count("suburbs") == 1
    assert "| Paris and suburbs | 60 euros maximum |" in section.text
    # In its place, between the lines around it.
    assert section.text.startswith("Travel rates\n\n[Table]\n| City |")
    assert section.text.endswith("Rates apply from May.")
    assert section.section == "Travel rates"


def test_a_cell_that_starts_like_another_is_still_found_when_it_wraps() -> None:
    # "Paris" is a cell of its own, and also how "Paris suburbs" starts.
    table = "| City | Meal |\n| --- | --- |\n| Paris | 60 |\n| Paris suburbs | 55 |"
    text = "Rates\nCity\nMeal\nParis\n60\nParis\nsuburbs\n55\nAfter."
    assert pdf_parser._place_tables(text, [table]) == f"Rates\n\n[Table]\n{table}\n\nAfter."


def test_prose_beside_a_pdf_table_is_never_taken_for_its_cells() -> None:
    table = "| City | Meal |\n| --- | --- |\n| Paris suburbs | 60 |\n| Berlin | 55 |"
    text = "Paris\nis lovely and its\nsuburbs\nare too."
    assert pdf_parser._place_tables(text, [table]) == f"{text}\n\n[Table]\n{table}"


def test_a_pdf_page_that_starts_with_a_table_is_not_labelled_table() -> None:
    pytest.importorskip("pdfplumber")
    rows = [["City", "Meal"], ["Paris", "60 euros"], ["Berlin", "55 euros"]]
    (section,) = parse_document_bytes("rates.pdf", _ruled_table_pdf(rows))
    assert section.text.startswith("[Table]\n| City | Meal |")
    assert section.section.startswith("City")

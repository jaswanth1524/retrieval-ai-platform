"""Pass 46: text the parsers lost, garbled or indexed twice (plan parts F and I)."""

from __future__ import annotations

import io
import sys
import types
import zipfile
from email.message import EmailMessage
from typing import Any

import pytest
from pypdf import PdfReader

import api.parsers.pdf as pdf_parser
from api.documents import parse_document_bytes
from api.parsers.common import DocumentSection, collect_parse_warnings
from api.parsers.pdf import strip_running_lines
from tests.factories import make_test_settings
from tests.samples import odf_bytes, ods_row, odt_bytes, pdf_bytes
from tests.test_pass28_formats import compound_file


def _all(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


# ---- PDF: page furniture goes, numbers that say something stay ----------------------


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
    assert strip_running_lines(headers) == bodies


# ---- PDF tables ---------------------------------------------------------------------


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


# ---- Email --------------------------------------------------------------------------


def test_a_blank_plain_part_does_not_hide_the_html_body() -> None:
    message = EmailMessage()
    message["Subject"] = "Q3 invoice"
    message["From"] = "ada@example.com"
    message.set_content(" \n\u200b\n")
    message.add_alternative("<p>Pay 4,200 euros by Friday.</p>", subtype="html")
    text = _all(parse_document_bytes("invoice.eml", bytes(message)))
    assert "Pay 4,200 euros by Friday." in text


BODY = "Café Zürich — 45 €"
_META = '<html><head><meta charset="{}"></head><body><p>{}</p></body></html>'


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain", BODY.encode()),
        ("text/plain", BODY.encode("cp1252")),
        ("text/plain; charset=us-ascii", BODY.encode()),
        ("text/html", f"<p>{BODY}</p>".encode()),
        ("text/html", _META.format("windows-1252", BODY).encode("cp1252")),
        ("text/html", _META.format("iso-8859-1", BODY).encode("cp1252")),
        # A codec of Python's that decodes nothing.
        ("text/html", _META.format("undefined", BODY).encode()),
    ],
)
def test_an_email_body_without_a_usable_charset_is_read(content_type: str, body: bytes) -> None:
    raw = (
        b"Subject: Lunch\nFrom: ada@example.com\nMIME-Version: 1.0\n"
        b"Content-Type: " + content_type.encode() + b"\nContent-Transfer-Encoding: 8bit\n\n" + body
    )
    assert BODY in _all(parse_document_bytes("lunch.eml", raw))
    mailbox = b"From ada@example.com Mon Jan  1 09:00:00 2024\n" + raw + b"\n"
    assert BODY in _all(parse_document_bytes("lunch.mbox", mailbox))


def test_a_declared_email_charset_is_still_followed() -> None:
    raw = (
        b"Subject: Leave\nMIME-Version: 1.0\nContent-Type: text/plain; charset=koi8-r\n"
        b"Content-Transfer-Encoding: 8bit\n\n" + "Отпуск 28 дней".encode("koi8-r")
    )
    assert "Отпуск 28 дней" in _all(parse_document_bytes("leave.eml", raw))


def test_an_outlook_html_body_is_read_in_the_charset_it_declares() -> None:
    def message(html: bytes) -> bytes:
        return compound_file({"__substg1.0_0037001E": b"Lunch", "__substg1.0_10130102": html})

    declared = _META.format("windows-1252", BODY).encode("cp1252")
    assert BODY in _all(parse_document_bytes("lunch.msg", message(declared)))
    assert BODY in _all(parse_document_bytes("u.msg", message(f"<p>{BODY}</p>".encode())))
    # One that reads as binary costs the body its text, never the message.
    binary = message(b"<p>" + b"\x01\x02\x03\x04" * 200 + b"</p>")
    assert "Subject: Lunch" in _all(parse_document_bytes("b.msg", binary))


# ---- OpenDocument tables ------------------------------------------------------------


def _cell(text: str, attributes: str = "", inner: str = "") -> str:
    said = f"<text:p>{text}</text:p>" if text else ""
    return f"<table:table-cell {attributes}>{inner}{said}</table:table-cell>"


def _covered(columns: int = 1) -> str:
    return f'<table:covered-table-cell table:number-columns-repeated="{columns}"/>'


def _row(*cells: str, attributes: str = "") -> str:
    return f"<table:table-row {attributes}>{''.join(cells)}</table:table-row>"


DOWN_2 = 'table:number-rows-spanned="2"'


def _ods(*rows: str, columns: str = "") -> str:
    body = f'<table:table table:name="T">{columns}{"".join(rows)}</table:table>'
    content = odf_bytes("spreadsheet", body)
    return _all(parse_document_bytes("t.ods", content, make_test_settings()))


def test_a_comment_on_an_ods_cell_is_not_its_value() -> None:
    comment = "<office:annotation><text:p>ask finance before using</text:p></office:annotation>"
    assert (
        _ods(
            _row(_cell("Item"), _cell("Price", inner=comment)),
            _row(_cell("Bolt"), _cell("42")),
            _row(_cell("Nut"), _cell("7", inner=comment)),
        )
        == "Item: Bolt; Price: 42\nItem: Nut; Price: 7"
    )


def test_an_ods_cell_merged_down_gives_each_row_its_value() -> None:
    assert (
        _ods(
            ods_row("Region", "City", "Rate"),
            _row(_cell("North", DOWN_2), _cell("Oslo"), _cell("60")),
            _row(_covered(), _cell("Bergen"), _cell("55")),
            ods_row("South", "Rome", "50"),
            _row(_cell(""), _cell("Remote"), _cell("40")),
        )
        == "Region: North; City: Oslo; Rate: 60\nRegion: North; City: Bergen; Rate: 55\n"
        "Region: South; City: Rome; Rate: 50\nCity: Remote; Rate: 40"
    )


def test_a_merged_ods_cell_invents_no_rows() -> None:
    hidden = (
        '<table:table-column table:number-columns-repeated="2"/>'
        '<table:table-column table:visibility="collapse"/>'
    )
    three = 'table:number-rows-spanned="4"'
    rows = [
        ods_row("Region", "City", "Note"),
        _row(_cell("North", three), _cell("Oslo"), _cell("")),
        # Nothing of its own; then only what a hidden column holds.
        _row(_covered(), _cell(""), _cell("")),
        _row(_covered(), _cell(""), _cell("secret")),
        _row(_covered(), _cell("Bergen"), _cell("")),
    ]
    assert _ods(*rows, columns=hidden) == "Region: North; City: Oslo\nRegion: North; City: Bergen"


def test_hidden_ods_rows_keep_the_merge_and_the_columns_right() -> None:
    three = 'table:number-rows-spanned="3"'
    hidden = 'table:visibility="collapse"'
    # A hidden row inside the merge still uses up one of its rows.
    assert (
        _ods(
            ods_row("Region", "City"),
            _row(_cell("North", three), _cell("Oslo")),
            _row(_covered(), _cell("Hiddenby"), attributes=hidden),
            _row(_covered(), _cell("Bergen")),
            # Covered by a merge across, not by North's.
            _row(_cell("Total", 'table:number-columns-spanned="2"'), _covered(), _cell("9")),
        )
        == "Region: North; City: Oslo\nRegion: North; City: Bergen\nRegion: Total; col3: 9"
    )


def test_an_ods_merge_over_a_collapsed_run_of_rows_ends_where_it_says() -> None:
    # Rows 3-5 are written once with a repeat count: counted as one row, the merge was
    # still open at the row below, whose cell is covered by a merge across.
    four = 'table:number-rows-spanned="4"'
    text = _ods(
        ods_row("Kind", "Region", "City"),
        _row(_cell("a"), _cell("North", four), _cell("Oslo")),
        _row(_cell("b"), _covered(), _cell("Bergen"), attributes='table:number-rows-repeated="3"'),
        _row(_cell("Total", 'table:number-columns-spanned="2"'), _covered(), _cell("9")),
    )
    assert text.splitlines() == [
        "Kind: a; Region: North; City: Oslo",
        *["Kind: b; Region: North; City: Bergen"] * 3,
        "Kind: Total; City: 9",
    ]


MERGED_TABLE = "<table:table>{}{}{}</table:table>".format(
    ods_row("Region", "City"),
    _row(_cell("North", DOWN_2), _cell("Oslo")),
    _row(_covered(), _cell("Bergen")),
)


def test_odt_and_odp_tables_carry_a_merged_cell_down_too() -> None:
    merged = "| Region: North; City: Oslo\n| Region: North; City: Bergen"
    (document,) = parse_document_bytes("t.odt", odt_bytes(MERGED_TABLE))
    assert document.text.replace("\n\n", "\n") == merged
    slide = f"<draw:page><draw:frame>{MERGED_TABLE}</draw:frame></draw:page>"
    (presented,) = parse_document_bytes("t.odp", odf_bytes("presentation", slide))
    assert presented.text == merged


def test_a_hidden_merged_odt_cell_stays_hidden_in_the_rows_below() -> None:
    style = '<text:p text:display="none">secret</text:p>'
    table = "<table:table>{}{}{}</table:table>".format(
        ods_row("Region", "City"),
        _row(_cell("", DOWN_2, inner=style), _cell("Oslo")),
        _row(_covered(), _cell("Bergen")),
    )
    assert "secret" not in _all(parse_document_bytes("t.odt", odt_bytes(table)))


# ---- ODT blocks outside a paragraph -------------------------------------------------


def test_odt_text_boxes_anchored_to_the_page_are_read() -> None:
    box = (
        '<draw:frame text:anchor-type="page"><draw:text-box><text:p>Refund limit: 40</text:p>'
        "<text:p>Ask Ada.</text:p></draw:text-box></draw:frame>"
    )
    shape = (
        '<draw:custom-shape text:anchor-type="page"><text:p>Closed in May.</text:p>'
        "</draw:custom-shape>"
    )
    picture = (
        '<draw:frame text:anchor-type="page"><draw:image/>'
        '<svg:title xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0">'
        "Company logo</svg:title></draw:frame>"
    )
    content = odf_bytes("text", f"{picture}<text:p>Body.</text:p>{box}{shape}")
    text = _all(parse_document_bytes("t.odt", content))
    assert text == "Body.\n\nRefund limit: 40\nAsk Ada.\n\nClosed in May."


def test_odt_numbered_paragraphs_are_read() -> None:
    body = (
        "<text:p>Rules.</text:p><text:numbered-paragraph><text:number>1.</text:number>"
        "<text:p>Lock the door.</text:p></text:numbered-paragraph>"
    )
    text = _all(parse_document_bytes("t.odt", odt_bytes(body)))
    assert text == "Rules.\n\nLock the door."


# ---- Subtitles ----------------------------------------------------------------------


def test_rolling_captions_are_indexed_once() -> None:
    # The layout automatic captions come in: each cue repeats the line before, and the
    # new line carries a time per word.
    vtt = """WEBVTT
Kind: captions

00:00:00.000 --> 00:00:02.000 align:start position:0%
hello<00:00:00.500><c> everyone</c><00:00:01.000><c> and</c>

00:00:02.000 --> 00:00:02.010 align:start position:0%
hello everyone and

00:00:02.010 --> 00:00:04.000 align:start position:0%
hello everyone and
welcome<00:00:02.500><c> to</c><00:00:03.000><c> the</c><00:00:03.200><c> course</c>

00:00:04.000 --> 00:00:04.010 align:start position:0%
welcome to the course

00:00:04.010 --> 00:00:06.000 align:start position:0%
welcome to the course
today<00:00:04.500><c> we</c><00:00:05.000><c> start</c>
"""
    (section,) = parse_document_bytes("talk.vtt", vtt.encode())
    assert section.text == "hello everyone and welcome to the course today we start"


def test_a_line_said_twice_is_kept_in_ordinary_subtitles() -> None:
    srt = "1\n00:00:01,000 --> 00:00:02,000\nNo.\n\n2\n00:00:02,000 --> 00:00:03,000\n<i>No.</i>\n"
    (section,) = parse_document_bytes("film.srt", srt.encode())
    assert section.text == "No. No."


# ---- CSV ----------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["sep=;", '"sep=;"', "SEP=;"])
def test_excels_separator_line_names_the_separator_of_a_csv(line: str) -> None:
    (section,) = parse_document_bytes(
        "a.csv", f"{line}\r\nName;City\r\nAnn;Paris, France\r\nBob;Rome\r\n".encode()
    )
    assert section.text == "Name: Ann; City: Paris, France\nName: Bob; City: Rome"
    # Numbered as Excel shows them: it doesn't show the sep= line.
    assert section.section == "Rows 2-3"


def test_a_csv_cell_quoted_after_a_space_is_one_cell() -> None:
    content = b'Name, Notes, City\nAnn, "Likes tea, coffee", Paris\n'
    (section,) = parse_document_bytes("a.csv", content)
    assert section.text == "Name: Ann; Notes: Likes tea, coffee; City: Paris"


def test_an_ordinary_csv_header_naming_sep_is_a_header() -> None:
    (section,) = parse_document_bytes("a.csv", b"sep,city\n3,Paris\n")
    assert section.text == "sep: 3; city: Paris"


# ---- OCR input and warnings ---------------------------------------------------------


def _fake_ocr(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    monkeypatch.setattr("api.parsers.pdf._get_ocr_engine", lambda _cls: engine)
    monkeypatch.setattr("api.parsers.image._get_ocr_engine", lambda _cls: engine)


def _seen_by_ocr(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    def engine(image: Any) -> Any:
        seen.append(image)
        return [[None, "Read."]], 0.0

    _fake_ocr(monkeypatch, engine)
    return seen


def _encoded(image: Any, kind: str = "PNG", **options: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, format=kind, **options)
    return out.getvalue()


def test_a_transparent_picture_reaches_ocr_on_white(monkeypatch: pytest.MonkeyPatch) -> None:
    image_module = pytest.importorskip("PIL.Image")
    from api.parsers.image import parse_image_document
    from api.parsers.pdf import read_images

    seen = _seen_by_ocr(monkeypatch)
    rgba = image_module.new("RGBA", (40, 20), (0, 0, 0, 0))
    rgba.paste((0, 0, 0, 255), (0, 0, 10, 20))  # a black mark at the left
    grey = rgba.convert("LA")
    palette = image_module.new("P", (40, 20), 0)
    palette.putpalette([0, 0, 0, 0, 0, 0])
    palette.paste(1, (0, 0, 10, 20))
    for content in (_encoded(rgba), _encoded(grey), _encoded(palette, transparency=0)):
        parse_image_document("p.png", content)
        read_images([content], make_test_settings(), 1)
        for page in (seen.pop(), seen.pop()):
            assert page.shape == (20, 40, 3)
            assert page[10, 5].tolist() == [0, 0, 0] and page[10, 30].tolist() == [255] * 3
    # White on transparent stays readable: it isn't put on white.
    white = image_module.new("RGBA", (40, 20), (0, 0, 0, 0))
    white.paste((255, 255, 255, 255), (0, 0, 10, 20))
    parse_image_document("p.png", _encoded(white))
    page = seen.pop()
    assert page[10, 5].tolist() == [255] * 3 and page[10, 30].tolist() == [0, 0, 0]


def test_a_phone_photo_reaches_ocr_upright(monkeypatch: pytest.MonkeyPatch) -> None:
    image_module = pytest.importorskip("PIL.Image")
    from api.parsers.image import parse_image_document

    seen = _seen_by_ocr(monkeypatch)
    photo = image_module.new("RGB", (40, 20), "white")
    exif = image_module.Exif()
    exif[0x0112] = 6  # shown turned a quarter clockwise
    parse_image_document("p.jpg", _encoded(photo, "JPEG", exif=exif))
    assert seen.pop().shape == (40, 20, 3)
    parse_image_document("p.jpg", _encoded(photo, "JPEG"))
    assert seen.pop().shape == (20, 40, 3)
    # Orientation data that can't be read leaves the picture as it is, never unread.
    monkeypatch.setattr("PIL.ImageOps.exif_transpose", lambda *_a, **_k: 1 / 0)
    (section,) = parse_image_document("p.jpg", _encoded(photo, "JPEG", exif=exif))
    assert section.text == "Read." and seen.pop().shape == (20, 40, 3)


def test_pdf_pages_ocr_did_not_read_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakePage:
        def __init__(self, number: int) -> None:
            self.number = number
            self.height = 100_000 if number == 3 else 792

        @property
        def width(self) -> float:
            if self.number == 2:
                raise ValueError("no MediaBox")
            return 100_000 if self.number == 3 else 612

        def to_image(self, resolution: float) -> Any:
            if self.number == 1:
                raise RuntimeError("unreadable")
            return types.SimpleNamespace(original=[[0]])

        def close(self) -> None:
            pass

    class FakePdf:
        pages = [FakePage(n) for n in range(1, 5)]

        def __enter__(self) -> FakePdf:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    pdfplumber = types.ModuleType("pdfplumber")
    pdfplumber.open = lambda stream: FakePdf()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pdfplumber", pdfplumber)
    _seen_by_ocr(monkeypatch)
    with collect_parse_warnings() as warnings:
        sections = pdf_parser._ocr_pdf_pages("scan.pdf", b"%PDF", [1, 2, 3, 4])
    assert [section.page for section in sections] == [4]
    assert len(warnings) == 3
    assert "page 1" in warnings[0] and "page 2" in warnings[1] and "Page 3" in warnings[2]


# ---- PPTX, RTF ----------------------------------------------------------------------


def test_a_pptx_text_box_sharing_the_titles_id_is_read() -> None:
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Results"
    box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    box.text_frame.text = "Revenue grew 12%"
    # As a script that copies shapes leaves it.
    box._element.nvSpPr.cNvPr.set("id", str(slide.shapes.title.shape_id))
    saved = io.BytesIO()
    deck.save(saved)
    (section,) = parse_document_bytes("deck.pptx", saved.getvalue())
    assert (section.section, section.text) == ("Results", "Revenue grew 12%")


def test_rtf_first_page_headers_and_footers_are_left_out() -> None:
    rtf = (
        rb"{\rtf1\ansi{\headerf\pard ACME letterhead\par}{\footerf\pard Reg. no. 1\par}"
        rb"{\header\pard ACME\par}\pard Leave is 28 days.\par}"
    )
    (section,) = parse_document_bytes("letter.rtf", rtf)
    assert section.text == "Leave is 28 days."


# ---- Charsets named in the file -----------------------------------------------------


@pytest.mark.parametrize(
    ("label", "codec", "text"),
    [
        ("iso-8859-1", "cp1252", "The “2026” policy — it’s €80"),
        ("gb2312", "gb18030", "朱镕基 年假政策"),
        ("shift_jis", "cp932", "①有給休暇は二十日"),
        ("euc-kr", "cp949", "똠방각하 연차 휴가"),
        ("undefined", "utf-8", "Congé payé"),
    ],
)
def test_an_html_charset_is_read_as_browsers_read_its_label(
    label: str, codec: str, text: str
) -> None:
    page = _META.format(label, text).encode(codec)
    (section,) = parse_document_bytes("page.html", page)
    assert section.text == text


def test_xml_in_a_declared_encoding_is_read_in_it() -> None:
    said = "Отпуск 25 дней"
    declared = f'<?xml version="1.0" encoding="windows-1251"?><a><b>{said}</b></a>'
    assert _all(parse_document_bytes("a.xml", declared.encode("cp1251"))) == said
    # UTF-8 bytes under a stale declaration read as UTF-8, as they always have.
    assert _all(parse_document_bytes("a.xml", declared.encode())) == said
    unknown = declared.replace("windows-1251", "undefined").encode()
    assert _all(parse_document_bytes("a.xml", unknown)) == said


def test_zip_builders_here_make_readable_files() -> None:
    # Guards the hand-built samples above: a broken builder would "fail before" too.
    with zipfile.ZipFile(io.BytesIO(odt_bytes(MERGED_TABLE))) as archive:
        assert archive.testzip() is None

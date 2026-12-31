"""Pass 49: files read with what their text means: a table's title, percentages and
currencies, Word's automatic numbers, struck-out text left out, the names in data XML."""

from __future__ import annotations

import io
import zipfile
from typing import Any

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


def _all_text(name: str, content: bytes, **settings: Any) -> str:
    return "\n".join(f"{label}\n{text}" for label, text in _read(name, content, **settings))


# --- titles above a table's header ------------------------------------------------------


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


# --- percent, currency, formulas --------------------------------------------------------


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


# --- Word's automatic numbers -----------------------------------------------------------


def _docx(fill: Any) -> bytes:
    from docx import Document

    document = Document()
    fill(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _numbering(document: Any, *levels: str, num: str = "", list_id: int = 90) -> None:
    """An abstract list of ``levels`` (``w:lvl`` contents) and its instance ``list_id``."""

    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    root = document.part.numbering_part.element
    body = "".join(f'<w:lvl w:ilvl="{at}">{level}</w:lvl>' for at, level in enumerate(levels))
    first = root.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}num",
    )
    abstract = parse_xml(
        f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{list_id}">{body}</w:abstractNum>'
    )
    first.addprevious(abstract)
    root.append(
        parse_xml(
            f'<w:num {nsdecls("w")} w:numId="{list_id}"><w:abstractNumId w:val="{list_id}"/>'
            f"{num}</w:num>"
        )
    )


def _level(text: str, number_format: str = "decimal", start: int = 1, more: str = "") -> str:
    return (
        f'<w:start w:val="{start}"/><w:numFmt w:val="{number_format}"/>{more}'
        f'<w:lvlText w:val="{text}"/>'
    )


def _numbered(paragraph: Any, level: int = 0, list_id: int = 90) -> None:
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    paragraph._p.get_or_add_pPr().append(
        parse_xml(
            f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/><w:numId w:val="{list_id}"/>'
            "</w:numPr>"
        )
    )


def test_numbered_headings_and_steps_carry_their_numbers() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1."), _level("%1.%2"), _level("(%3)", "lowerLetter"))
        for text, level in (
            ("Payment", 0),
            ("Term", 0),
            ("Length", 1),
            ("Termination", 1),
            ("Notice", 2),
            ("Fees", 2),
            ("Law", 0),
            ("Courts", 1),
        ):
            _numbered(document.add_heading(text, level=level + 1), level)
            document.add_paragraph(f"About {text.lower()}.")

    labels = [label for label, _ in _read("c.docx", _docx(fill))]
    assert labels == [
        "1. Payment",
        "2. Term",
        "2.1 Length",
        "2.2 Termination",
        "(a) Notice",
        "(b) Fees",
        "3. Law",
        "3.1 Courts",
    ]


def test_a_list_style_numbers_its_paragraphs_and_bullets_have_none() -> None:
    def fill(document: Any) -> None:
        for text in ("Pay first", "", "Then sign"):
            document.add_paragraph(text, style="List Number")
        document.add_paragraph("A point", style="List Bullet")

    # Word counts the empty paragraph too: it shows "2." on a line of its own.
    assert _read("l.docx", _docx(fill))[0][1] == "1. Pay first\n\n3. Then sign\n\nA point"


def test_numbers_follow_starts_restarts_and_formats() -> None:
    def fill(document: Any) -> None:
        _numbering(
            document,
            _level("Article %1", "upperRoman", start=4),
            _level("%1.%2", more="<w:isLgl/>"),
        )
        _numbered(document.add_paragraph("Scope"))
        _numbered(document.add_paragraph("Detail"), 1)
        # The same list again under another id, told to start at 9.
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        document.part.numbering_part.element.append(
            parse_xml(
                f'<w:num {nsdecls("w")} w:numId="91"><w:abstractNumId w:val="90"/>'
                '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="9"/></w:lvlOverride></w:num>'
            )
        )
        _numbered(document.add_paragraph("Later"), 0, 91)
        _numbered(document.add_paragraph("Last"), 0, 91)

    assert _read("a.docx", _docx(fill))[0][1].split("\n\n") == [
        "Article IV Scope",
        "4.1 Detail",
        "Article IX Later",
        "Article X Last",
    ]


def test_a_number_that_cannot_be_worked_out_is_left_out() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1.", "japaneseCounting"), _level("%1.%2"))
        _numbered(document.add_paragraph("Scope"))
        _numbered(document.add_paragraph("Detail"), 1)
        _numbered(document.add_paragraph("No such list"), 0, 555)
        document.add_paragraph("Plain")

    assert _read("a.docx", _docx(fill))[0][1] == "Scope\n\nDetail\n\nNo such list\n\nPlain"


def test_a_numbered_table_column_keeps_its_numbers() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1."))
        table = document.add_table(rows=3, cols=2)
        for at, (first, second) in enumerate((("No", "Task"), ("", "Sweep"), ("", "Mop"))):
            table.cell(at, 0).text, table.cell(at, 1).text = first, second
            if at:
                _numbered(table.cell(at, 0).paragraphs[0])

    assert "| No: 1.; Task: Sweep\n| No: 2.; Task: Mop" in _all_text("t.docx", _docx(fill))


# --- struck-out text --------------------------------------------------------------------


def _struck_docx() -> bytes:
    def fill(document: Any) -> None:
        paragraph = document.add_paragraph("The fee is ")
        paragraph.add_run("500 ").font.strike = True
        paragraph.add_run("600 EUR")

    return _docx(fill)


def _struck_pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Fees"
    paragraph = slide.placeholders[1].text_frame.paragraphs[0]
    for text in ("The fee is ", "500 ", "600 EUR"):
        paragraph.add_run().text = text
    paragraph.runs[1].font._element.set("strike", "sngStrike")
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _struck_odt() -> bytes:
    names = ("office", "text", "style")
    spaces = " ".join(
        f'xmlns:{name}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"' for name in names
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        archive.writestr(
            "content.xml",
            f"<office:document-content {spaces}><office:automatic-styles>"
            '<style:style style:name="T1" style:family="text"><style:text-properties '
            'style:text-line-through-style="solid"/></style:style>'
            '<style:style style:name="T2" style:parent-style-name="T1" style:family="text">'
            '<style:text-properties style:text-line-through-style="none"/></style:style>'
            "</office:automatic-styles><office:body><office:text><text:p>The fee is "
            '<text:span text:style-name="T1">500 </text:span>'
            '<text:span text:style-name="T2">600 EUR</text:span></text:p>'
            "</office:text></office:body></office:document-content>",
        )
    return out.getvalue()


_STRUCK = {
    "s.docx": _struck_docx,
    "s.pptx": _struck_pptx,
    "s.odt": _struck_odt,
    "s.rtf": lambda: rb"{\rtf1 The fee is {\strike 500 }\strike \strike0 600 EUR\par}",
    "s.html": lambda: b"<p>The fee is <s>500</s> <del>550</del> 600 EUR</p>",
    "s2.html": lambda: (
        b'<p>The fee is <span style="text-decoration: line-through">500 </span>600 EUR</p>'
    ),
}


@pytest.mark.parametrize("name", sorted(_STRUCK))
def test_struck_out_text_is_left_out_and_said_so(name: str) -> None:
    content = _STRUCK[name]()
    with collect_parse_warnings() as warnings:
        text = _all_text(name, content)
    assert "The fee is 600 EUR" in text and "500" not in text
    assert [w for w in warnings if w.startswith("Struck-out text")] == [
        "Struck-out text was left out (INDEX_HIDDEN_CONTENT=true indexes it)."
    ]
    with collect_parse_warnings() as warnings:
        assert "500" in _all_text(name, content, index_hidden_content=True)
    assert not warnings


# --- data XML ---------------------------------------------------------------------------


def test_an_invoice_keeps_its_field_names_and_attributes() -> None:
    xml = (
        b'<invoice xmlns="urn:x" no="A-17"><customer>Baker Ltd</customer>'
        b'<total currency="EUR">310.50</total><due>2026-03-01</due></invoice>'
    )
    assert _read("i.xml", xml) == [
        (
            "invoice",
            "invoice › no: A-17\ninvoice › customer: Baker Ltd\n"
            "invoice › total: 310.50 (currency: EUR)\ninvoice › due: 2026-03-01",
        )
    ]


def test_records_are_a_section_each() -> None:
    items = b"<item id='1'><name>Pen</name></item><item id='2'><name>Ink</name></item>"
    xml = b"<shop><list>" + items + b"</list></shop>"
    assert _read("p.xml", xml) == [
        (
            "shop › list › item [1]",
            "shop › list › item [1] › id: 1\nshop › list › item [1] › name: Pen",
        ),
        (
            "shop › list › item [2]",
            "shop › list › item [2] › id: 2\nshop › list › item [2] › name: Ink",
        ),
    ]


@pytest.mark.parametrize(
    "xml",
    [
        b"<doc><title>Leave</title><p>Twenty days</p><p>Ask first</p></doc>",  # paragraphs
        b"<doc><a>Book <b>early</b> please</a><c>x</c></doc>",  # text beside markup
        b"<doc><rule>Book fourteen days ahead.</rule><rule>Economy by default.</rule></doc>",
    ],
)
def test_running_text_in_xml_reads_as_before(xml: bytes) -> None:
    assert "›" not in _all_text("d.xml", xml)


def test_deeply_nested_xml_is_still_read() -> None:
    xml = b"<a>" * 500 + b"deep" + b"</a>" * 500
    assert _all_text("n.xml", xml).splitlines()[-1] == "deep"


# --- a version per file type ------------------------------------------------------------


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


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("Report\n\nA;B\n1,5;2\n2,5;3\n", "A: 1,5; B: 2"),
        ("Umsatz, gesamt\nRegion;Q1\nNord;1,5\nSüd;2,5\n", "Region: Nord; Q1: 1,5"),
        ("A,B\n1;5,2\n2;5,3\n", "A: 1;5; B: 2"),
    ],
)
def test_a_title_line_does_not_hide_a_csv_files_separator(text: str, first: str) -> None:
    rows = [s for s in parse_document_bytes("a.csv", text.encode(), make_test_settings())]
    assert rows[-1].text.splitlines()[0] == first


@pytest.mark.parametrize("separator", ["\t", ";"])
def test_short_last_rows_do_not_hide_the_separator(separator: str) -> None:
    """Its last empty cells gone, a total row made commas in the amounts look steadier."""

    rows = ["Region|Damage|Amount|Date"]
    rows += [f"North|Partial|{1000 + n}.50|2026-01-02".replace("1", "1,", 1) for n in range(6)]
    text = "\n".join([*rows, "Grand Total||9,000.00"]).replace("|", separator)
    first = parse_document_bytes("export.csv", text.encode(), make_test_settings())[0].text
    assert first.startswith("Region: North; Damage: Partial; Amount: 1,000.50; Date: 2026-01-02")

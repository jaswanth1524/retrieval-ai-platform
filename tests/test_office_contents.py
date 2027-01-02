"""What real Word and PowerPoint files hold: text boxes, notes, headers, charts, merged cells,
macros, struck-out text."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from typing import Any

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml import parse_xml as docx_xml
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml import parse_xml as pptx_xml
from pptx.util import Inches

from api.documents import CORE_EXTENSIONS, PARSERS, parse_document_bytes
from api.parsers.common import DocumentSection, collect_parse_warnings
from api.parsers.docx import HEADER_FOOTER_SECTION, parse_docx_document
from api.parsers.pptx import parse_pptx_document
from tests.factories import make_test_settings

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


_BOX_NAMESPACES = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
)


_BOX_TEXT = (
    "<w:txbxContent><w:p><w:r><w:t>Note: receipts are required above 25 euros."
    "</w:t></w:r></w:p></w:txbxContent>"
)


# A text box as Word saves it: the drawing (mc:Choice) and a VML copy (mc:Fallback).
_TEXT_BOX = (
    f"<w:r {_BOX_NAMESPACES}><mc:AlternateContent>"
    f'<mc:Choice Requires="wps"><w:drawing><wp:anchor><a:graphic><a:graphicData><wps:wsp>'
    f"<wps:txbx>{_BOX_TEXT}</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:anchor>"
    f"</w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox>{_BOX_TEXT}"
    f"</v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>"
)


_FOOTNOTES = (
    f'<w:footnotes {_W}><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/>'
    f'</w:r></w:p></w:footnote><w:footnote w:id="1"><w:p><w:r><w:t>The allowance is 60 '
    f"euros in Paris and 55 euros in Berlin.</w:t></w:r></w:p></w:footnote></w:footnotes>"
)


def _hard_docx() -> bytes:
    """A header and footer, a footnote, a text box and a table with a cell merged down."""

    document = Document()
    document.sections[0].header.paragraphs[0].text = "ACME Corp — Confidential — Policy v7"
    document.sections[0].footer.paragraphs[0].text = "Approved by the Board, March 2026"
    document.add_heading("Travel", 1)
    paragraph = document.add_paragraph("Employees may claim a daily meal allowance")
    paragraph._p.append(parse_xml(f'<w:r {_W}><w:footnoteReference w:id="1"/></w:r>'))
    paragraph.add_run(" while travelling.")
    document.add_paragraph("See the box.")._p.append(parse_xml(_TEXT_BOX))
    table = document.add_table(rows=4, cols=3)
    for column, heading in enumerate(["Region", "City", "Allowance"]):
        table.cell(0, column).text = heading
    table.cell(1, 0).merge(table.cell(2, 0))
    table.cell(1, 0).text = "Europe"
    for row, values in ((1, ("Paris", "60")), (2, ("Berlin", "55"))):
        table.cell(row, 1).text, table.cell(row, 2).text = values
    table.cell(3, 0).text, table.cell(3, 1).text, table.cell(3, 2).text = "Asia", "Tokyo", "70"
    buffer = io.BytesIO()
    document.save(buffer)

    # python-docx can't write footnotes: add the part and its relationship.
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/footnotes.xml" ContentType="application/'
                    b'vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>',
                )
            if item.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdFn1" Type="http://schemas.openxmlformats.org/'
                    b'officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
                    b"</Relationships>",
                )
            target.writestr(item, data)
        target.writestr("word/footnotes.xml", _FOOTNOTES)
    return out.getvalue()


def _chart_pptx() -> bytes:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Allowances"
    table = slide.shapes.add_table(4, 3, Inches(1), Inches(1.5), Inches(6), Inches(2)).table
    for column, heading in enumerate(["Region", "City", "Meal"]):
        table.cell(0, column).text = heading
    table.cell(1, 0).merge(table.cell(2, 0))
    table.cell(1, 0).text = "Europe"
    table.cell(1, 1).text, table.cell(1, 2).text = "Paris", "60"
    table.cell(2, 1).text, table.cell(2, 2).text = "Berlin", "55"
    table.cell(3, 0).text, table.cell(3, 1).text, table.cell(3, 2).text = "Asia", "Tokyo", "70"
    trend = presentation.slides.add_slide(presentation.slide_layouts[5])
    trend.shapes.title.text = "Trend"
    data = CategoryChartData()
    data.categories = ["Paris", "Berlin"]
    data.add_series("2025", (60, 55))
    data.add_series("2026", (65, 58))
    chart = trend.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.5), Inches(6), Inches(4), data
    ).chart
    chart.has_title = True
    chart.chart_title.text_frame.text = "Meal allowance by city"
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _text(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


def test_a_docx_text_box_is_read_once_on_its_own_line() -> None:
    text = _text(parse_docx_document("t.docx", _hard_docx()))
    assert text.count("receipts are required above 25 euros") == 1
    assert "See the box.\nNote: receipts" in text


def test_a_docx_footnote_follows_the_paragraph_that_refers_to_it() -> None:
    text = _text(parse_docx_document("t.docx", _hard_docx()))
    assert (
        "meal allowance while travelling.\n"
        "Footnote: The allowance is 60 euros in Paris and 55 euros in Berlin." in text
    )


def test_docx_headers_and_footers_are_a_last_section_once() -> None:
    sections = parse_docx_document("t.docx", _hard_docx())
    assert sections[-1].section == HEADER_FOOTER_SECTION
    assert sections[-1].text == (
        "ACME Corp — Confidential — Policy v7\nApproved by the Board, March 2026"
    )
    plain = Document()
    plain.add_paragraph("Only body text.")
    buffer = io.BytesIO()
    plain.save(buffer)
    assert all(
        s.section != HEADER_FOOTER_SECTION for s in parse_docx_document("p.docx", buffer.getvalue())
    )


def test_a_docx_cell_merged_down_gives_each_row_its_value() -> None:
    text = _text(parse_docx_document("t.docx", _hard_docx()))
    assert "Region: Europe; City: Berlin; Allowance: 55" in text
    assert "Region: Asia; City: Tokyo; Allowance: 70" in text


def test_pptx_charts_are_read_and_merged_table_cells_filled() -> None:
    sections = parse_pptx_document("t.pptx", _chart_pptx())
    assert "Region: Europe; City: Berlin; Meal: 55" in sections[0].text
    assert sections[1].text == (
        "Chart: Meal allowance by city\n\nParis: 2025 60; 2026 65\n\nBerlin: 2025 55; 2026 58"
    )


def test_scatter_and_bubble_charts_never_fail_the_deck() -> None:
    from pptx.chart.data import BubbleChartData, XyChartData

    presentation = Presentation()
    xy = XyChartData()
    series = xy.add_series("Trips")
    series.add_data_point(1.0, 60.0)
    series.add_data_point(2.0, 55.0)
    bubble = BubbleChartData()
    bubbles = bubble.add_series("Cities")
    bubbles.add_data_point(1.0, 60.0, 3.0)
    for kind, data in ((XL_CHART_TYPE.XY_SCATTER, xy), (XL_CHART_TYPE.BUBBLE, bubble)):
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = f"Chart {kind}"
        slide.shapes.add_chart(kind, Inches(1), Inches(1.5), Inches(6), Inches(4), data)
    buffer = io.BytesIO()
    presentation.save(buffer)
    sections = parse_pptx_document("xy.pptx", buffer.getvalue())
    assert len(sections) == 2


def test_a_broken_notes_part_or_header_never_fails_the_document(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from api.parsers import docx as docx_parser

    def broken(*args: object) -> object:
        raise RuntimeError("unreadable part")

    monkeypatch.setattr(docx_parser, "_notes", broken)
    monkeypatch.setattr(docx_parser, "_header_footer_text", broken)
    text = _text(parse_docx_document("t.docx", _hard_docx()))
    assert "Employees may claim a daily meal allowance while travelling." in text


def _macro(content: bytes, plain: str, macro: str) -> bytes:
    source, out = zipfile.ZipFile(io.BytesIO(content)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                assert plain.encode() in data
                data = data.replace(plain.encode(), macro.encode())
            target.writestr(item, data)
    return out.getvalue()


def test_macro_enabled_office_files_are_read_like_their_plain_kind() -> None:
    import openpyxl
    from docx import Document
    from pptx import Presentation

    document = Document()
    document.add_heading("Policy", 1)
    document.add_paragraph("Macro documents are read for their text.")
    saved = io.BytesIO()
    document.save(saved)
    docm = _macro(
        saved.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "application/vnd.ms-word.document.macroEnabled.main+xml",
    )
    assert "read for their text" in PARSERS[".docm"]("a.docm", docm, None)[0].text

    book = openpyxl.Workbook()
    book.active.append(["Name", "Value"])
    book.active.append(["alpha", 1])
    saved = io.BytesIO()
    book.save(saved)
    xlsm = _macro(
        saved.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    )
    assert PARSERS[".xlsm"]("a.xlsm", xlsm, None)[0].text == "Name: alpha; Value: 1"

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Slide"
    slide.placeholders[1].text = "Macro slide text"
    saved = io.BytesIO()
    deck.save(saved)
    pptm = _macro(
        saved.getvalue(),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
    )
    assert PARSERS[".pptm"]("a.pptm", pptm, None)[0].text == "Macro slide text"
    assert {".docm", ".xlsm", ".pptm", ".msg"} <= CORE_EXTENSIONS


def _file_text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


def _deck(change: Callable[[Any, Any], None]) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Budget"
    box = slide.shapes.add_textbox(0, 0, Inches(2), Inches(1))
    box.text_frame.text = "Total 40 euros"
    change(slide, box)
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _without_geometry(_slide: Any, box: Any) -> None:
    box._element.nvSpPr.cNvSpPr.attrib.pop("txBox")
    properties = box._element.spPr
    properties.remove(
        properties.find("{http://schemas.openxmlformats.org/drawingml/2006/main}prstGeom")
    )


def _notes_without_a_body(slide: Any, _box: Any) -> None:
    for placeholder in list(slide.notes_slide.placeholders):
        if "BODY" in str(placeholder.placeholder_format.type):
            placeholder._element.getparent().remove(placeholder._element)


@pytest.mark.parametrize("change", [_without_geometry, _notes_without_a_body])
def test_one_odd_shape_does_not_refuse_the_deck(change: Callable[[Any, Any], None]) -> None:
    assert _file_text("a.pptx", _deck(change)) == "Total 40 euros"


def test_word_non_breaking_hyphens_are_read() -> None:
    # "clause 4-5" was indexed as "clause 45".
    from docx import Document
    from docx.oxml import OxmlElement

    document = Document()
    run = document.add_paragraph().add_run("See clause 4")
    run._r.append(OxmlElement("w:noBreakHyphen"))
    tail = OxmlElement("w:t")
    tail.text = "5"
    run._r.append(tail)
    out = io.BytesIO()
    document.save(out)
    assert _file_text("a.docx", out.getvalue()) == "See clause 4-5"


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


def _parse(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def _parsed_text(name: str, content: bytes | str) -> str:
    return "\n\n".join(section.text for section in _parse(name, content))


def _saved(document: Any) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_a_word_cell_merged_across_keeps_the_values_after_it_in_place() -> None:
    document = Document()
    table = document.add_table(rows=4, cols=4)
    rows = [
        ["Region", "Q1", "Q2", "Note"],
        ["Europe", "10", "12", "a"],
        ["Asia", "all year 30", "", "b"],
        ["Africa", "7", "9", "c"],
    ]
    for row, values in zip(table.rows, rows, strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    table.cell(2, 1).merge(table.cell(2, 2))

    text = _parsed_text("t.docx", _saved(document))

    assert "Region: Asia; Q1: all year 30; Note: b" in text


_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


_BOX = "<w:txbxContent><w:p><w:r><w:t>Boxed</w:t></w:r></w:p></w:txbxContent>"


def test_a_text_box_in_a_word_cell_is_read_once() -> None:
    document = Document()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0]._p.append(
        docx_xml(
            f"<w:r {_NS}><mc:AlternateContent><mc:Choice>{_BOX}</mc:Choice>"
            f"<mc:Fallback>{_BOX}</mc:Fallback></mc:AlternateContent></w:r>"
        )
    )
    assert _parsed_text("t.docx", _saved(document)).count("Boxed") == 1


def test_a_footnote_is_not_part_of_the_heading_it_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.parsers import docx as parser

    document = Document()
    heading = document.add_heading("Leave", level=1)
    heading._p.append(docx_xml(f'<w:r {_NS}><w:footnoteReference w:id="2"/></w:r>'))
    document.add_paragraph("28 days.")
    monkeypatch.setattr(parser, "_notes", lambda *_: {"footnote2": "Since 2024."})

    (section,) = _parse("t.docx", _saved(document))

    assert section.section == "Leave"
    assert "Footnote: Since 2024." in section.text


_P_NS = (
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def _shape(text: str) -> str:
    return (
        '<p:sp><p:nvSpPr><p:cNvPr id="9" name="x"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/>'
        f"<p:txBody><a:bodyPr/><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>"
    )


def test_a_slide_s_equation_box_and_diagram_are_read() -> None:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(1), Inches(1)).text_frame.text = "Plain"
    tree = slide.shapes._spTree
    tree.append(
        pptx_xml(
            f"<mc:AlternateContent {_P_NS}><mc:Choice Requires='a14'>{_shape('With a formula')}"
            f"</mc:Choice><mc:Fallback>{_shape('Fallback copy')}</mc:Fallback>"
            "</mc:AlternateContent>"
        )
    )
    data = (
        f"<dgm:dataModel {_P_NS}><dgm:ptLst><dgm:pt><dgm:t><a:p><a:r><a:t>Plan</a:t></a:r></a:p>"
        "</dgm:t></dgm:pt><dgm:pt><dgm:t><a:p><a:r><a:t>Do</a:t></a:r></a:p></dgm:t></dgm:pt>"
        "</dgm:ptLst></dgm:dataModel>"
    )
    part = Part(
        PackURI("/ppt/diagrams/data1.xml"),
        "application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml",
        deck.part.package,
        data.encode(),
    )
    related = slide.part.relate_to(
        part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData"
    )
    for rel_id in (related, "rIdGone"):  # a diagram whose part is missing is passed over
        tree.append(
            pptx_xml(
                f'<p:graphicFrame {_P_NS}><p:nvGraphicFramePr><p:cNvPr id="12" name="d"/>'
                "<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm>"
                '<a:off x="0" y="0"/><a:ext cx="1" cy="1"/></p:xfrm><a:graphic><a:graphicData '
                'uri="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
                f'<dgm:relIds r:dm="{rel_id}"/></a:graphicData></a:graphic></p:graphicFrame>'
            )
        )

    assert _parsed_text("d.pptx", _saved(deck)).split("\n\n") == [
        "Plain",
        "With a formula",
        "Plan",
        "Do",
    ]


def _read(name: str, content: bytes, **settings: Any) -> list[tuple[str, str]]:
    sections = parse_document_bytes(name, content, make_test_settings(**settings))
    return [(section.section, section.text) for section in sections]


def _all_text(name: str, content: bytes, **settings: Any) -> str:
    return "\n".join(f"{label}\n{text}" for label, text in _read(name, content, **settings))


def _docx(fill: Any) -> bytes:
    from docx import Document

    document = Document()
    fill(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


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

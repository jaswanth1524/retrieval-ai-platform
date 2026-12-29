"""Pass 47: text left out of files, or put under the wrong heading (each test fails on the
code before, except those that say they guard what already worked)."""

from __future__ import annotations

import io
import zipfile
from email.message import EmailMessage
from typing import Any

import pytest
from docx import Document
from docx.oxml import parse_xml as docx_xml
from pptx import Presentation
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml import parse_xml as pptx_xml
from pptx.util import Inches
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from api.chunking import HFTokenCounter
from api.documents import DocumentSection, parse_document_bytes
from api.routes.documents_write import _silently_skipped
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.samples import pdf_bytes
from tests.test_url_fetch import fetch, ok


def _parse(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def _text(name: str, content: bytes | str) -> str:
    return "\n\n".join(section.text for section in _parse(name, content))


# ---- B1: every text of an email ------------------------------------------------------------


def _part(kind: str, text: str, headers: str = "") -> str:
    return f"--b\r\nContent-Type: {kind}; charset=utf-8\r\n{headers}\r\n{text}\r\n"


def _mixed(*parts: str) -> str:
    return (
        "Subject: Leave\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/mixed; boundary="b"\r\n\r\n' + "".join(parts) + "--b--\r\n"
    )


def test_a_mailing_list_footer_does_not_replace_the_message() -> None:
    text = _text(
        "leave.eml",
        _mixed(
            _part("text/html", "<p>Leave is 28 days.</p>"),
            _part("text/plain", "To unsubscribe, write to the list."),
        ),
    )
    assert text.index("Leave is 28 days.") < text.index("To unsubscribe")


def test_an_alternative_is_read_once_and_attachments_are_not() -> None:
    message = EmailMessage()
    message["Subject"] = "Leave"
    message.set_content("Leave is 28 days.")
    message.add_alternative("<p>Leave is <b>28</b> days.</p>", subtype="html")
    message.add_attachment("secret,notes", filename="notes.csv")
    message.add_attachment("inline notes", filename="inline.txt", disposition="inline")

    text = _text("leave.eml", message.as_bytes())

    assert text.count("28 days") == 1
    assert "notes" not in text


def test_a_message_whose_only_text_has_a_file_name_is_still_read() -> None:
    """Guards what worked."""

    part = _part("text/plain", "Leave is 28 days.", 'Content-Disposition: inline; filename="a"\r\n')
    assert "28 days" in _text("leave.eml", _mixed(part))


# ---- B2: values typed into a PDF form -------------------------------------------------------


def _form_pdf(fields: list[dict[str, Any]], page_text: str = "Application form") -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_bytes([page_text]))))
    page = writer.pages[0]
    refs = ArrayObject()
    for number, field in enumerate(fields):
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(v) for v in (72, 600 - 30 * number, 300, 620 - 30 * number)]
                ),
                **{NameObject(key): value for key, value in field.items()},
            }
        )
        refs.append(writer._add_object(widget))
    page[NameObject("/Annots")] = refs
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): refs, NameObject("/NeedAppearances"): BooleanObject(True)}
    )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _field(kind: str, name: str, value: Any = None, **more: Any) -> dict[str, Any]:
    field = {"/FT": NameObject(kind), "/T": TextStringObject(name)}
    if value is not None:
        field["/V"] = value
    return {**field, **{f"/{key}": item for key, item in more.items()}}


def test_the_values_of_a_filled_in_form_are_read() -> None:
    text = TextStringObject
    on, off = NameObject("/Yes"), NameObject("/Off")
    options = ArrayObject([ArrayObject([text("DE"), text("Germany")])])
    content = _form_pdf(
        [
            _field("/Tx", "name", text("Ana Ruiz"), TU=text("Applicant name:")),
            _field("/Tx", "empty"),
            _field("/Tx", "password", text("hunter2"), Ff=NumberObject(1 << 13)),
            _field("/Tx", "internal", text("batch 7"), F=NumberObject(2)),
            _field("/Ch", "country", text("DE"), Opt=options),
            _field("/Btn", "agree", on, AS=on),
            _field("/Btn", "newsletter", off, AS=off),
            _field("/Btn", "contract", NameObject("/Part time"), AS=NameObject("/Part time")),
        ]
    )

    (section,) = _parse("form.pdf", content)

    assert section.text.splitlines() == [
        "Application form",
        "Applicant name: Ana Ruiz",
        "country: Germany",
        "agree: yes",
        "contract: Part time",
    ]


def test_a_form_with_no_other_text_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.parsers import pdf
    from api.parsers.common import EmptyDocumentError

    asked: list[list[int]] = []

    def no_ocr(filename: str, content: bytes, pages: list[int], settings: AppSettings) -> Any:
        asked.append(pages)
        raise EmptyDocumentError("OCR is not installed")

    monkeypatch.setattr(pdf, "_ocr_pdf_pages", no_ocr)
    content = _form_pdf([_field("/Tx", "name", TextStringObject("Ana Ruiz"))], page_text="")

    (section,) = _parse("form.pdf", content)

    assert section.text == "name: Ana Ruiz"
    assert asked == [[1]]  # what is drawn on the page is still looked for


# ---- B3: a table file whose first cell is empty ---------------------------------------------


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pandas.tsv", "\tcity\tdays\n0\tBerlin\t28\n1\tParis\t25\n"),
        ("pandas.tsv", "\n \n\tcity\tdays\r\n0\tBerlin\t28\r\n1\tParis\t25\r\n"),
        ("pandas.csv", ",city,days\n0,Berlin,28\n1,Paris,25\n"),
    ],
)
def test_an_empty_first_header_keeps_the_columns_in_place(name: str, content: str) -> None:
    assert "col1: 0; city: Berlin; days: 28" in _text(name, content)


# ---- B4 and B5: HTML tables and inline markup -----------------------------------------------


def test_merged_html_cells_keep_values_under_their_headers() -> None:
    table = """<table><caption>Leave <b>by office</b></caption>
    <tr><th>Region</th><th>City</th><th colspan="2">Days</th><th>Note</th></tr>
    <tr><td rowspan="2">Europe</td><td>Berlin</td><td>28</td><td>30</td><td>a</td></tr>
    <tr><td>Paris</td><td colspan="2">25</td><td>b</td></tr>
    <tr><td>Asia</td><td>Tokyo</td><td>20</td><td>22</td><td>c</td></tr></table>"""
    assert _text("t.html", table).split("\n\n") == [
        "Leave by office",
        "| Region: Europe; City: Berlin; Days: 28; Days: 30; Note: a\n"
        "| Region: Europe; City: Paris; Days: 25; Note: b\n"
        "| Region: Asia; City: Tokyo; Days: 20; Days: 22; Note: c",
    ]


@pytest.mark.parametrize("span", ["0", "-3", "x", "999999999"])
def test_a_senseless_span_is_survived(span: str) -> None:
    text = _text(
        "t.html", f'<table><tr><td colspan="{span}" rowspan="{span}">Leave</td></tr></table>'
    )
    assert text == "| col1: Leave"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("W<b>o</b>rd", "Word"),
        ("H<sub>2</sub>O, <i>very</i> cold.", "H2O, very cold."),
        ("See <a href='#'>the policy</a>.", "See the policy."),
        ("Hello <!-- -->World<!-- -->!", "Hello World!"),
        ("(<span>api</span>), <span>x</span>.", "(api), x."),
        # Apart in a browser, or spaced by a stylesheet: never run together.
        ("one<br>two", "one\n\ntwo"),
        ("<a>Home</a><a>About</a>", "Home About"),
        ("<b>New</b><i>Item</i>", "New Item"),
        ("<span>New</span>Item", "New Item"),
        ("<label>Name</label><input><label>City</label>", "Name City"),
        ("left<img src='x'>right", "left right"),
        ("28 days<sup>1</sup>", "28 days 1"),
        ("<button>Send</button>now", "Send now"),
        ("<h2>Leave</h2>Text", "Leave Text"),
    ],
)
def test_inline_markup_neither_splits_a_word_nor_joins_two(markup: str, expected: str) -> None:
    assert _text("p.html", f"<div>{markup}</div>") == expected


def test_highlighted_code_keeps_its_lines() -> None:
    code = "<pre><code><span>def</span> f():\n    <span>return</span> 1</code></pre>"
    assert _text("p.html", code) == "def f():\n    return 1"


def test_a_heading_and_a_cell_with_markup_keep_their_words_whole() -> None:
    page = "<h2>L<b>ea</b>ve</h2><table><tr><td>B<i>erl</i>in</td></tr></table>"
    (section,) = _parse("p.html", page)
    assert section.section == "Leave" and "| col1: Berlin" in section.text


# ---- B6 and B11: Word ----------------------------------------------------------------------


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

    text = _text("t.docx", _saved(document))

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
    assert _text("t.docx", _saved(document)).count("Boxed") == 1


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


# ---- B7: who speaks in a transcript ---------------------------------------------------------


def test_a_transcript_names_its_speakers() -> None:
    vtt = """WEBVTT

00:00:01.000 --> 00:00:03.000
<v Ana Ruiz>Good morning.</v>

00:00:03.000 --> 00:00:05.000
<v Ana Ruiz>R&amp;D first.</v>

00:00:05.000 --> 00:00:07.000
<v.loud Ben>Yes.</v> <v Ana Ruiz>Go.</v>

00:01:01.000 --> 00:01:03.000
<v Ana Ruiz>Next <i>item</i>.</v>
"""
    assert [section.text for section in _parse("m.vtt", vtt)] == [
        "Ana Ruiz: Good morning. R&D first. Ben: Yes. Ana Ruiz: Go.",
        "Ana Ruiz: Next item.",
    ]


# ---- B8: PowerPoint shapes that were passed over ---------------------------------------------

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

    assert _text("d.pptx", _saved(deck)).split("\n\n") == ["Plain", "With a formula", "Plan", "Do"]


# ---- B9: pictures written into Markdown -----------------------------------------------------


def test_a_picture_inside_markdown_is_not_text() -> None:
    picture = "data:image/png;base64," + "iVBORw0KGgo" * 400 + "=="
    markdown = (
        f"# Leave\n\n![Chart][image1] ![Logo]({picture})\n\n28 days.\n\n[image1]: <{picture}>\n"
    )

    text = _text("doc.md", markdown)

    assert text == "# Leave\n\n![Chart][image1] ![Logo]()\n\n28 days."


# ---- B10: files fetched by URL ----------------------------------------------------------------


def test_a_fetched_file_is_re_encoded_only_when_it_is_read_as_text() -> None:
    rtf = rb"{\rtf1\ansi Leave is 28 days.}"
    kept = fetch("https://example.com/a.rtf", ok(rtf, "text/rtf; charset=windows-1252"))
    assert kept.content == rtf
    page = fetch(
        "https://example.com/a.html",
        ok("<p>Café</p>".encode("cp1252"), "text/html; charset=cp1252"),
    )
    assert page.content == b"\xef\xbb\xbf<p>Caf\xc3\xa9</p>"


# ---- B12: a model that reads fewer tokens -----------------------------------------------------


def test_tokens_past_a_tokenizers_own_limit_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from tokenizers import Tokenizer, models, pre_tokenizers

    cut = Tokenizer(models.WordLevel({"word": 0, "[UNK]": 1}, unk_token="[UNK]"))
    cut.pre_tokenizer = pre_tokenizers.Whitespace()
    cut.enable_truncation(8)
    cut.enable_padding(length=8, pad_token="[UNK]")

    class Loaded:
        @staticmethod
        def from_pretrained(name: str) -> Any:
            return cut

    monkeypatch.setattr("tokenizers.Tokenizer", Loaded)
    counter = HFTokenCounter("some/model")

    assert [counter.count("word " * n) for n in (3, 200)] == [3, 200]


def test_the_light_multilingual_model_is_known_to_read_128_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    light = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    make_test_settings(
        dense_embedding_model=light,
        embedding_model_tag="light",
        chunk_size_tokens=112,
        chunk_overlap_tokens=24,
    )
    assert "CHUNK_SIZE_TOKENS" not in caplog.text
    make_test_settings(
        dense_embedding_model=light, embedding_model_tag="light", chunk_size_tokens=448
    )
    assert "CHUNK_SIZE_TOKENS=448 is past the 128 tokens" in caplog.text


# ---- B13: hidden folders in a zip ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "skipped"),
    [
        ("notes/.obsidian/templates.md", True),
        (".git/HEAD.txt", True),
        ("a\\.trash\\old.md", True),
        ("__MACOSX/a.md", True),
        ("notes/.hidden.md", True),
        ("./notes/a.md", False),
        ("notes/v1.2/a.md", False),
    ],
)
def test_a_zips_hidden_folders_are_left_out(name: str, skipped: bool) -> None:
    assert _silently_skipped(zipfile.ZipInfo(name)) is skipped

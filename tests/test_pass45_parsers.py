"""Pass 45, second review: what the parsers and the sitemap reader got wrong."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from api.documents import parse_document_bytes
from api.parsers.common import DocumentParseError
from api.sitemap import read_sitemap
from api.url_fetch import FetchedDocument, UrlFetchError


def _text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


# ---- RTF ---------------------------------------------------------------------------------


def test_rtf_punctuation_words_are_read() -> None:
    # "2019\endash 2024" was indexed as "20192024", "isn\rquote t" as "isnt".
    source = (
        rb"{\rtf1\ansi The term is 2019\endash 2024. It isn\rquote t "
        rb"\ldblquote fixed\rdblquote\emdash yes.\par\bullet  One}"
    )
    assert _text("a.rtf", source) == (
        "The term is 2019\u20132024. It isn\u2019t \u201cfixed\u201d\u2014yes.\n\n\u2022 One"
    )


def test_rtf_line_ends_as_textedit_writes_them_are_kept() -> None:
    # macOS ends a paragraph with a backslash and a newline: every line ran together.
    source = b"{\\rtf1\\ansi First line\\\nSecond line\\\r\n\\\nThird\\\n}"
    assert _text("a.rtf", source).split() == ["First", "line", "Second", "line", "Third"]


def test_rtf_unicode_fallback_written_as_a_word_is_dropped() -> None:
    assert _text("a.rtf", rb"{\rtf1\uc1 2019\u8211\endash 2024 {\u8217}s}") == (
        "2019\u20132024 \u2019s"
    )


# ---- PowerPoint, Word, Writer ------------------------------------------------------------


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
    assert _text("a.pptx", _deck(change)) == "Total 40 euros"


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
    assert _text("a.docx", out.getvalue()) == "See clause 4-5"


_ODF = "urn:oasis:names:tc:opendocument:xmlns"


def _odt(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "content.xml",
            f'<office:document-content xmlns:office="{_ODF}:office:1.0" '
            f'xmlns:text="{_ODF}:text:1.0" xmlns:draw="{_ODF}:drawing:1.0"><office:body>'
            f"<office:text>{body}</office:text></office:body></office:document-content>",
        )
    return out.getvalue()


_NOTE = (
    '<text:note text:note-class="{kind}"><text:note-citation>1</text:note-citation>'
    "<text:note-body><text:p>{text}</text:p></text:note-body></text:note>"
)


def test_writer_notes_follow_their_paragraph() -> None:
    # The note's number and text were read into the line: "The fee is 401Excluding VAT.".
    note = _NOTE.format(kind="footnote", text="Excluding VAT.")
    end = _NOTE.format(kind="endnote", text="Annex.")
    content = _odt(
        f"<text:h>Fees{end}</text:h><text:p>The fee is 40{note} euros.</text:p>"
        "<text:p>Next.</text:p>"
    )
    (section,) = parse_document_bytes("a.odt", content)
    assert section.section == "Fees"
    assert section.text == (
        "Fees\nEndnote: Annex.\n\nThe fee is 40 euros.\nFootnote: Excluding VAT.\n\nNext."
    )


def test_writer_text_boxes_are_lines_of_their_own() -> None:
    lines = "<text:p>One</text:p><text:p>Two</text:p>"
    box = f"<draw:frame><draw:text-box>{lines}</draw:text-box></draw:frame>"
    assert _text("a.odt", _odt(f"<text:p>Before{box}after</text:p>")).split() == [
        "Before",
        "One",
        "Two",
        "after",
    ]


# ---- Mail, EPUB --------------------------------------------------------------------------

_BAD_HEADERS = ["From: =?utf-8?q??=", "Cc: \u00e9@[;\u00e9", "To: x:;\r\n\t;,=?utf-8?q??=Name"]


@pytest.mark.parametrize("header", _BAD_HEADERS)
def test_a_malformed_mail_header_does_not_fail_the_mailbox(header: str) -> None:
    # The standard library raises AttributeError and IndexError on these.
    bad = f"Subject: Odd\r\n{header}\r\n\r\nOdd body\r\n".encode()
    assert "Odd body" in _text("a.eml", bad)
    good = b"Subject: Fine\r\n\r\nFine body\r\n"
    mailbox = b"From a\r\n" + bad + b"\r\nFrom b\r\n" + good
    text = _text("a.mbox", mailbox)
    assert "Odd body" in text and "Fine body" in text


def test_a_damaged_epub_chapter_is_a_document_error() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", '<c><rootfile full-path="p.opf"/></c>')
        item = '<item id="a" href="a.html" media-type="text/html"/><itemref idref="a"/>'
        archive.writestr("p.opf", f"<p>{item}</p>")
        archive.writestr("a.html", "<p>" + "x y z " * 300 + "</p>")
    raw = bytearray(out.getvalue())
    at = raw.find(b"a.html", raw.find(b"p.opf") + 60) + len(b"a.html")
    raw[at : at + 12] = b"\xff" * 12
    with pytest.raises(DocumentParseError):
        parse_document_bytes("a.epub", bytes(raw))


# ---- JSON Lines, XML, sitemaps -----------------------------------------------------------


@pytest.mark.parametrize("separator", ["\u2028", "\x85"])
def test_json_lines_may_hold_unicode_line_separators(separator: str) -> None:
    # Valid inside a JSON string; splitting on them refused the whole file.
    record = json.dumps({"note": f"one{separator}two"}, ensure_ascii=False)
    sections = parse_document_bytes("a.jsonl", f"{record}\n\n{record}\n".encode())
    assert [section.section for section in sections] == ["Record 1", "Record 2"]
    assert "one two" in sections[0].text


@pytest.mark.parametrize("tail", ["</item>", "</item><unclosed>"])
def test_xml_elements_named_as_html_ones_are_read(tail: str) -> None:
    # Read as HTML, <style>, <script> and <template> were taken for code and dropped.
    source = (
        '<?xml version="1.0" encoding="UTF-8"?><item><name>Chair</name><style>Oak</style>'
        f"<template>T-100</template><script>Latin</script><note><![CDATA[a < b]]></note>{tail}"
    )
    read = _text("a.xml", source.encode()).split()
    assert [word for word in read if word in ("Chair", "Oak", "T-100", "Latin", "a", "<", "b")] == [
        "Chair",
        "Oak",
        "T-100",
        "Latin",
        "a",
        "<",
        "b",
    ]


def test_one_malformed_url_does_not_fail_a_sitemap() -> None:
    def listing(kind: str, entry: str, *urls: str) -> bytes:
        entries = "".join(f"<{entry}><loc>{url}</loc></{entry}>" for url in urls)
        return f"<{kind}>{entries}</{kind}>".encode()

    site = "http://e.com"
    served = {
        f"{site}/index.xml": listing("sitemapindex", "sitemap", "http://[bad", f"{site}/s.xml"),
        f"{site}/s.xml": listing("urlset", "url", "http://[bad", f"{site}/ok"),
    }

    def fetch(url: str) -> FetchedDocument:
        if url not in served:  # as the real fetch refuses it
            raise UrlFetchError("The URL is not valid.")
        return FetchedDocument(filename="s.xml", content=served[url], final_url=url)

    for same_host in (True, False):
        found = read_sitemap(f"{site}/index.xml", fetch, same_host=same_host, limit=10)
        assert found.urls == [f"{site}/ok"]
        assert found.left_out == 1

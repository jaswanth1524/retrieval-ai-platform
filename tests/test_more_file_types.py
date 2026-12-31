"""File types that are another type under a second name: .ndjson, .xhtml, .jsx, .tsx, .ppsx."""

from __future__ import annotations

import io
from zipfile import ZipFile

import pytest

from api.documents import document_date, parse_document_bytes
from api.url_fetch import _TYPE_EXTENSIONS
from tests.samples import pptx_bytes

DECK = pptx_bytes([{"title": "Plan", "body": ["Ship in May"]}])
SLIDESHOW = "application/vnd.openxmlformats-officedocument.presentationml.slideshow"


def _slideshow() -> bytes:
    """A deck saved as "PowerPoint Show": the same parts under another main content type."""

    out = io.BytesIO()
    with ZipFile(io.BytesIO(DECK)) as deck, ZipFile(out, "w") as show:
        for name in deck.namelist():
            part = deck.read(name)
            if name == "[Content_Types].xml":
                plain = b"presentationml.presentation.main+xml"
                assert plain in part
                part = part.replace(plain, b"presentationml.slideshow.main+xml")
            show.writestr(name, part)
    return out.getvalue()


XHTML = """<?xml version="1.0" encoding="ISO-8859-1"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Opening</title>
<script type="text/javascript" src="x.js"/></head>
<body><h1>Opening hours</h1><p>The caf\u00e9 opens at eight.</p></body></html>"""


@pytest.mark.parametrize(
    ("name", "like", "content"),
    [
        ("a.ndjson", "a.jsonl", b'{"city": "Oslo"}\n{"city": "Bergen"}\n'),
        ("a.jsx", "a.js", b"export const Greeting = () => <p>Hello</p>;\n"),
        ("a.tsx", "a.ts", b"export const Greeting = (): Node => <p>Hello</p>;\n"),
        ("a.xhtml", "a.html", XHTML.encode("latin-1")),
        ("a.ppsx", "a.pptx", None),
    ],
)
def test_a_type_is_read_as_the_one_it_is_another_name_for(
    name: str, like: str, content: bytes | None
) -> None:
    first = parse_document_bytes(name, content or _slideshow())
    second = parse_document_bytes(like, content or DECK)
    assert [(each.section, each.page, each.text) for each in first] == [
        (each.section, each.page, each.text) for each in second
    ]
    assert first and first[0].text


def test_an_xhtml_page_is_read_in_the_encoding_its_declaration_names() -> None:
    (section,) = parse_document_bytes("a.xhtml", XHTML.encode("latin-1"))
    assert (section.section, section.text.split("\n")[-1]) == (
        "Opening hours",
        "The caf\u00e9 opens at eight.",
    )


def test_a_slideshow_is_known_by_its_content_type_and_keeps_its_date() -> None:
    assert _TYPE_EXTENSIONS[SLIDESHOW] == ".ppsx"
    assert document_date("a.ppsx", _slideshow()) == document_date("a.pptx", DECK) is not None

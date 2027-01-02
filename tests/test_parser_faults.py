"""A file that breaks its parser, or is built to, is the document's fault and never the server's."""

from __future__ import annotations

import io
import zipfile
from io import BytesIO
from typing import Any
from zipfile import ZipFile

import docx
import pytest

from api.documents import DocumentParseError, parse_document_bytes
from tests.factories import make_test_settings


def test_a_library_error_on_a_malformed_file_is_a_document_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import documents

    def broken(filename: str, content: bytes, settings: object = None) -> Any:
        raise ValueError("invalid literal for int() with base 10: 'x'")

    monkeypatch.setitem(documents.PARSERS, ".txt", broken)
    # A DocumentError, so the job's error_type is "document" and the folder watcher
    # stops retrying the file instead of retrying it forever.
    with pytest.raises(DocumentParseError, match="Could not parse 'odd.txt'"):
        parse_document_bytes("odd.txt", b"x")


def report_a_parser_fault(connection: object, *args: object) -> None:
    connection.send(("parser_fault", "IndexError: list index out of range"))  # type: ignore[attr-defined]


def test_a_parser_breaking_on_a_files_content_is_the_documents_fault() -> None:
    from api.documents import DocumentParseError
    from api.ingest_jobs import ingest_error_type
    from api.parse_isolation import ParseEnvironmentError, parse_with_limit

    with pytest.raises(DocumentParseError) as raised:
        parse_with_limit(
            "odd.pdf",
            b"%PDF",
            make_test_settings(parse_timeout_seconds=60),
            _target=report_a_parser_fault,
        )
    assert not isinstance(raised.value, ParseEnvironmentError)
    # Permanent: the watcher and the re-indexer give it up instead of retrying for ever.
    assert ingest_error_type(raised.value) == "document"


def test_the_xml_parser_refuses_entity_bombs_and_external_entities() -> None:
    # The parsers read untrusted XML with the standard library (S314): this holds them
    # to the protection that makes that safe.
    from xml.etree import ElementTree

    entities = ['<!ENTITY a0 "' + "a" * 64 + '">']
    entities += [f'<!ENTITY a{i} "' + f"&a{i - 1};" * 10 + '">' for i in range(1, 10)]
    bomb = f"<!DOCTYPE l [{''.join(entities)}]><l>&a9;</l>"
    external = '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/hosts">]><r>&x;</r>'
    for document in (bomb, external):
        with pytest.raises(ElementTree.ParseError):
            ElementTree.fromstring(document)


def test_a_docx_declaring_a_dtd_is_refused() -> None:
    from api.parsers.docx import parse_docx_document

    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><w:document/>',
        )
    with pytest.raises(DocumentParseError, match="DTD"):
        parse_docx_document("bomb.docx", buffer.getvalue())


def test_a_parse_that_expands_far_past_its_file_is_refused() -> None:
    from api.parse_isolation import ParseOutputTooLargeError, _parse

    bomb = ("H" * 65_536 + "\n" + "\n".join("x" for _ in range(2_000))).encode()
    with pytest.raises(ParseOutputTooLargeError, match="expands to more than"):
        _parse("bomb.csv", bomb, make_test_settings())
    wide = (
        ",".join(f"column_{i:02d}" for i in range(30))
        + "\n"
        + "\n".join(",".join("1" for _ in range(30)) for _ in range(200))
    )
    assert _parse("wide.csv", wide.encode(), make_test_settings())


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


@pytest.mark.parametrize("name", ["a.html", "a.xml"])
def test_markup_the_parser_rejects_is_read_without_it(name: str) -> None:
    # A browser takes "<![x>" for a comment; the whole page was refused.
    content = b"<div><p>Before</p><![x><p>After</p><p>5 < 6</div>"
    text = " ".join(s.text for s in parse_document_bytes(name, content))
    assert "Before" in text and "After" in text


@pytest.mark.parametrize("code", ["99999999999", "-99999", "1114112"])
def test_an_impossible_rtf_character_is_one_unknown_character(code: str) -> None:
    sections = parse_document_bytes("a.rtf", rb"{\rtf1 one \u" + code.encode() + b"? two}")
    assert sections[0].text == "one \ufffd two"


def test_a_word_file_that_trips_the_reader_is_the_documents_fault() -> None:
    """Without a parser process (PARSE_TIMEOUT_SECONDS=0) it read as an unexpected
    server error, which the folder watcher keeps retrying."""

    written = io.BytesIO()
    docx.Document().save(written)
    source = zipfile.ZipFile(written)
    members = {name: source.read(name) for name in source.namelist()}
    members["word/document.xml"] = b"<x>not a Word document</x>"
    damaged = io.BytesIO()
    with zipfile.ZipFile(damaged, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    with pytest.raises(DocumentParseError, match="may be damaged"):
        parse_document_bytes("a.docx", damaged.getvalue(), make_test_settings())

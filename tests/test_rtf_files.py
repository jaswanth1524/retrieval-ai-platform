"""RTF: body text, character escapes, headers and deleted text."""

from __future__ import annotations

import json

import pytest

from api.documents import parse_document_bytes
from tests.factories import make_test_settings

BACKSLASH = chr(92)


def test_rtf_keeps_body_text_and_refuses_what_isnt_rtf() -> None:
    from api.parsers.common import DocumentParseError, EmptyDocumentError
    from api.parsers.rtf import parse_rtf_document, rtf_to_text

    text = rtf_to_text(
        r"{\rtf1\ansi{\info{\title Secret title}}{\colortbl;\red0;}"
        r"Price: 5\{\}\\ euros\line next\tab col\par {\*\bkmkstart x}Kept\uc0"
        + BACKSLASH
        + "u8364 .}"
    )
    assert "Secret title" not in text
    assert "Price: 5{}\\ euros\nnext\tcol" in text and "Kept€." in text
    with pytest.raises(DocumentParseError):
        rtf_to_text("plain text")
    with pytest.raises(EmptyDocumentError):
        parse_rtf_document("e.rtf", rb"{\rtf1{\fonttbl{\f0 Arial;}}}")
    with pytest.raises(DocumentParseError, match="nests"):
        rtf_to_text("{\\rtf1" + "{" * 300 + "}" * 300 + "}")


def test_rtf_emoji_and_binary_pictures_are_read_and_lone_surrogates_replaced() -> None:
    from api.chunking import HeuristicTokenCounter
    from api.documents import chunk_sections, parse_document_bytes
    from api.parsers.common import clean_text
    from api.parsers.rtf import rtf_to_text

    backslash = chr(92)
    emoji = f"{backslash}u-10179?{backslash}u-8704?"  # U+1F600 as its surrogate pair
    assert rtf_to_text("{" + backslash + "rtf1 Hello " + emoji + " world}") == "Hello 😀 world"
    # Half a pair alone is not a character.
    assert rtf_to_text("{" + backslash + "rtf1 A " + backslash + "u-10179? B}") == "A � B"
    # Raw bytes after \binN: a brace among them closes nothing.
    picture = "{" + backslash + "pict" + backslash + "bin4 a}b!}"
    text = rtf_to_text("{" + backslash + "rtf1 before " + picture + " after}")
    assert "before" in text and "after" in text

    lone = "ok " + chr(0xD83D) + " end"
    assert clean_text(lone) == "ok � end"
    settings = make_test_settings()
    source = (
        "{" + backslash + "rtf1 Intro" + backslash + "par Smile " + emoji + " today}"
    ).encode()
    sections = parse_document_bytes("memo.rtf", source, settings)
    counter = HeuristicTokenCounter()
    assert chunk_sections(sections, settings, counter)  # used to fail hashing the chunk id
    notes = json.dumps({"note": "half " + chr(0xD83D)}).encode()
    assert chunk_sections(parse_document_bytes("n.json", notes, settings), settings, counter)


def _text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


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


def test_rtf_first_page_headers_and_footers_are_left_out() -> None:
    rtf = (
        rb"{\rtf1\ansi{\headerf\pard ACME letterhead\par}{\footerf\pard Reg. no. 1\par}"
        rb"{\header\pard ACME\par}\pard Leave is 28 days.\par}"
    )
    (section,) = parse_document_bytes("letter.rtf", rtf)
    assert section.text == "Leave is 28 days."


def test_double_struck_rtf_text_is_left_out_too() -> None:
    content = rb"{\rtf1 Fee: \striked1 500\striked0  600 EUR\par}"
    sections = parse_document_bytes("a.rtf", content, make_test_settings())
    assert "500" not in sections[0].text and "600 EUR" in sections[0].text


def test_rtf_leaves_out_what_track_changes_deleted_and_hidden_text() -> None:
    # "500600 EUR": the old fee, deleted, beside the new one.
    text = (
        rb"{\rtf1\ansi The fee is {\deleted\revauthdel1 500}{\revised\revauth1 600} EUR"
        rb"\deleted , or less\deleted0 .{\v Margin 40%}\v  Draft\v0  Net.\par}"
    )
    assert parse_document_bytes("a.rtf", text, make_test_settings())[0].text == (
        "The fee is 600 EUR. Net."
    )
    kept = parse_document_bytes("a.rtf", text, make_test_settings(index_hidden_content=True))
    assert "Margin 40%" in kept[0].text and "500" not in kept[0].text

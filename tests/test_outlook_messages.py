"""Outlook messages (.msg)."""

from __future__ import annotations

import struct
from datetime import UTC, datetime

import pytest

from api.documents import PARSERS
from api.parsers.common import DocumentParseError
from api.parsers.msg import parse_msg_document
from tests.helpers.files import compound_file


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def _sent(when: datetime) -> bytes:
    filetime = int((when - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds() * 10_000_000)
    return b"\x00" * 32 + struct.pack("<IIQ", 0x00390040, 6, filetime)


def test_an_outlook_message_is_read_headers_first() -> None:
    message = compound_file(
        {
            "__substg1.0_0037001F": _utf16("Q3 invoice"),
            "__substg1.0_0C1A001F": _utf16("Dana Finance"),
            "__substg1.0_5D01001F": _utf16("dana@example.com"),
            "__substg1.0_0E04001F": _utf16("Alex"),
            "__substg1.0_1000001F": _utf16("The invoice total is 4,200 euros, due 30 November."),
            "__properties_version1.0": _sent(datetime(2026, 11, 2, 9, 30, tzinfo=UTC)),
        }
    )
    sections = parse_msg_document("invoice.msg", message)
    assert [s.section for s in sections] == ["Q3 invoice", "Q3 invoice"]
    assert sections[0].text.splitlines() == [
        "Subject: Q3 invoice",
        "From: Dana Finance <dana@example.com>",
        "To: Alex",
        "Date: 2026-11-02 09:30 UTC",
    ]
    assert "4,200 euros" in sections[1].text
    assert PARSERS[".msg"]("invoice.msg", message, None)[1].text == sections[1].text


def test_an_outlook_message_without_a_plain_body_reads_its_html() -> None:
    message = compound_file(
        {
            "__substg1.0_0037001E": b"Parking",
            "__substg1.0_10130102": b"<html><body><p>Permits cost forty euros.</p></body></html>",
        }
    )
    sections = parse_msg_document("parking.msg", message)
    assert sections[0].text == "Subject: Parking"
    assert "forty euros" in sections[-1].text


def test_a_file_that_is_not_an_outlook_message_is_refused() -> None:
    with pytest.raises(DocumentParseError):
        parse_msg_document("x.msg", b"plain text, not OLE")

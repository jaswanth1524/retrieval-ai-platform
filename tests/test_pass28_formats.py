"""Pass 28: macro-enabled Office files (.docm, .xlsm, .pptm) and Outlook messages (.msg)."""

from __future__ import annotations

import io
import struct
import zipfile
from datetime import UTC, datetime

import pytest

from api.documents import CORE_EXTENSIONS, PARSERS
from api.parsers.common import DocumentParseError
from api.parsers.msg import parse_msg_document

_FREE, _END, _FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
_SECTOR = 512


def _entry(name: str, kind: int, right: int, child: int, start: int, size: int) -> bytes:
    encoded = (name + "\x00").encode("utf-16-le")
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBB", len(encoded), kind, 1)
        + struct.pack("<III", _FREE, right, child)
        + b"\x00" * 16
        + struct.pack("<I", 0)
        + b"\x00" * 16
        + struct.pack("<II", start, size)
        + b"\x00" * 4
    )


def compound_file(streams: dict[str, bytes]) -> bytes:
    """A minimal OLE compound file holding ``streams`` at its root. Each stream is padded
    to 4096 bytes so it lives in regular sectors (no mini stream to write)."""

    names = sorted(streams, key=lambda n: (len(n), n.upper()))
    data = [streams[n].ljust(4096, b"\x00") for n in names]
    entries = len(names) + 1
    dir_sectors = -(-entries // 4)
    sectors_needed = 1 + dir_sectors + sum(len(d) // _SECTOR for d in data)
    assert sectors_needed <= 128
    fat = [_FAT]
    fat += [*range(2, 1 + dir_sectors), _END]
    starts, next_sector = [], 1 + dir_sectors
    for blob in data:
        count = len(blob) // _SECTOR
        starts.append(next_sector)
        fat += [*range(next_sector + 1, next_sector + count), _END]
        next_sector += count
    fat += [_FREE] * (128 - len(fat))
    directory = _entry("Root Entry", 5, _FREE, 1, _END, 0)
    for index, name in enumerate(names):
        right = index + 2 if index + 1 < len(names) else _FREE
        directory += _entry(name, 2, right, _FREE, starts[index], len(data[index]))
    directory = directory.ljust(dir_sectors * _SECTOR, b"\x00")
    header = (
        bytes.fromhex("D0CF11E0A1B11AE1")
        + b"\x00" * 16
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
        + b"\x00" * 6
        + struct.pack("<IIII", 0, 1, 1, 0)
        + struct.pack("<IIIII", 4096, _END, 0, _END, 0)
        + struct.pack("<I", 0)
        + struct.pack("<108I", *([_FREE] * 108))
    )
    assert len(header) == _SECTOR
    return header + struct.pack("<128I", *fat) + directory + b"".join(data)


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

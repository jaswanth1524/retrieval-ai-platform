"""Files attached to an email are read as part of it (INDEX_EMAIL_ATTACHMENTS)."""

from __future__ import annotations

import io
import struct
from email.message import EmailMessage
from typing import Any

import openpyxl
import pytest

from api.chunking import HeuristicTokenCounter
from api.documents import chunk_sections, chunking_fingerprint, parse_document_bytes
from api.parsers import attachments
from api.parsers.common import DocumentSection, collect_parse_warnings
from tests.factories import make_test_settings
from tests.samples import xlsx_bytes


def _mail(subject: str, body: str = "See attached.") -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = "Ada <ada@example.com>"
    message.set_content(body)
    return message


def _attach(message: EmailMessage, name: str, content: bytes, kind: str = "text/plain") -> None:
    maintype, subtype = kind.split("/")
    message.add_attachment(content, maintype=maintype, subtype=subtype, filename=name)


def _parse(
    message: EmailMessage | bytes, name: str = "m.eml", **settings: Any
) -> tuple[list[DocumentSection], list[str]]:
    content = message if isinstance(message, bytes) else bytes(message)
    chosen = make_test_settings(**{"index_email_attachments": True, **settings})
    with collect_parse_warnings() as warnings:
        return parse_document_bytes(name, content, chosen), warnings


def _told(sections: list[DocumentSection]) -> list[tuple[str, str]]:
    return [(section.section, section.text) for section in sections]


def test_attachments_are_sections_of_their_email() -> None:
    message = _mail("Order 7")
    _attach(message, "invoice.txt", b"The total due is 4,310 EUR.")
    _attach(message, "C:\\files\\rates.csv", b"City,Cap\nParis,180\n", "text/csv")
    sections, warnings = _parse(message)
    assert {section.filename for section in sections} == {"m.eml"} and not warnings
    assert _told(sections)[1:] == [
        ("Order 7", "See attached."),
        ("invoice.txt › The total due is 4,310 EUR.", "The total due is 4,310 EUR."),
        ("rates.csv › Rows 2-2", "City: Paris; Cap: 180"),
    ]


def test_a_forwarded_message_and_its_own_attachment_are_read() -> None:
    inner = _mail("Deadline", "The deadline moved to Friday.")
    _attach(inner, "plan.md", b"# Plan\n\nShip on Monday.", "text/markdown")
    message = _mail("Fwd")
    message.add_attachment(inner)
    sections, warnings = _parse(message)
    found = dict(_told(sections))
    assert found["Forwarded: Deadline › Deadline"] == "The deadline moved to Friday."
    assert "Ship on Monday." in found["Forwarded: Deadline › plan.md › Plan"]
    assert not warnings


def test_messages_are_followed_two_deep() -> None:
    message = _mail("m0", "level 0")
    deepest = _mail("m3", "level 3")
    for level in (2, 1):
        outer = _mail(f"m{level}", f"level {level}")
        outer.add_attachment(deepest)
        deepest = outer
    message.add_attachment(deepest)
    sections, warnings = _parse(message)
    text = "\n".join(section.text for section in sections)
    assert "level 2" in text and "level 3" not in text
    assert len(warnings) == 1 and warnings[0].startswith("1 attachment(s) left out")


def test_off_nothing_is_read_and_the_reader_is_told_how_many() -> None:
    message = _mail("Order 7")
    _attach(message, "invoice.txt", b"The total due is 4,310 EUR.")
    _attach(message, "logo.zip", b"PK", "application/zip")
    sections, warnings = _parse(message, index_email_attachments=False)
    assert len(sections) == 2
    assert warnings == ["2 attachment(s) not indexed (INDEX_EMAIL_ATTACHMENTS=true reads them)."]


def test_an_alternative_body_is_not_counted_as_an_attachment() -> None:
    message = _mail("Hello", "Plain words.")
    message.add_alternative("<p>Plain <img src='cid:logo'> words.</p>", subtype="html")
    message.get_payload()[1].add_related(b"GIF", "image", "gif", cid="<logo>")  # type: ignore[union-attr,index]
    assert _parse(message, index_email_attachments=False)[1] == []
    _attach(message, "a.txt", b"Extra.")
    assert _parse(message, index_email_attachments=False)[1][0].startswith("1 attachment(s)")


def test_a_bad_or_unknown_attachment_never_fails_the_email() -> None:
    message = _mail("Order 7")
    _attach(message, "broken.pdf", b"not a pdf", "application/pdf")
    _attach(message, "old.zip", b"PK", "application/zip")
    _attach(message, "good.txt", b"Still here.")
    message.add_attachment(b"sig", maintype="application", subtype="pgp-signature")
    sections, warnings = _parse(message)
    assert sections[-1].text == "Still here."
    assert "The attachment 'broken.pdf' couldn't be read and was left out." in warnings
    assert "Attachments of a type that isn't read: .zip." in warnings
    assert len(warnings) == 2


def test_attachments_past_the_limits_are_left_out_and_counted() -> None:
    message = _mail("Many")
    for number in range(23):
        _attach(message, f"{number}.txt", f"File {number}.".encode())
    sections, warnings = _parse(message)
    assert len(sections) == 22 and warnings[0].startswith("3 attachment(s) left out")
    big = _mail("Big")
    _attach(big, "a.txt", b"a" * 600)
    _attach(big, "b.txt", b"b" * 600)
    sections, warnings = _parse(big, max_upload_bytes=1000)
    assert [s.text[0] for s in sections[2:]] == ["a"]
    assert warnings[0].startswith("1 attachment(s) left out")


def test_a_mail_that_is_only_a_file_is_read() -> None:
    raw = (
        b"Subject: Scan\nMIME-Version: 1.0\nContent-Type: application/json\n"
        b'Content-Disposition: attachment; filename="r.json"\n\n{"total": 42}\n'
    )
    assert _told(_parse(raw)[0])[-1] == ("r.json › total", "total: 42")


def test_no_passage_crosses_from_one_attachment_to_another() -> None:
    message = _mail("Order", "Short body.")
    _attach(message, "a.txt", b"Alpha one.")
    _attach(message, "b.txt", b"Beta two.")
    book = xlsx_bytes({"S": [["City", "Cap"], ["Paris", 180], ["Oslo", 210]]})
    _attach(message, "c.xlsx", book, "application/octet-stream")
    settings = make_test_settings(index_email_attachments=True)
    chunks = chunk_sections(_parse(message)[0], settings, HeuristicTokenCounter())
    assert [chunk.text for chunk in chunks[-3:]] == [
        "Alpha one.",
        "Beta two.",
        "City: Paris; Cap: 180\nCity: Oslo; Cap: 210",
    ]
    assert chunks[-1].section == "c.xlsx › S · Rows 2-3"


def test_a_mailbox_keeps_each_attachment_on_its_message() -> None:
    first, second = _mail("One"), _mail("Two")
    _attach(second, "note.txt", b"In the second.")
    box = b"".join(b"From a Mon Jan 1 09:00:00 2024\n" + bytes(m) + b"\n" for m in (first, second))
    sections, _ = _parse(box, "box.mbox")
    assert (sections[-1].page, sections[-1].section) == (2, "note.txt › In the second.")
    warnings = _parse(box, "box.mbox", index_email_attachments=False)[1]
    assert warnings == ["1 attachment(s) not indexed (INDEX_EMAIL_ATTACHMENTS=true reads them)."]


def test_the_setting_makes_only_emails_stale() -> None:
    off, on = make_test_settings(), make_test_settings(index_email_attachments=True)
    changed = {
        name: chunking_fingerprint(off, name) != chunking_fingerprint(on, name)
        for name in ("a.eml", "a.msg", "a.mbox", "a.pdf", "a.docx")
    }
    expected = {"a.eml": True, "a.msg": True, "a.mbox": True, "a.pdf": False, "a.docx": False}
    assert changed == expected


# --- Outlook ------------------------------------------------------------------------------

_FREE, _END, _FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


_SECTOR = 512


_Tree = dict[str, Any]


def _compound_file(tree: _Tree) -> bytes:
    """A minimal OLE compound file of nested storages (dicts) and streams (bytes, padded
    to 4096 so that none needs the mini stream)."""

    entries: list[dict[str, Any]] = [{"name": "Root Entry", "kind": 5}]

    def add(items: _Tree) -> int:
        first = previous = _FREE
        for name in sorted(items, key=lambda n: (len(n), n.upper())):
            index = len(entries)
            value = items[name]
            entry: dict[str, Any] = {"name": name, "kind": 1 if isinstance(value, dict) else 2}
            entries.append(entry)
            if previous == _FREE:
                first = index
            else:
                entries[previous]["right"] = index
            previous = index
            if isinstance(value, dict):
                entry["child"] = add(value)
            else:
                entry["data"] = value.ljust(4096, b" " if "3701" in name else b"\x00")
        return first

    entries[0]["child"] = add(tree)
    directory_sectors = -(-len(entries) // 4)
    data_sectors = sum(len(e.get("data", b"")) // _SECTOR for e in entries)
    fat_sectors = 1
    while fat_sectors * 128 < fat_sectors + directory_sectors + data_sectors:
        fat_sectors += 1
    fat = [_FAT] * fat_sectors
    fat += [*range(fat_sectors + 1, fat_sectors + directory_sectors), _END]
    body = b""
    for entry in entries:
        if "data" in entry:
            entry["start"] = len(fat)
            count = len(entry["data"]) // _SECTOR
            fat += [*range(len(fat) + 1, len(fat) + count), _END]
            body += entry["data"]
    fat += [_FREE] * (fat_sectors * 128 - len(fat))
    directory = b""
    for entry in entries:
        name = (entry["name"] + "\x00").encode("utf-16-le")
        directory += (
            name.ljust(64, b"\x00")
            + struct.pack("<HBB", len(name), entry["kind"], 1)
            + struct.pack("<III", _FREE, entry.get("right", _FREE), entry.get("child", _FREE))
            + b"\x00" * 36
            + struct.pack("<II", entry.get("start", _END), len(entry.get("data", b"")))
            + b"\x00" * 4
        )
    header = (
        bytes.fromhex("D0CF11E0A1B11AE1")
        + b"\x00" * 16
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
        + b"\x00" * 6
        + struct.pack("<IIIIIIIII", 0, fat_sectors, fat_sectors, 0, 4096, _END, 0, _END, 0)
        + struct.pack("<109I", *range(fat_sectors), *[_FREE] * (109 - fat_sectors))
    )
    table = struct.pack(f"<{len(fat)}I", *fat)
    return header + table + directory.ljust(directory_sectors * _SECTOR, b"\x00") + body


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def _outlook_message() -> bytes:
    return _compound_file(
        {
            "__substg1.0_0037001F": _utf16("Order 7"),
            "__substg1.0_1000001F": _utf16("See attached."),
            "__attach_version1.0_#00000000": {
                "__substg1.0_3707001F": _utf16("invoice.csv"),
                "__substg1.0_37010102": b"Item,Total\nPen,4310",
            },
            "__attach_version1.0_#00000001": {
                "__substg1.0_3701000D": {
                    "__substg1.0_0037001F": _utf16("Deadline"),
                    "__substg1.0_1000001F": _utf16("The deadline moved to Friday."),
                    "__attach_version1.0_#00000000": {
                        "__substg1.0_3707001F": _utf16("x.txt"),
                        "__substg1.0_37010102": b"Inside the forwarded one.",
                    },
                },
            },
        }
    )


def test_outlook_attachments_and_forwarded_messages_are_read() -> None:
    sections, warnings = _parse(_outlook_message(), "m.msg")
    found = _told(sections)
    assert found[1] == ("Order 7", "See attached.") and not warnings
    assert found[2] == ("invoice.csv › Rows 2-2", "Item: Pen; Total: 4310")
    assert ("Forwarded: Deadline › Deadline", "The deadline moved to Friday.") in found
    assert found[-1][0].startswith("Forwarded: Deadline › x.txt › Inside")


def test_outlook_attachments_are_counted_when_they_are_not_read() -> None:
    _, warnings = _parse(_outlook_message(), "m.msg", index_email_attachments=False)
    assert warnings == ["2 attachment(s) not indexed (INDEX_EMAIL_ATTACHMENTS=true reads them)."]


@pytest.mark.parametrize("name", ["a.eml", "a.msg"])
def test_a_parser_called_on_its_own_reads_no_attachments(name: str) -> None:
    from api.parsers.eml import parse_eml_document
    from api.parsers.msg import parse_msg_document

    message = _mail("Order 7")
    _attach(message, "invoice.txt", b"The total due is 4,310 EUR.")
    if name == "a.eml":
        sections = parse_eml_document(name, bytes(message))
    else:
        sections = parse_msg_document(name, _outlook_message())
    assert len(sections) == 2


_MAIL = "Subject: Rates\nFrom: a@example.com\nMIME-Version: 1.0\n"


@pytest.mark.parametrize(
    ("raw", "said"),
    [
        (
            'Content-Type: text/csv; name="rates.csv"\n'
            'Content-Disposition: attachment; filename="rates.csv"\n\nItem,Price\nPump,40\n',
            "Item: Pump; Price: 40",
        ),
        ("Content-Type: message/rfc822\n\nSubject: Inner\n\nThe pump costs 40.\n", "pump costs 40"),
    ],
)
def test_an_email_that_is_only_its_attachment_is_read(raw: str, said: str) -> None:
    content = (_MAIL + raw).encode()
    on = make_test_settings(index_email_attachments=True)
    assert said in "\n".join(s.text for s in parse_document_bytes("m.eml", content, on))
    with collect_parse_warnings() as warnings:
        parse_document_bytes("m.eml", content, make_test_settings())
    assert "1 attachment(s) not indexed" in warnings[0]


def test_an_email_of_plain_text_has_no_attachment() -> None:
    with collect_parse_warnings() as warnings:
        parse_document_bytes("m.eml", (_MAIL + "\nHello.\n").encode(), make_test_settings())
    assert warnings == []


@pytest.mark.parametrize(
    ("name", "content_type", "label"),
    [
        ("Invoice No. 8841", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
        ("invoice", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
        ("order", "xml", ".xml"),
    ],
)
def test_an_attachment_without_a_suffix_is_read_by_its_type(
    monkeypatch: pytest.MonkeyPatch, name: str, content_type: str, label: str
) -> None:
    # As in the Docker image, which has no list of file types of the system's.
    known = attachments.mimetypes.MimeTypes()
    monkeypatch.setattr(attachments.mimetypes, "guess_extension", known.guess_extension)
    if label == ".xlsx":
        book, file = openpyxl.Workbook(), io.BytesIO()
        for row in (["Item", "Amount"], ["Valve", 412]):
            book.worksheets[0].append(row)
        book.save(file)
        content = file.getvalue()
    else:
        content = b"<order><item>Valve</item><amount>412</amount></order>"
    message = EmailMessage()
    message["Subject"] = "Boiler"
    message.set_content("See attached.")
    message.add_attachment(content, maintype="application", subtype=content_type, filename=name)
    settings = make_test_settings(index_email_attachments=True)
    with collect_parse_warnings() as warnings:
        sections = parse_document_bytes("m.eml", message.as_bytes(), settings)
    assert not warnings
    read = [each for each in sections if each.section.startswith(f"{name}{label} › ")]
    assert read and "412" in read[0].text

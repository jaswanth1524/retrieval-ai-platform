"""Outlook message (.msg) parsing: who, when and the subject, then the body.

A .msg file is an OLE compound document holding MAPI properties as streams named by
their tag (``__substg1.0_<id><type>``): strings as UTF-16 (type 001F) or the system code
page (001E), the HTML body as bytes (0102), and fixed-size values such as the sent time
in the ``__properties_version1.0`` stream. Attachments are storages of their own
(``__attach_version1.0_#...``), a forwarded message one holding the same streams again;
they are read as an .eml's are (``parsers.attachments``).
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any

from api.parsers.attachments import Attachment, attachment_sections
from api.parsers.common import (
    DEFAULT_SECTION,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    cap_section,
    normalize_text,
)
from api.parsers.html import parse_html_document
from api.parsers.text import declared_html_charset, read_text

# MAPI property ids.
_SUBJECT = "0037"
_SENDER_NAME = "0C1A"
_SENDER_ADDRESS = "5D01"
_DISPLAY_TO = "0E04"
_DISPLAY_CC = "0E03"
_BODY = "1000"
_HTML_BODY = "1013"
# An attachment's own: its bytes, or the message it is; its long and short names, its type
# and the id the HTML body shows it by.
_ATTACH_DATA = "__substg1.0_37010102"
_ATTACH_MESSAGE = "__substg1.0_3701000D"
_ATTACH_NAMES = ("3707", "3704")
_ATTACH_TYPE = "370E"
_ATTACH_CONTENT_ID = "3712"
# PR_CLIENT_SUBMIT_TIME (sent), then PR_MESSAGE_DELIVERY_TIME (received).
_TIME_TAGS = (0x00390040, 0x0E060040)
# A top-level message's property stream starts with a 32-byte header (an attached one's
# with 24), then 16-byte entries: tag, flags, value (8 bytes, a FILETIME for a time).
_PROPERTIES_STREAM = "__properties_version1.0"
_PROPERTIES_HEADER = 32
_ATTACHED_PROPERTIES_HEADER = 24
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
# A body stream past this is cut (an .msg is capped by MAX_UPLOAD_BYTES anyway).
_MAX_STREAM_BYTES = 32 * 1024 * 1024


def _stream(ole: Any, name: str) -> bytes | None:
    if not ole.exists(name):
        return None
    with ole.openstream(name) as handle:
        data: bytes = handle.read(_MAX_STREAM_BYTES)
    return data


def _string(ole: Any, prop: str, at: str = "") -> str:
    """A string property, UTF-16 when the file has it so, else in the code page."""

    unicode = _stream(ole, f"{at}__substg1.0_{prop}001F")
    if unicode is not None:
        return unicode.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
    ansi = _stream(ole, f"{at}__substg1.0_{prop}001E")
    if ansi is not None:
        return ansi.decode("cp1252", errors="replace").rstrip("\x00").strip()
    return ""


def _sent_at(ole: Any, at: str = "") -> str:
    """When it was sent (or received), as an ISO date and time in UTC; "" if absent."""

    data = _stream(ole, at + _PROPERTIES_STREAM)
    if not data:
        return ""
    found: dict[int, int] = {}
    header = _ATTACHED_PROPERTIES_HEADER if at else _PROPERTIES_HEADER
    for offset in range(header, len(data) - 15, 16):
        tag, _flags, value = struct.unpack_from("<IIQ", data, offset)
        if tag in _TIME_TAGS:
            found[tag] = value
    for tag in _TIME_TAGS:
        if found.get(tag):
            try:
                when = _FILETIME_EPOCH + timedelta(microseconds=found[tag] // 10)
            except OverflowError:
                continue
            return when.strftime("%Y-%m-%d %H:%M UTC")
    return ""


def parse_msg_document(filename: str, content: bytes) -> list[DocumentSection]:
    """Extract an Outlook message's headers and body.

    The headers come first as their own section (subject, from, to, cc, date), so "who
    sent it" and "when" are answerable and citable; then the plain-text body, or the
    HTML body through the HTML parser when there is no plain one. The subject labels
    the body, as for an .eml.
    """

    import olefile

    try:
        if not olefile.isOleFile(BytesIO(content)):
            raise DocumentParseError(f"'{filename}' is not an Outlook message.")
        ole = olefile.OleFileIO(BytesIO(content))
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Could not parse Outlook message '{filename}'.") from exc

    try:
        sections = _message_sections(ole, filename)
    except Exception as exc:
        raise DocumentParseError(f"Could not parse Outlook message '{filename}'.") from exc
    finally:
        ole.close()
    if not sections:
        raise EmptyDocumentError(f"Outlook message '{filename}' has no extractable text.")
    return sections


def _message_sections(ole: Any, filename: str, at: str = "") -> list[DocumentSection]:
    """The sections of the message whose streams are under the storage ``at`` ("": the
    file's own message), its attachments' after them."""

    subject = _string(ole, _SUBJECT, at)
    sender = _string(ole, _SENDER_NAME, at)
    address = _string(ole, _SENDER_ADDRESS, at)
    if address and address not in sender:
        sender = f"{sender} <{address}>" if sender else address
    headers = [
        ("Subject", subject),
        ("From", sender),
        ("To", _string(ole, _DISPLAY_TO, at)),
        ("Cc", _string(ole, _DISPLAY_CC, at)),
        ("Date", _sent_at(ole, at)),
    ]
    body = _string(ole, _BODY, at)
    html = _stream(ole, f"{at}__substg1.0_{_HTML_BODY}0102") if not body else None

    label = cap_section(subject) if subject else DEFAULT_SECTION
    sections: list[DocumentSection] = []
    header_text = normalize_text("\n".join(f"{name}: {value}" for name, value in headers if value))
    if header_text:
        sections.append(
            DocumentSection(
                filename=filename, page=1, section=label, text=header_text, boundary="semantic"
            )
        )
    if body and normalize_text(body):
        sections.append(
            DocumentSection(filename=filename, page=1, section=label, text=normalize_text(body))
        )
    elif html:
        try:
            markup = read_text(html, declared_html_charset(html))
        except UnicodeDecodeError:  # not what its byte-order mark says
            markup = html.decode("utf-8", errors="replace")
        try:
            sections.extend(parse_html_document(filename, markup, default_section=label))
        except EmptyDocumentError:
            pass
    sections.extend(attachment_sections(filename, _attached(ole, at)))
    return sections


def _attached(ole: Any, at: str) -> list[Attachment]:
    """What is attached to the message under ``at``, in the order of the storages."""

    inside = at.split("/")[:-1]
    storages = sorted(
        entry[-1]
        for entry in ole.listdir(streams=False, storages=True)
        if entry[:-1] == inside and entry[-1].startswith("__attach")
    )
    return [_attachment(ole, f"{at}{storage}/") for storage in storages]


def _attachment(ole: Any, at: str) -> Attachment:
    name = next((name for prop in _ATTACH_NAMES if (name := _string(ole, prop, at))), "")
    if ole.exists(at + _ATTACH_MESSAGE):
        inner = f"{at}{_ATTACH_MESSAGE}/"
        subject = _string(ole, _SUBJECT, inner)
        title = f"Forwarded: {subject}" if subject else name
        return Attachment(
            title,
            "message/rfc822",
            message=lambda: _message_sections(ole, title or "message", inner),
        )

    def content() -> bytes:
        return _stream(ole, at + _ATTACH_DATA) or b""

    inline = bool(_string(ole, _ATTACH_CONTENT_ID, at))
    return Attachment(name, _string(ole, _ATTACH_TYPE, at), inline, content)

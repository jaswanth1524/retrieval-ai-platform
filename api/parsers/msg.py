"""Outlook message (.msg) parsing: who, when and the subject, then the body.

A .msg file is an OLE compound document holding MAPI properties as streams named by
their tag (``__substg1.0_<id><type>``): strings as UTF-16 (type 001F) or the system code
page (001E), the HTML body as bytes (0102), and fixed-size values such as the sent time
in the ``__properties_version1.0`` stream. Attachments are storages of their own and are
not indexed (their count is logged), as for an .eml.
"""

from __future__ import annotations

import logging
import struct
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any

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

logger = logging.getLogger(__name__)

# MAPI property ids.
_SUBJECT = "0037"
_SENDER_NAME = "0C1A"
_SENDER_ADDRESS = "5D01"
_DISPLAY_TO = "0E04"
_DISPLAY_CC = "0E03"
_BODY = "1000"
_HTML_BODY = "1013"
# PR_CLIENT_SUBMIT_TIME (sent), then PR_MESSAGE_DELIVERY_TIME (received).
_TIME_TAGS = (0x00390040, 0x0E060040)
# A top-level message's property stream starts with a 32-byte header, then 16-byte
# entries: tag, flags, value (8 bytes, a FILETIME for a time).
_PROPERTIES_STREAM = "__properties_version1.0"
_PROPERTIES_HEADER = 32
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
# A body stream past this is cut (an .msg is capped by MAX_UPLOAD_BYTES anyway).
_MAX_STREAM_BYTES = 32 * 1024 * 1024


def _stream(ole: Any, name: str) -> bytes | None:
    if not ole.exists(name):
        return None
    with ole.openstream(name) as handle:
        data: bytes = handle.read(_MAX_STREAM_BYTES)
    return data


def _string(ole: Any, prop: str) -> str:
    """A string property, UTF-16 when the file has it so, else in the code page."""

    unicode = _stream(ole, f"__substg1.0_{prop}001F")
    if unicode is not None:
        return unicode.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
    ansi = _stream(ole, f"__substg1.0_{prop}001E")
    if ansi is not None:
        return ansi.decode("cp1252", errors="replace").rstrip("\x00").strip()
    return ""


def _sent_at(ole: Any) -> str:
    """When it was sent (or received), as an ISO date and time in UTC; "" if absent."""

    data = _stream(ole, _PROPERTIES_STREAM)
    if not data:
        return ""
    found: dict[int, int] = {}
    for offset in range(_PROPERTIES_HEADER, len(data) - 15, 16):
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
        subject = _string(ole, _SUBJECT)
        sender = _string(ole, _SENDER_NAME)
        address = _string(ole, _SENDER_ADDRESS)
        if address and address not in sender:
            sender = f"{sender} <{address}>" if sender else address
        headers = [
            ("Subject", subject),
            ("From", sender),
            ("To", _string(ole, _DISPLAY_TO)),
            ("Cc", _string(ole, _DISPLAY_CC)),
            ("Date", _sent_at(ole)),
        ]
        body = _string(ole, _BODY)
        html = _stream(ole, f"__substg1.0_{_HTML_BODY}0102") if not body else None
        attachments = sum(
            1
            for entry in ole.listdir(streams=False, storages=True)
            if entry[0].startswith("__attach")
        )
    except Exception as exc:
        raise DocumentParseError(f"Could not parse Outlook message '{filename}'.") from exc
    finally:
        ole.close()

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
    if attachments:
        logger.info("Outlook message %s: %d attachment(s) not indexed.", filename, attachments)
    if not sections:
        raise EmptyDocumentError(f"Outlook message '{filename}' has no extractable text.")
    return sections

"""Email (.eml) parsing: headers, the message body, then what is attached to it."""

from __future__ import annotations

from email import policy
from email.message import EmailMessage, MIMEPart
from email.parser import BytesParser

from api.parsers.attachments import Attachment, attachment_sections
from api.parsers.common import (
    DEFAULT_SECTION,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    cap_section,
    clean_text,
    normalize_text,
)
from api.parsers.html import parse_html_document
from api.parsers.text import declared_html_charset, read_text

_HEADERS = ("Subject", "From", "To", "Cc", "Date")
# A text part's charset when it names none that says anything (the last is how a mailer
# running without a locale spells ASCII).
_NO_CHARSET = (None, "us-ascii", "ascii", "ansi_x3.4-1968")


def parse_eml_document(filename: str, content: bytes) -> list[DocumentSection]:
    """Extract an email's headers and body.

    The headers come first, as their own section, so "who sent the invoice" and "when"
    are answerable and citable. The body prefers the plain-text part and falls back to
    the HTML one (through the HTML parser); a message of several parts has each read.
    The subject is the section label of a plain-text body. Attachments and forwarded
    messages follow as sections of their own (``parsers.attachments``).
    """

    try:
        message = BytesParser(policy=policy.default).parsebytes(content)
    except Exception as exc:
        raise DocumentParseError(f"Could not parse email '{filename}'.") from exc
    if not isinstance(message, EmailMessage):
        raise DocumentParseError(f"Could not parse email '{filename}'.")

    try:
        return _message_sections(filename, message)
    except (DocumentParseError, EmptyDocumentError):
        raise
    except Exception as exc:  # malformed Content-* headers: many types
        raise DocumentParseError(f"Could not parse email '{filename}'.") from exc


def _header(message: EmailMessage, name: str) -> str:
    """A header's value; as the file has it when it is too malformed to decode (the
    standard library raises AttributeError or IndexError on some)."""

    try:
        return str(message.get(name) or "")
    except Exception:  # noqa: BLE001 - see above
        raw = next((v for key, v in message.raw_items() if key.lower() == name.lower()), "")
        return " ".join(str(raw).split())


def _message_sections(filename: str, message: EmailMessage) -> list[DocumentSection]:
    subject = _header(message, "Subject").strip()
    label = cap_section(subject) if subject else DEFAULT_SECTION
    values = {name: _header(message, name) for name in _HEADERS}
    header_text = normalize_text(
        "\n".join(f"{name}: {value}" for name, value in values.items() if value)
    )
    sections: list[DocumentSection] = []
    if header_text:
        sections.append(
            DocumentSection(
                filename=filename, page=1, section=label, text=header_text, boundary="semantic"
            )
        )

    for body in _bodies(message):
        text = _part_text(body)
        if body.get_content_subtype() == "html":
            try:
                # The subject, not the HTML's <title> (often generic or absent), labels
                # the text before the body's first heading — as for a plain-text body.
                sections.extend(parse_html_document(filename, text, default_section=label))
            except EmptyDocumentError:
                pass
        elif normalize_text(text):
            sections.append(
                DocumentSection(filename=filename, page=1, section=label, text=normalize_text(text))
            )

    sections.extend(
        attachment_sections(filename, [_attachment(part) for part in _attached(message)])
    )
    if not sections:
        raise EmptyDocumentError(f"Email '{filename}' has no extractable text.")
    return sections


def _bodies(part: MIMEPart) -> list[MIMEPart]:
    """Every text a reader of ``part`` sees, in order: one of an alternative (plain
    before HTML), all of a mixed message. Only the first used to be read, so a mailing
    list's footer hid the HTML message above it."""

    if part.get_content_maintype() == "multipart" and part.get_content_type() not in (
        "multipart/alternative",
        "multipart/related",
    ):
        return [
            body
            for index, child in enumerate(part.iter_parts())
            # A later part with a file name is an attachment, however it is marked.
            if not child.is_attachment() and (index == 0 or not child.get_filename())
            for body in _bodies(child)
        ]
    body = part.get_body(preferencelist=("plain", "html"))
    if body is not None and not clean_text(_part_text(body)).strip():
        # Some mailers send a blank plain part beside the real HTML one.
        body = part.get_body(preferencelist=("html",)) or body
    return [body] if body is not None else []


def _attached(part: MIMEPart) -> list[MIMEPart]:
    """What is attached under ``part``: every part ``_bodies`` doesn't read as the
    message's text. (``iter_attachments`` counts the text's own container as one.)"""

    kind = part.get_content_type()
    if part.get_content_maintype() != "multipart":
        # A scanner's or a report's mail: nothing but the file, which may be text.
        return [] if _bodies(part) else [part]
    found: list[MIMEPart] = []
    for index, child in enumerate(part.iter_parts()):
        if child.get_content_maintype() == "multipart" and not child.is_attachment():
            found.extend(_attached(child))
        elif child.is_attachment() or (index and child.get_filename()):
            found.append(child)
        elif child.get_content_maintype() != "text" and not (
            kind == "multipart/alternative" and child.get_content_maintype() != "message"
        ):
            found.append(child)
    return found


def _attachment(part: MIMEPart) -> Attachment:
    kind = part.get_content_type()
    name = part.get_filename() or ""
    inline = not part.is_attachment() and bool(part.get("Content-ID"))
    if kind == "message/rfc822":
        inner = part.get_payload()
        message = inner[0] if isinstance(inner, list) and inner else None
        if isinstance(message, EmailMessage):
            forwarded = message
            subject = _header(forwarded, "Subject").strip()
            title = name or (f"Forwarded: {subject}" if subject else "")
            return Attachment(
                title, kind, message=lambda: _message_sections(title or "message", forwarded)
            )

    def content() -> bytes:
        payload = part.get_payload(decode=True)
        return payload if isinstance(payload, bytes) else b""

    return Attachment(name, kind, inline, content)


def _part_text(part: MIMEPart) -> str:
    """A text part's content, decoded; an unknown charset falls back to UTF-8."""

    if part.get_content_charset() in _NO_CHARSET:
        # get_content() reads these as ASCII and replaces every other byte, but a body
        # that says nothing of its charset is mostly UTF-8 or windows-1252.
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            html = part.get_content_subtype() == "html"
            try:
                return read_text(payload, declared_html_charset(payload) if html else None)
            except UnicodeDecodeError:  # not what its byte-order mark says
                return payload.decode("utf-8", errors="replace")
    try:
        content = part.get_content()
    except (LookupError, UnicodeError):
        payload = part.get_payload(decode=True)
        return payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else ""
    return content if isinstance(content, str) else ""

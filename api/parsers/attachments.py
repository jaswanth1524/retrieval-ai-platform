"""Files attached to an email, read as part of it (INDEX_EMAIL_ATTACHMENTS, off).

"What does the attached invoice say?" had no answer: attachments were dropped. Each one
of a type DocRAG reads goes through that type's parser, and a forwarded message through
the mail one; their text becomes sections of the email, labelled "invoice.pdf › Totals",
so deleting, re-uploading, syncing or exporting the email takes them along. Off, the
reader of the job result is told how many were left out.

``documents.parse_document_bytes`` opens a ``reading_attachments`` block around a parse;
the mail parsers hand what they find to ``attachment_sections``. One bad attachment is a
warning, never a failed email.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import mimetypes
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath

from api.parsers.common import DocumentSection, cap_section, note_parse_warning

logger = logging.getLogger(__name__)

# File types an email is, which INDEX_EMAIL_ATTACHMENTS changes the text of.
MAIL_EXTENSIONS = frozenset({".eml", ".msg", ".mbox"})
MAX_ATTACHMENTS = 20  # read per message
MAX_FORWARD_DEPTH = 2  # a forwarded message in a forwarded message; not one deeper
# The share of PARSE_TIMEOUT_SECONDS after which no further attachment is started: past
# the limit the whole email's parse is stopped, its own text lost with it.
_TIME_SHARE = 0.5
_NAME_CHARS = 60
# Parts that are never something to read: signatures, delivery reports.
_SILENT_TYPES = frozenset(
    {
        "application/pgp-signature",
        "application/pgp-encrypted",
        "application/pkcs7-signature",
        "application/x-pkcs7-signature",
        "message/delivery-status",
        "text/rfc822-headers",
    }
)

# The suffix of a type ``mimetypes`` may not know (it reads the system's list, and the
# Docker image has none) or names after another kind of file (".xsl" for XML).
_OPEN_XML = "application/vnd.openxmlformats-officedocument."
_SUFFIXES = {
    f"{_OPEN_XML}wordprocessingml.document": ".docx",
    f"{_OPEN_XML}spreadsheetml.sheet": ".xlsx",
    f"{_OPEN_XML}presentationml.presentation": ".pptx",
    f"{_OPEN_XML}presentationml.slideshow": ".ppsx",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    "application/vnd.ms-outlook": ".msg",
    "application/epub+zip": ".epub",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
    "application/xml": ".xml",
    "text/xml": ".xml",
}
# Types that say nothing of what a file is: the sender's program knew none.
_VAGUE_TYPES = frozenset({"", "application/octet-stream", "text/plain"})


@dataclass(frozen=True)
class Attachment:
    name: str
    content_type: str = ""
    # A picture the message shows in its text (a logo, a signature's icon).
    inline: bool = False
    # Its bytes; or, for a forwarded message, its sections read by the mail parser.
    content: Callable[[], bytes] | None = None
    message: Callable[[], list[DocumentSection]] | None = None


@dataclass
class _Reading:
    """One parse's attachments: how to read them, what may still be, what wasn't."""

    parsers: Callable[[str], Callable[[str, bytes], list[DocumentSection]] | None] | None
    bytes_left: int
    stop_at: float | None = None
    depth: int = 0
    # Left out because the setting is off; for a type not read; past a limit.
    unread: int = 0
    unsupported: dict[str, None] = field(default_factory=dict)
    over: int = 0


_reading: contextvars.ContextVar[_Reading | None] = contextvars.ContextVar(
    "attachments", default=None
)


@contextlib.contextmanager
def reading_attachments(
    parsers: Callable[[str], Callable[[str, bytes], list[DocumentSection]] | None] | None,
    max_bytes: int,
    timeout_seconds: float,
) -> Iterator[None]:
    """Read the attachments of a mail parsed in the block with ``parsers`` (a file
    suffix's parser, or None for a type not read); with None, count and report them."""

    stop_at = time.monotonic() + timeout_seconds * _TIME_SHARE if timeout_seconds > 0 else None
    state = _Reading(parsers, max_bytes, stop_at)
    token = _reading.set(state)
    try:
        yield
    finally:
        _reading.reset(token)
    if state.unread:
        note_parse_warning(
            f"{state.unread} attachment(s) not indexed (INDEX_EMAIL_ATTACHMENTS=true reads them)."
        )
    if state.unsupported:
        note_parse_warning(
            f"Attachments of a type that isn't read: {', '.join(list(state.unsupported)[:10])}."
        )
    if state.over:
        note_parse_warning(
            f"{state.over} attachment(s) left out: past the limits on their number "
            f"({MAX_ATTACHMENTS} a message), size, nesting or reading time."
        )


def attachment_sections(filename: str, found: Sequence[Attachment]) -> list[DocumentSection]:
    """``found`` read as sections of the email ``filename``; ``[]`` when they aren't
    read, which the job result then says."""

    state = _reading.get()
    wanted = [
        item for item in found if item.content_type not in _SILENT_TYPES and not _decoration(item)
    ]
    if state is None or not wanted:
        return []
    if state.parsers is None:
        state.unread += len(wanted)
        return []
    if state.depth >= MAX_FORWARD_DEPTH:
        state.over += len(wanted)
        return []
    state.over += max(0, len(wanted) - MAX_ATTACHMENTS)
    sections: list[DocumentSection] = []
    state.depth += 1
    try:
        for position, item in enumerate(wanted[:MAX_ATTACHMENTS], start=1):
            sections.extend(_read(state, filename, item, position))
    finally:
        state.depth -= 1
    return sections


def _decoration(item: Attachment) -> bool:
    suffix = PurePosixPath(item.name).suffix.lower()
    kind = item.content_type or mimetypes.guess_type(f"a{suffix}")[0] or ""
    return item.inline and kind.startswith("image/")


def _read(state: _Reading, filename: str, item: Attachment, position: int) -> list[DocumentSection]:
    name = _plain_name(item)
    if state.stop_at is not None and time.monotonic() > state.stop_at:
        state.over += 1
        return []
    try:
        if item.message is not None:
            read = item.message()
        else:
            parse = state.parsers(PurePosixPath(name).suffix.lower()) if state.parsers else None
            if parse is None and state.parsers and item.content_type not in _VAGUE_TYPES:
                # "Invoice No. 8841" ends in no suffix: its type says what it is.
                suffix = _suffix_of_type(item.content_type)
                if (parse := state.parsers(suffix)) is not None:
                    name += suffix
            if parse is None:
                state.unsupported.setdefault(PurePosixPath(name).suffix.lower() or name)
                return []
            content = item.content() if item.content is not None else b""
            if len(content) > state.bytes_left:
                state.over += 1
                return []
            state.bytes_left -= len(content)
            read = parse(name, content)
    except Exception as exc:  # noqa: BLE001 - one bad attachment never fails the email
        logger.info("Email %s: attachment %r not read: %r", filename, name, exc)
        note_parse_warning(f"The attachment '{name}' couldn't be read and was left out.")
        return []
    label = name[:_NAME_CHARS]
    return [
        replace(
            section,
            filename=filename,
            section=cap_section(f"{label} › {section.section}"),
            row_label_prefix=f"{label} › {section.row_label_prefix[:_NAME_CHARS]}"
            if section.line_rows is not None
            else section.row_label_prefix,
            # One passage never holds the text of two attachments, nor of one and the mail.
            part=f"{position}:{name}/{section.part}",
        )
        for section in read
    ]


def _plain_name(item: Attachment) -> str:
    """The attachment's name on one line and without a path, with a suffix from its
    content type when it has none."""

    name = " ".join(item.name.replace("\\", "/").rsplit("/", 1)[-1].split())
    if item.message is not None:
        return name or "Forwarded message"
    if not PurePosixPath(name).suffix:
        name = (name or "attachment") + _suffix_of_type(item.content_type)
    return name


def _suffix_of_type(content_type: str) -> str:
    return _SUFFIXES.get(content_type) or mimetypes.guess_extension(content_type) or ""

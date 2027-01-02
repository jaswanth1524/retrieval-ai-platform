"""Document parsing and chunking utilities."""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from typing import ClassVar, NamedTuple
from zipfile import ZipFile

from pypdf import PdfReader

from api.chunking import (
    TokenCounter,
    _group_sections_for_windowing,
    _sentence_units,
    _window_units,
    join_units,
    merge_tiny_semantic_sections,
    window_label,
    window_pages,
)
from api.parsers.attachments import MAIL_EXTENSIONS, reading_attachments
from api.parsers.common import (
    DEFAULT_SECTION,
    DocumentError,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    UnsupportedDocumentError,
    cap_section,
    clean_text,
    infer_section,
    keeping_struck_out,
    normalize_text,
)
from api.parsers.csv import parse_csv_document
from api.parsers.docx import parse_docx_document
from api.parsers.eml import parse_eml_document
from api.parsers.epub import parse_epub_document
from api.parsers.html import parse_html_document
from api.parsers.image import IMAGE_EXTENSIONS, ocr_available, parse_image_document
from api.parsers.ipynb import parse_ipynb_document
from api.parsers.mbox import parse_mbox_document
from api.parsers.msg import parse_msg_document
from api.parsers.odp import parse_odp_document
from api.parsers.ods import parse_ods_document
from api.parsers.odt import parse_odt_document
from api.parsers.pdf import parse_pdf_document
from api.parsers.pptx import parse_pptx_document
from api.parsers.rtf import parse_rtf_document
from api.parsers.structured import (
    CODE_EXTENSIONS,
    parse_code_document,
    parse_json_document,
    parse_jsonl_document,
    parse_xml_document,
)
from api.parsers.subtitles import parse_subtitles_document
from api.parsers.text import (
    declared_html_charset,
    declared_xml_encoding,
    decode_text_document,
    looks_like_markdown,
    parse_markdown_document,
    parse_plain_text_document,
)
from api.parsers.xlsx import parse_xlsx_document
from api.settings import AppSettings

# Re-exported: the parser types and helpers callers have always imported from here.
# Deliberately not the parsers' internals (PdfReader, _extract_pdf_tables, ...): a test
# patching those must patch the parser module that uses them.
__all__ = [
    "CHUNKER_VERSION",
    "DEFAULT_SECTION",
    "MAX_FILENAME_BYTES",
    "MAX_TAGS_PER_DOCUMENT",
    "PARSERS",
    "CORE_EXTENSIONS",
    "SUPPORTED_EXTENSIONS",
    "ChunkConfigError",
    "DocumentChunk",
    "DocumentError",
    "DocumentNotFoundError",
    "DocumentParseError",
    "DocumentSection",
    "EmptyDocumentError",
    "UnsupportedDocumentError",
    "build_chunk_id",
    "chunk_sections",
    "chunking_fingerprint",
    "contextual_text",
    "infer_section",
    "looks_like_markdown",
    "merge_tiny_semantic_sections",
    "normalize_document_name",
    "normalize_filename",
    "validate_document_name",
    "normalize_tags",
    "normalize_text",
    "parse_document_bytes",
    "parse_markdown_document",
    "validate_upload_filename",
]


logger = logging.getLogger(__name__)


Parser = Callable[[str, bytes, AppSettings | None], list[DocumentSection]]


def _parse_txt(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    text = decode_text_document(filename, content)
    if looks_like_markdown(text):
        return parse_markdown_document(filename, text)
    return parse_plain_text_document(filename, text)


def _parse_markdown(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_markdown_document(filename, decode_text_document(filename, content))


def _parse_html(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_html_document(
        filename, decode_text_document(filename, content, declared_html_charset(content))
    )


def _parse_csv(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    text = decode_text_document(filename, content, strip=False)
    return parse_csv_document(filename, text, settings)


def _hidden(settings: AppSettings | None) -> bool:
    """Whether hidden Office content is indexed (INDEX_HIDDEN_CONTENT; off)."""

    return bool(settings is not None and settings.index_hidden_content)


def _parse_docx(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_docx_document(filename, content, hidden=_hidden(settings))


def _parse_msg(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_msg_document(filename, content)


def _parse_epub(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_epub_document(filename, content)


def _parse_eml(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_eml_document(filename, content)


def _parse_pptx(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_pptx_document(filename, content, hidden=_hidden(settings))


def _parse_odt(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_odt_document(filename, content, hidden=_hidden(settings))


def _parse_mbox(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_mbox_document(filename, content)


def _parse_odp(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_odp_document(filename, content, hidden=_hidden(settings))


def _parse_ipynb(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_ipynb_document(filename, decode_text_document(filename, content))


def _parse_json(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_json_document(filename, decode_text_document(filename, content))


def _parse_jsonl(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_jsonl_document(filename, decode_text_document(filename, content))


def _parse_tsv(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_csv_document(
        filename,
        decode_text_document(filename, content, strip=False),
        settings,
        delimiter="\t",
    )


def _parse_xml(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    text = decode_text_document(filename, content, declared_xml_encoding(content))
    return parse_xml_document(filename, content, text)


def _parse_code(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_code_document(filename, decode_text_document(filename, content))


def _parse_rtf(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_rtf_document(filename, content, hidden=_hidden(settings))


def _parse_subtitles(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    return parse_subtitles_document(filename, decode_text_document(filename, content))


def _parse_markup_text(
    filename: str, content: bytes, settings: AppSettings | None
) -> list[DocumentSection]:
    # reStructuredText, AsciiDoc, LaTeX: read as plain text (their markup stays in the
    # text, where it costs little; the paragraphs are what matter for search).
    return parse_plain_text_document(filename, decode_text_document(filename, content))


# Text formats with markup of their own, indexed as plain text.
MARKUP_TEXT_EXTENSIONS = frozenset({".rst", ".adoc", ".asciidoc", ".tex", ".org"})


# One parser per supported suffix (api/parsers/*); adding a format is one entry here.
PARSERS: dict[str, Parser] = {
    ".pdf": parse_pdf_document,
    ".docx": _parse_docx,
    # Macro-enabled Office files: the same formats (the macros are never read or run).
    ".docm": _parse_docx,
    ".epub": _parse_epub,
    ".eml": _parse_eml,
    ".msg": _parse_msg,
    ".xlsx": parse_xlsx_document,
    ".xlsm": parse_xlsx_document,
    ".pptx": _parse_pptx,
    ".pptm": _parse_pptx,
    ".ppsx": _parse_pptx,
    ".md": _parse_markdown,
    ".markdown": _parse_markdown,
    ".html": _parse_html,
    ".htm": _parse_html,
    ".xhtml": _parse_html,
    ".csv": _parse_csv,
    ".tsv": _parse_tsv,
    ".txt": _parse_txt,
    ".odt": _parse_odt,
    ".ods": parse_ods_document,
    ".odp": _parse_odp,
    ".mbox": _parse_mbox,
    ".ipynb": _parse_ipynb,
    ".json": _parse_json,
    ".jsonl": _parse_jsonl,
    ".ndjson": _parse_jsonl,
    ".xml": _parse_xml,
    ".rtf": _parse_rtf,
    ".srt": _parse_subtitles,
    ".vtt": _parse_subtitles,
    **dict.fromkeys(MARKUP_TEXT_EXTENSIONS, _parse_markup_text),
    **dict.fromkeys(CODE_EXTENSIONS, _parse_code),
    # Images only with the ocr extra: offering them without it would accept an upload
    # that can only fail.
    **(dict.fromkeys(IMAGE_EXTENSIONS, parse_image_document) if ocr_available() else {}),
}
SUPPORTED_EXTENSIONS = frozenset(PARSERS)
# Supported whatever is installed: the frontend's fallback list names exactly these.
CORE_EXTENSIONS = SUPPORTED_EXTENSIONS - IMAGE_EXTENSIONS


# Chunker output format version — bumped when the chunking algorithm changes in a way
# that alters chunk contents (v2: token-aware, sentence-boundary windowing). Not a
# collection-level check: the vector space is unchanged (same embedding model), so old
# and new chunks stay mutually queryable — a hard refusal would punish existing corpora
# for a quality improvement. Instead it is stamped per point and part of
# ``chunking_fingerprint``, so documents chunked by an older version are listed as stale.
# v3: token counts exclude [CLS]/[SEP] per unit (reserved once per chunk instead), so
# windows fill their budget rather than stopping ~2 tokens short per sentence.
# v4: section labels capped at 120 characters in every parser (Markdown headings weren't),
# no headings detected inside fenced code blocks, CSV labels use spreadsheet row numbers,
# and a long filename/section prefix can no longer shrink the window budget to a token.
# v5: table rows (CSV, XLSX, Markdown tables) are never split, and a table chunk is
# labelled with the rows it holds; a chunk crossing pages records its last page
# (``page_end``); tiny sections are only merged within a page; chunk ids come from the
# content, not the position, so they survive an edit elsewhere in the document.
# v6: HTML keeps its main content only (<main>, a lone <article>, or the page without
# its nav/header/footer/aside), its tables as one self-describing line per row, and
# paragraph and list-item boundaries; an HTML file's <meta charset> is honoured. PDF
# lines repeated at the top or bottom of most pages (running headers, footers, page
# numbers) are dropped.
# v7: a run of short sections becomes a section of its own (labelled by its first)
# instead of being folded into its neighbours; a PDF edge line is matched with its digits
# ignored only when it reads as a page number ("Article 3" stays); HTML keeps text outside
# a <main>/<article> that holds less than half the page, and chrome tags inside content;
# the fallback token counter counts CJK, digits and punctuation.
# v8: every parsed text has ligature characters written out and soft hyphens / zero-width
# characters removed; a PDF font whose /ToUnicode map contradicts the ligature glyphs its
# /Differences names is read by the glyphs; words broken over a PDF line end are rejoined;
# a book's running head with its page number is dropped (one that changes by subsection
# keeps its title, without the number); a scanned page with only a stamp
# of text is OCR'd; DOCX reads content controls, tracked insertions and simple fields,
# reads a merged cell once and labels table rows by their header; "|" in a PDF table cell
# is escaped.
# v9: a line break inside a table cell (CSV, XLSX, HTML, PPTX, DOCX) is a space, so a row stays
# one line and keeps its row label; a PDF page whose tables pdfplumber can't read no
# longer drops the tables of every other page; a stamped scan page OCR doesn't read keeps
# its stamp's text.
# Not bumped (pass 12): table rows are joined by line breaks in the chunk text
# (``chunking.join_units``) so a citation quotes one row. Chunk boundaries are
# unchanged and only table chunks' text differs; a bump would have made every document
# stale and re-embedded (vector reuse keys on the fingerprint) for that.
# v10: no passage is only a repeat of the end of the one before it (the overlap, when the
# next sentence didn't fit beside it: 5% of the passages of a long Markdown document); the
# one before gives that text up. RTF, ODT, DOCX and XML text that was read wrongly (dropped
# dashes, notes run into numbers) is read right.
# v11: files read wrongly before are read right: PDF first and last lines ending in a number
# ("Invoice No: 1042") and wrapped table cells, declared charsets other than UTF-8, ODF text
# boxes, comments and merged cells, CSV with Excel's "sep=" line, rolling subtitles, mail
# with a blank plain part. Text that was read right, and every chunk of it, is unchanged.
# Stamped on every point (``DocumentChunk.chunker_version``); a document whose points
# carry an older version is listed as stale, and re-indexing it applies this one.
CHUNKER_VERSION = 11

# Raised when what one format's files are read as changes and the others' isn't: those
# files alone are listed as stale, where a new CHUNKER_VERSION re-embeds the whole corpus.
# A type not named here has revision 0, and the fingerprint it always had.
# 1 (pass 49): titles above a spreadsheet's header, percent and currency signs, Word's
# automatic numbers, struck-out text left out (in HTML, so in mail and EPUB too), the
# field names of data XML, titles and two-row headers merged across a table.
PARSER_REVISIONS: dict[str, int] = dict.fromkeys(
    (
        ".xlsx", ".xlsm", ".csv", ".tsv", ".ods",
        ".docx", ".docm", ".odt", ".odp", ".rtf", ".pptx", ".pptm",
        ".html", ".htm", ".epub", ".eml", ".msg", ".mbox",
        ".xml",
    ),
    1,
)  # fmt: skip
# Excel: codes with their zeros ("00007"), durations in hours ("30:00:00").
PARSER_REVISIONS |= {".xlsx": 2, ".xlsm": 2}
# Pass 54. Table rows and list items stay whole, a Word heading in a style of its own starts
# a section, a web page's or email's layout table keeps its headings and inner tables. Excel:
# two tables on a sheet are read as two, numbers show fifteen digits.
PARSER_REVISIONS |= dict.fromkeys(
    (
        ".docx", ".docm", ".odt", ".odp", ".pptx", ".pptm", ".ppsx",
        ".html", ".htm", ".xhtml", ".epub", ".eml", ".msg", ".mbox",
    ),
    2,
)  # fmt: skip
PARSER_REVISIONS |= {".xlsx": 3, ".xlsm": 3}
# Pass 55. Every row of a Markdown table names its columns; source code, configuration, logs
# and fenced code keep their lines and indentation. A .txt is read as Markdown when it has
# headings, so those too (and with them the ones in an old Russian, Greek or Asian
# encoding, which were read as Western text before).
PARSER_REVISIONS |= dict.fromkeys((".md", ".markdown", ".ipynb", ".txt", *CODE_EXTENSIONS), 1)


# The smallest share of CHUNK_SIZE_TOKENS a window keeps for text, whatever the
# filename › section prefix costs. Without a floor a long name left one token per
# window: each chunk was a single word, embedded under a prefix many times its size.
_MIN_BUDGET_SHARE = 4


def chunking_fingerprint(settings: AppSettings, filename: str = "") -> str:
    """A short hash of everything that decides the chunks of a document named
    ``filename`` (its type can have a revision of its own: ``PARSER_REVISIONS``).

    Stamped on every point at ingest, so a document chunked under other settings —
    ``CHUNK_SIZE_TOKENS``, overlap, the dense model's tokenizer, a ``CHUNKER_VERSION``
    bump — is listed as stale and can be re-indexed, instead of only a version bump
    being noticed.
    """

    decided_by = {
        "chunker_version": CHUNKER_VERSION,
        "chunk_size_tokens": int(settings.chunk_size_tokens),
        "chunk_overlap_tokens": int(settings.chunk_overlap_tokens),
        "min_section_words": int(settings.min_section_words),
        "csv_rows_per_section": int(settings.csv_rows_per_section),
        "dense_embedding_model": settings.dense_embedding_model,
    }
    # Options that change the text itself, named only while on: off, the fingerprint is
    # what it was before they existed, so nothing is listed as stale.
    optional: dict[str, bool | float] = {
        "pdf_table_rows": bool(settings.pdf_table_rows),
        "ocr_min_confidence": float(settings.ocr_min_confidence),
        "ocr_reading_order": bool(settings.ocr_reading_order),
        "ocr_images_on_text_pages": bool(settings.ocr_images_on_text_pages),
    }
    suffix = PurePosixPath(filename).suffix.lower()
    optional["parser_revision"] = PARSER_REVISIONS.get(suffix, 0)
    if suffix in MAIL_EXTENSIONS:
        optional["index_email_attachments"] = bool(settings.index_email_attachments)
        # An attached Markdown or code file is read as one on its own is.
        optional["attached_text"] = bool(settings.index_email_attachments)
    if suffix == ".pdf" or optional.get("index_email_attachments"):
        # Titles and two-row headers in tables read as rows: only files that can hold a PDF.
        optional["pdf_table_headers"] = bool(settings.pdf_table_rows)
    decided_by.update({name: value for name, value in optional.items() if value})
    return sha256(json.dumps(decided_by, sort_keys=True).encode()).hexdigest()[:12]


class ChunkConfigError(DocumentError):
    """Raised when chunk-sizing configuration is invalid."""


class DocumentNotFoundError(RuntimeError):
    """Raised when a filename has no indexed chunks in the collection.

    Deliberately not a ``DocumentError`` subclass — that hierarchy maps to 400
    (user-correctable upload errors); "no such indexed document" is a 404.
    """


@dataclass(frozen=True)
class DocumentSource:
    """Where a URL-ingested document came from (stamped on its chunks)."""

    url: str
    etag: str | None = None
    last_modified: str | None = None
    # How often the scheduled refresh checks it, in minutes: None = the server's
    # URL_REFRESH_INTERVAL_MINUTES, 0 = never.
    refresh_minutes: int | None = None
    # The interval is the document's own, read before a fetch or a queue wait: the
    # write takes whatever it holds then, under the filename lock, so a
    # PATCH .../refresh-settings landing meanwhile isn't undone. ``refresh_minutes``
    # is used only when the document is gone or now comes from another URL.
    carry_refresh: bool = False
    # Where the fetch ended, after any redirects (``url_fetch.final_address``): a refresh
    # that ends elsewhere doesn't replace the document. None: not known (yet).
    final_url: str | None = None


class CarriedDetails(NamedTuple):
    """What a new version of an indexed document keeps from the one it replaces, read
    under its filename lock (``VectorRepository.carried_details``)."""

    tags: tuple[str, ...] = ()
    watched_from: str | None = None
    source_url: str | None = None
    source_refresh_minutes: int | None = None


@dataclass(frozen=True)
class DocumentChunk:
    """A chunk ready for embedding and storage with citation metadata.

    ``ordinal`` is the chunk's 1-based position within its source document (stable
    across re-ingests of the same content) — stored in the payload so retrieval can
    fetch a chunk's immediate neighbors for small-to-big context expansion without
    needing a separate ordering scheme.
    """

    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    ordinal: int = 1
    # The chunk's last page when it runs past ``page`` (a chunk crossing a page break);
    # None when it is on one page. Absent on points indexed before CHUNKER_VERSION 5.
    page_end: int | None = None
    # Document-level metadata, the same value stamped onto every chunk of one ingest
    # (redundant per-point storage, same tradeoff as `filename` itself) — set by
    # IngestService.ingest, which is the first place both the upload time and the raw
    # byte count are known. None on chunks built directly in tests/other call sites
    # that skip that stamping, and permanently None on points ingested before this
    # field existed (their stored payload simply lacks the key).
    byte_size: int | None = None
    uploaded_at: float | None = None
    # CHUNKER_VERSION that produced this chunk, so a document chunked by an older
    # algorithm can be found and re-indexed from its stored original. None (key absent)
    # on points indexed before it was stamped — those count as stale.
    chunker_version: int | None = None
    # Document-level labels (PATCH /documents/{filename}/tags), stamped on every chunk
    # so a question can be scoped by tag with the same payload filter as by filename.
    tags: tuple[str, ...] = ()
    # ``chunking_fingerprint(settings)`` at ingest, and which token counter sized the
    # chunks ("hf" or "heuristic", see api/chunking.py). Absent on older points.
    chunking_fingerprint: str | None = None
    token_counter: str | None = None
    # SHA-256 of the uploaded bytes (every chunk of one ingest), so an upload of the
    # same bytes can be recognized and left alone, and how many chunks that ingest
    # wrote: a failed ingest leaves fewer points than it says, and is not "complete".
    # Absent on older points.
    content_sha256: str | None = None
    document_chunks: int | None = None
    # Where a document fetched by URL (POST /documents/from-url) came from, with the
    # validators the server sent, for a refresh. Absent on uploads.
    source_url: str | None = None
    source_etag: str | None = None
    source_last_modified: str | None = None
    source_refresh_minutes: int | None = None
    source_final_url: str | None = None
    # The watched folder (WATCH_DIR, resolved) a document is kept in step with: how the
    # watcher knows, after a restart, which documents are its own to delete when their
    # file is gone. Carried over by re-uploads and re-indexes, as tags are.
    watched_from: str | None = None
    # The file's own last-modified (else creation) date, Unix seconds, from a PDF's or
    # Office file's properties; None when it has none.
    doc_date: float | None = None

    PAYLOAD_TEXT_KEY: ClassVar[str] = "text"
    PAYLOAD_ORDINAL_KEY: ClassVar[str] = "chunk_ordinal"
    PAYLOAD_PAGE_END_KEY: ClassVar[str] = "page_end"
    PAYLOAD_BYTE_SIZE_KEY: ClassVar[str] = "byte_size"
    PAYLOAD_UPLOADED_AT_KEY: ClassVar[str] = "uploaded_at"
    PAYLOAD_CHUNKER_VERSION_KEY: ClassVar[str] = "chunker_version"
    PAYLOAD_TAGS_KEY: ClassVar[str] = "tags"
    PAYLOAD_FINGERPRINT_KEY: ClassVar[str] = "chunking_fingerprint"
    PAYLOAD_TOKEN_COUNTER_KEY: ClassVar[str] = "token_counter"  # noqa: S105 - a payload key's name, not a password
    PAYLOAD_SHA256_KEY: ClassVar[str] = "content_sha256"
    PAYLOAD_DOCUMENT_CHUNKS_KEY: ClassVar[str] = "document_chunks"
    PAYLOAD_SOURCE_URL_KEY: ClassVar[str] = "source_url"
    PAYLOAD_SOURCE_ETAG_KEY: ClassVar[str] = "source_etag"
    PAYLOAD_SOURCE_LAST_MODIFIED_KEY: ClassVar[str] = "source_last_modified"
    PAYLOAD_SOURCE_REFRESH_MINUTES_KEY: ClassVar[str] = "source_refresh_minutes"
    PAYLOAD_SOURCE_FINAL_URL_KEY: ClassVar[str] = "source_final_url"
    PAYLOAD_WATCHED_FROM_KEY: ClassVar[str] = "watched_from"

    def to_payload(self) -> dict[str, str | int | float | list[str]]:
        """Return the Qdrant payload shape needed for grounded citations."""

        payload: dict[str, str | int | float | list[str]] = {
            "filename": self.filename,
            "page": self.page,
            "section": self.section,
            "chunk_id": self.chunk_id,
            self.PAYLOAD_TEXT_KEY: self.text,
            self.PAYLOAD_ORDINAL_KEY: self.ordinal,
        }
        if self.page_end is not None:
            payload[self.PAYLOAD_PAGE_END_KEY] = self.page_end
        if self.byte_size is not None:
            payload[self.PAYLOAD_BYTE_SIZE_KEY] = self.byte_size
        if self.uploaded_at is not None:
            payload[self.PAYLOAD_UPLOADED_AT_KEY] = self.uploaded_at
        if self.chunker_version is not None:
            payload[self.PAYLOAD_CHUNKER_VERSION_KEY] = self.chunker_version
        if self.tags:
            payload[self.PAYLOAD_TAGS_KEY] = list(self.tags)
        if self.chunking_fingerprint is not None:
            payload[self.PAYLOAD_FINGERPRINT_KEY] = self.chunking_fingerprint
        if self.token_counter is not None:
            payload[self.PAYLOAD_TOKEN_COUNTER_KEY] = self.token_counter
        if self.document_chunks is not None:
            payload[self.PAYLOAD_DOCUMENT_CHUNKS_KEY] = self.document_chunks
        for key, value in (
            (self.PAYLOAD_SHA256_KEY, self.content_sha256),
            (self.PAYLOAD_SOURCE_URL_KEY, self.source_url),
            (self.PAYLOAD_SOURCE_ETAG_KEY, self.source_etag),
            (self.PAYLOAD_SOURCE_LAST_MODIFIED_KEY, self.source_last_modified),
            (self.PAYLOAD_SOURCE_REFRESH_MINUTES_KEY, self.source_refresh_minutes),
            (self.PAYLOAD_SOURCE_FINAL_URL_KEY, self.source_final_url),
            (self.PAYLOAD_WATCHED_FROM_KEY, self.watched_from),
            ("doc_date", self.doc_date),
        ):
            if value is not None:
                payload[key] = value
        return payload


def _attachments(settings: AppSettings | None) -> contextlib.AbstractContextManager[None]:
    """How the parse under way reads an email's attachments (INDEX_EMAIL_ATTACHMENTS)."""

    if settings is None or not settings.index_email_attachments:
        return reading_attachments(None, 0, 0)

    def parser_of(suffix: str) -> Callable[[str, bytes], list[DocumentSection]] | None:
        parse = PARSERS.get(suffix)
        return None if parse is None else lambda name, content: parse(name, content, settings)

    return reading_attachments(
        parser_of, int(settings.max_upload_bytes), float(settings.parse_timeout_seconds)
    )


def damaged_file_message(filename: str) -> str:
    """What is said of a file whose content a parser broke on."""

    return (
        f"Could not read '{filename}': its content isn't something the parser can "
        "handle (it may be damaged)."
    )


def parse_document_bytes(
    filename: str, content: bytes, settings: AppSettings | None = None
) -> list[DocumentSection]:
    """Parse uploaded document bytes into text sections with source metadata.

    ``settings`` is only consulted for CSV row grouping and the PDF page limits; None
    uses the defaults, keeping the two-argument call working.
    """

    try:
        safe_filename = validate_document_name(filename)
    except UnsupportedDocumentError:
        # A client's path ("../notes.txt") is named by its base name, as it always was.
        safe_filename = validate_upload_filename(filename)
    suffix = PurePosixPath(safe_filename).suffix.lower()
    try:
        with keeping_struck_out(_hidden(settings)), _attachments(settings):
            parsed = PARSERS[suffix](safe_filename, content, settings)
    except DocumentError:
        raise
    except (
        ValueError,
        OverflowError,
        AssertionError,
        RecursionError,
        NotImplementedError,
        MemoryError,
    ) as exc:
        # A malformed file tripping a library (a bad number in an attribute, nesting
        # past the recursion limit, a declared size too large to allocate) is this
        # document's fault: a "document" error, which the folder watcher gives up on,
        # rather than an "unexpected" one it retries forever.
        logger.warning("Could not parse %s: %r", safe_filename, exc)
        raise DocumentParseError(f"Could not parse '{safe_filename}'.") from exc
    except (OSError, ImportError, RuntimeError):
        raise  # the server's trouble (a full disk, an OCR engine that broke), not the file's
    except Exception as exc:
        # The same, from a library that met something it didn't expect (a Word file whose
        # body is another element). The parser process said so already; without one
        # (PARSE_TIMEOUT_SECONDS=0) it was an "unexpected" error.
        logger.warning("Could not parse %s: %r", safe_filename, exc)
        raise DocumentParseError(damaged_file_message(safe_filename)) from exc
    sections = [
        replace(section, text=clean_text(section.text), section=clean_text(section.section))
        for section in parsed
    ]
    kept = [section for section in sections if section.text.strip()]
    if not kept:
        raise EmptyDocumentError(f"'{safe_filename}' has no extractable text.")
    # Read here, where parsing runs (in its own process): the properties are as
    # untrusted as the rest of the file.
    dated = document_date(safe_filename, content)
    return kept if dated is None else [replace(s, doc_date=dated) for s in kept]


_OFFICE_SUFFIXES = frozenset({".docx", ".pptx", ".xlsx", ".docm", ".pptm", ".xlsm", ".ppsx"})
_CORE_DATE_RE = {
    tag: re.compile(rf"<dcterms:{tag}\b[^>]*>\s*([0-9T:.+Z-]{{10,35}})\s*</dcterms:{tag}>")
    for tag in ("modified", "created")
}
# docProps/core.xml is a few hundred bytes; a bigger one isn't read.
_MAX_CORE_XML_BYTES = 64 * 1024
# Files claim all sorts of dates: outside these they are left out as unset or wrong.
_EARLIEST_DOC_DATE = datetime(1980, 1, 2, tzinfo=UTC)


def document_date(filename: str, content: bytes) -> float | None:
    """The file's last-modified (else creation) date from its properties, as Unix
    seconds: PDF and Office files. None when it has none or they can't be read."""

    suffix = PurePosixPath(filename).suffix.lower()
    try:
        if suffix == ".pdf":
            info = PdfReader(BytesIO(content)).metadata
            found = (info.modification_date or info.creation_date) if info else None
        elif suffix in _OFFICE_SUFFIXES:
            with ZipFile(BytesIO(content)) as archive:
                entry = archive.getinfo("docProps/core.xml")
                if entry.file_size > _MAX_CORE_XML_BYTES:
                    return None
                core = archive.read(entry).decode("utf-8", "replace")
            match = _CORE_DATE_RE["modified"].search(core) or _CORE_DATE_RE["created"].search(core)
            found = datetime.fromisoformat(match[1].replace("Z", "+00:00")) if match else None
        else:
            return None
    except Exception:  # noqa: BLE001 - a date is extra: a file without a readable one parses
        return None
    if found is None:
        return None
    if found.tzinfo is None:
        found = found.replace(tzinfo=UTC)
    if not _EARLIEST_DOC_DATE <= found <= datetime.now(UTC) + timedelta(days=366):
        return None
    return found.timestamp()


def chunk_sections(
    sections: list[DocumentSection],
    settings: AppSettings,
    token_counter: TokenCounter,
) -> list[DocumentChunk]:
    """Split extracted sections into overlapping, token-bounded chunks.

    ``chunk_size_tokens``/``chunk_overlap_tokens`` count the dense embedding model's
    real subword tokens (via ``token_counter``). Windows are built from whole
    sentences and never exceed ``chunk_size_tokens`` minus the contextual-embedding
    prefix's token cost, so the string actually embedded
    (``filename › section\\n{chunk}``) stays within the model's limit instead of
    silently dropping its tail. An oversized single sentence is split into
    token-bounded pieces rather than emitted overweight.

    Consecutive ``boundary="physical"`` sections (PDF pages, plain-text paragraphs)
    are windowed as one continuous stream, so overlap carries across page/paragraph
    breaks. ``boundary="semantic"`` sections (Markdown headings) and ``"isolated"`` ones
    (slides, spreadsheet row ranges) are always windowed
    independently — crossing a heading would mix two topics into one chunk and make
    its section citation label lie about which topic it covers.
    """

    if settings.chunk_overlap_tokens >= settings.chunk_size_tokens:
        raise ChunkConfigError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_SIZE_TOKENS.")

    chunk_size = int(settings.chunk_size_tokens)
    overlap = int(settings.chunk_overlap_tokens)
    merged_sections = merge_tiny_semantic_sections(sections, int(settings.min_section_words))

    chunks: list[DocumentChunk] = []
    # How many earlier chunks had the same page, label and text (a repeated boilerplate
    # paragraph): part of the id, so identical chunks still get distinct ones.
    seen: dict[tuple[int, str, str], int] = {}
    for group in _group_sections_for_windowing(merged_sections):
        filename = group[0].filename
        # Reserve headroom for the contextual-embedding prefix (ingestion prepends
        # "filename › section\n" before embedding), so prefix + chunk fits the model.
        # Budget against the group's LONGEST section label, not the first one: a
        # physical group spans many sections and each chunk is prefixed with its own,
        # so sizing on group[0] under-reserves for every later, longer heading. Today's
        # 448/512 slack absorbs the difference, but it would become live truncation the
        # moment chunk_size_tokens is raised toward the model's limit.
        prefix_tokens = max(
            token_counter.count(f"{filename} › {section.section}\n") for section in group
        )
        # Counts exclude special tokens; the ones the model wraps around each embedded
        # string ([CLS]/[SEP]) are reserved once per chunk here.
        special = int(getattr(token_counter, "special_tokens_per_sequence", 0))
        budget = chunk_size - prefix_tokens - special
        floor = max(1, chunk_size // _MIN_BUDGET_SHARE)
        if budget < floor:
            # prefix + chunk now exceeds CHUNK_SIZE_TOKENS. At the default 448 it still
            # fits the model's 512: filenames are capped at 255 bytes and section
            # labels at 120 characters, so the prefix can't grow without bound.
            logger.warning(
                "The filename/section prefix of '%s' costs %d of CHUNK_SIZE_TOKENS=%d; "
                "keeping %d tokens per chunk for text.",
                filename,
                prefix_tokens,
                chunk_size,
                floor,
            )
            budget = floor
        # Overlap counts against the window: at or above the budget each window would
        # advance by a single sentence and repeat the rest of the previous one.
        window_overlap = min(overlap, budget // 2)

        units = _sentence_units(group, budget, token_counter)
        for window in _window_units(units, budget, window_overlap):
            # Not the first line's indentation, which only source code has.
            chunk_text = join_units(window).strip("\n")
            if not chunk_text.strip():
                continue
            page, page_end = window_pages(window)
            section = cap_section(window_label(window))
            ordinal = len(chunks) + 1
            identity = (page, section, chunk_text)
            occurrence = seen.get(identity, 0)
            seen[identity] = occurrence + 1
            chunks.append(
                DocumentChunk(
                    filename=filename,
                    page=page,
                    page_end=page_end,
                    section=section,
                    chunk_id=build_chunk_id(filename, page, section, chunk_text, occurrence),
                    text=chunk_text,
                    ordinal=ordinal,
                    doc_date=group[0].doc_date,
                )
            )

    if not chunks:
        raise EmptyDocumentError("Document has no extractable text to chunk.")
    return chunks


MAX_TAGS_PER_DOCUMENT = 20


MAX_TAG_LENGTH = 40


def normalize_tags(tags: Sequence[str]) -> tuple[str, ...]:
    """Trimmed, whitespace-collapsed, de-duplicated (case-insensitively), in given order.

    Raises ``UnsupportedDocumentError`` (a 400) for an empty or over-long tag, or too
    many of them.
    """

    seen: set[str] = set()
    result: list[str] = []
    for raw in tags:
        tag = " ".join(raw.split())
        if not tag or len(tag) > MAX_TAG_LENGTH or any(ord(char) < 32 for char in tag):
            raise UnsupportedDocumentError(f"Tags must be 1-{MAX_TAG_LENGTH} printable characters.")
        if tag.casefold() in seen:
            continue
        seen.add(tag.casefold())
        result.append(tag)
    if len(result) > MAX_TAGS_PER_DOCUMENT:
        raise UnsupportedDocumentError(f"A document can have at most {MAX_TAGS_PER_DOCUMENT} tags.")
    return tuple(result)


def contextual_text(filename: str, section: str, text: str) -> str:
    """``text`` prefixed with where it came from, as the embedders and reranker see it.

    One definition for both stages: the dense and sparse models embed chunks with this
    prefix, and the cross-encoder scores the same string, so a question naming a
    document or heading keeps that signal at the stage that applies rerank_min_score.
    """

    return f"{filename} › {section}\n{text}"


MAX_FILENAME_BYTES = 255


def normalize_filename(filename: str) -> str:
    """Return a basename-only upload filename.

    "." and ".." survive basename extraction (``PurePosixPath("..").name == ".."``) and
    name a directory, and control characters (NUL above all) make the OS call itself
    fail — both used to surface as a 500 from the raw-document store.
    """

    normalized = filename.replace("\\", "/")
    safe_filename = PurePosixPath(normalized).name.strip()
    if not safe_filename:
        raise UnsupportedDocumentError("Document filename is required.")
    if safe_filename in {".", ".."} or any(ord(char) < 32 for char in safe_filename):
        raise UnsupportedDocumentError("Document filename is not valid.")
    try:
        safe_filename.encode("utf-8")
    except UnicodeEncodeError:  # a name on disk in another encoding (surrogate escapes)
        raise UnsupportedDocumentError("Document filename is not valid UTF-8.") from None
    return safe_filename


# A stored name may carry folders ("reports/2024/q1.pdf") when its source asked for
# them (WATCH_KEEP_PATHS, `docrag sync --keep-paths`, a zip imported with keep_paths).
# First folders that would read as one of the API's own routes under /documents, or as
# the originals store's own directories.
RESERVED_FIRST_FOLDERS = frozenset(
    {
        "jobs",
        "imports",
        "sitemap-imports",
        "reindex",
        "from-url",
        "from-sitemap",
        "archive",
        "preview",
        "missing",
        "workspaces",
    }
)
MAX_NAME_FOLDERS = 16
MAX_NAME_BYTES = 1024


def normalize_document_name(name: str) -> str:
    """A stored document name: a filename (``normalize_filename``), or folders and a
    filename joined by ``/`` — each part a valid filename on its own, no part empty,
    ``.`` or ``..``, and no hidden folder. Never changes a valid name: one it would
    have to change is refused, so a path can't be made to mean another."""

    if "/" not in name:
        return normalize_filename(name)
    parts = name.split("/")
    if len(parts) - 1 > MAX_NAME_FOLDERS:
        raise UnsupportedDocumentError(f"Document name has more than {MAX_NAME_FOLDERS} folders.")
    for index, part in enumerate(parts):
        try:
            valid = bool(part) and normalize_filename(part) == part
        except UnsupportedDocumentError:
            valid = False
        if not valid or (index < len(parts) - 1 and part.startswith(".")):
            raise UnsupportedDocumentError("Document name is not valid.")
    if parts[0].casefold() in RESERVED_FIRST_FOLDERS:
        raise UnsupportedDocumentError(
            f"A document can't be in a top folder named '{parts[0]}' (reserved)."
        )
    return name


def validate_document_name(name: str) -> str:
    """``normalize_document_name`` plus what an upload checks: each part's length and
    the type. A plain filename is checked exactly as ``validate_upload_filename`` does
    (which also takes the basename of a client's path)."""

    if "/" not in name:
        return validate_upload_filename(name)
    safe = normalize_document_name(name)
    if any(len(part.encode("utf-8")) > MAX_FILENAME_BYTES for part in safe.split("/")):
        raise UnsupportedDocumentError(
            f"A part of the document name is longer than {MAX_FILENAME_BYTES} bytes."
        )
    if len(safe.encode("utf-8")) > MAX_NAME_BYTES:
        raise UnsupportedDocumentError(f"Document name is longer than {MAX_NAME_BYTES} bytes.")
    suffix = PurePosixPath(safe).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentError(
            f"Unsupported document type '{suffix or '<none>'}'. "
            f"Supported types: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )
    return safe


def validate_upload_filename(filename: str) -> str:
    """Normalize ``filename`` and check its type is ingestible, before any work starts.

    Same checks ``parse_document_bytes`` applies, run at upload time so an unusable
    file is rejected with a 4xx instead of being accepted (202) and failing later in
    the background job.
    """

    safe_filename = normalize_filename(filename)
    # Most filesystems cap a name at 255 bytes. Past that, storing the original fails
    # with ENAMETOOLONG, and on Python 3.12 so does every later existence check on it,
    # which turned one long name into a 500 for the whole document list. Checked here,
    # at upload, not in normalize_filename, so a document already indexed under a
    # longer name can still be found and deleted.
    if len(safe_filename.encode("utf-8")) > MAX_FILENAME_BYTES:
        raise UnsupportedDocumentError(
            f"Document filename is longer than {MAX_FILENAME_BYTES} bytes; rename it."
        )
    suffix = PurePosixPath(safe_filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentError(
            f"Unsupported document type '{suffix or '<none>'}'. "
            f"Supported types: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )
    return safe_filename


def build_chunk_id(filename: str, page: int, section: str, text: str, occurrence: int = 0) -> str:
    """Build a stable chunk id from source metadata and chunk text.

    Not from the chunk's position (CHUNKER_VERSION 5): with the ordinal in it, one
    paragraph inserted near the top of a document gave every later chunk a new id, so
    citations saved in a conversation no longer found their passage after a re-index.
    ``occurrence`` tells apart identical chunks on the same page and section.
    """

    raw = "\n".join([filename, str(page), section, text, str(occurrence)])
    return sha256(raw.encode("utf-8")).hexdigest()[:20]

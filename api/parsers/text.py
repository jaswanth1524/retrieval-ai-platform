"""Plain text and Markdown: encoding detection, heading sections, paragraph sections."""

from __future__ import annotations

import codecs
import re

from charset_normalizer import from_bytes

from api.parsers.common import (
    DEFAULT_SECTION,
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    FenceTracker,
    cap_section,
    infer_section,
    normalize_text,
    render_row,
)

# Setext H1 only ("Title\n==="). A "---" underline is intentionally not treated as a
# setext H2 heading — it's ambiguous with a CommonMark thematic break (<hr>).
_SETEXT_H1_UNDERLINE_RE = re.compile(r"^\s{0,3}=+\s*$")


_MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")


# .txt content sniffing: >=2 heading lines is treated as evidence the file is
# Markdown saved with a .txt extension. One stray "# TODO"-style line in plain prose
# is too common to trust alone.
_MIN_MARKDOWN_HEADINGS_FOR_TXT_SNIFF = 2


_TEXT_DECODE_FALLBACKS: tuple[str, ...] = ("utf-8-sig", "cp1252")


_TEXT_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


# <meta charset="shift_jis"> / <meta http-equiv="Content-Type" content="...; charset=...">
# in the first bytes of an HTML file (where the HTML spec has a browser look for it).
_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.IGNORECASE
)
_META_SNIFF_BYTES = 1024


def declared_html_charset(content: bytes) -> str | None:
    """The encoding an HTML file declares in a <meta> tag, if it is one Python knows.

    A byte-order mark outranks it (as in browsers), so a file starting with one is
    decoded by that; and UTF-16/32 can't be declared this way."""

    if content.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return None
    match = _META_CHARSET_RE.search(content[:_META_SNIFF_BYTES])
    if match is None:
        return None
    try:
        name = codecs.lookup(match.group(1).decode("ascii")).name
    except (LookupError, UnicodeDecodeError):
        return None
    return None if name.startswith(("utf-16", "utf-32")) else name


# encoding="..." in the <?xml ...?> declaration a file starts with.
_XML_ENCODING_RE = re.compile(
    rb"""\A\s*<\?xml[^>]*?\bencoding\s*=\s*["']([A-Za-z0-9_.:-]+)""", re.IGNORECASE
)


def declared_xml_encoding(content: bytes) -> str | None:
    """The encoding an XML file declares, when its bytes aren't valid UTF-8 — a file
    converted to UTF-8 often keeps its old declaration."""

    match = _XML_ENCODING_RE.search(content[:_META_SNIFF_BYTES])
    if match is None:
        return None
    try:
        content.decode("utf-8")
        return None
    except UnicodeDecodeError:
        label = match.group(1).decode("ascii")
    # The declaration was read as single bytes, so it can't be one of these.
    return None if label.lower().startswith(("utf-16", "utf-32", "ucs-")) else label


# What browsers read a label as when a page uses characters its own codec lacks: one
# "①" in a "shift_jis" page garbled all of it.
_WEB_SUPERSETS = {"gb2312": "gb18030", "gbk": "gb18030", "shift_jis": "cp932", "euc_kr": "cp949"}


def decode_declared(content: bytes, label: str) -> str | None:
    """``content`` under the charset it declares, read as browsers read that label;
    None when Python doesn't know it or the bytes don't decode under it."""

    try:
        declared = codecs.lookup(label).name
    except LookupError:
        return None
    # "iso-8859-1" means windows-1252 on the web: its curly quotes, dashes and euro sign
    # are control characters in the real thing.
    order = ("cp1252", declared) if declared == "iso8859-1" else (declared,)
    for codec in (*order, _WEB_SUPERSETS.get(declared)):
        try:
            if codec is not None:
                return content.decode(codec)
        except (LookupError, UnicodeError):  # "undefined" raises plain UnicodeError
            continue
    return None


def read_text(content: bytes, declared: str | None = None) -> str:
    """``content`` decoded, falling back across common encodings; UnicodeDecodeError
    only when it doesn't decode as its own byte-order mark says.

    ``utf-8-sig`` only tolerates a BOM, not a different encoding — a `.txt`/`.md`
    file saved as cp1252 or latin-1 (common from Windows tools) would otherwise be
    rejected outright even though it decodes cleanly under one of these fallbacks.
    latin-1 never raises (every byte maps to a codepoint), so it's the final,
    always-succeeding fallback rather than a real "unsupported encoding" signal.
    Before those two, a file whose letters are mostly outside ASCII is read as the
    Cyrillic, Greek, Japanese, ... encoding it is in (``_other_alphabet``).
    """

    # A byte-order mark names the encoding outright. UTF-16 ("Unicode" in Notepad's
    # save dialog) otherwise fell through to cp1252/latin-1 and indexed as mojibake
    # interleaved with NULs. UTF-32 first: its little-endian BOM starts with UTF-16's.
    for bom, encoding in _TEXT_BOMS:
        if content.startswith(bom):
            return content.decode(encoding)
    # What the document says it is (an HTML <meta charset>): Shift_JIS, GBK or
    # windows-1251 pages otherwise fell through to cp1252 and indexed as mojibake.
    text = decode_declared(content, declared) if declared else None
    if text is not None:
        return text
    for encoding in _TEXT_DECODE_FALLBACKS:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        return text if encoding == "utf-8-sig" else _other_alphabet(content) or text
    return _other_alphabet(content) or content.decode("latin-1")


# The encodings text in another alphabet was saved in before UTF-8.
_OTHER_ALPHABETS = (
    *("cp1251", "koi8_r", "cp1253", "cp1255", "cp1256", "cp874"),
    *("cp932", "euc_jp", "gb18030", "big5", "cp949"),
)
_ALPHABET_SAMPLE_BYTES = 65_536
_ALPHABET_MIN_LETTERS = 10  # Different ones.
_ALPHABET_MIN_SHARE = 0.4
_ALPHABET_MIN_SIDE_BY_SIDE = 0.7
_HIGH_BYTE_RE = re.compile(rb"[\x80-\xff]")
_SIDE_BY_SIDE_RE = re.compile(rb"[\x80-\xff]{2,}")


def _other_alphabet(content: bytes) -> str | None:
    """``content``, not UTF-8, in the alphabet it was written in; None for Western text.

    Read as windows-1252, a Russian file was indexed as "Ïðèâåò" and never found. Western
    text has at most a third of its letters outside ASCII, so what is over that is another
    alphabet, unless it is a list of measures and signs ("1,5 µm", "Ø 12"). Those stand
    alone; in another alphabet they make words: several different ones, side by side.
    Tried on eleven languages: right from some 60 characters on."""

    sample = content[:_ALPHABET_SAMPLE_BYTES]
    if len(sample) < len(content):
        # Not through the middle of a character.
        sample = sample[: sample.rfind(b"\n") + 1] or sample
    letters = [each for each in sample.decode("cp1252", errors="ignore") if each.isalpha()]
    foreign = [each for each in letters if not each.isascii()]
    side_by_side = sum(map(len, _SIDE_BY_SIDE_RE.findall(sample)))
    if (
        len(set(foreign)) < _ALPHABET_MIN_LETTERS
        or len(foreign) <= _ALPHABET_MIN_SHARE * len(letters)
        or side_by_side < _ALPHABET_MIN_SIDE_BY_SIDE * len(_HIGH_BYTE_RE.findall(sample))
    ):
        return None
    found = from_bytes(sample, cp_isolation=list(_OTHER_ALPHABETS)).best()
    if found is None:
        return None
    try:
        return content.decode(found.encoding)
    except UnicodeDecodeError:
        return None


def decode_text_document(
    filename: str, content: bytes, declared: str | None = None, *, strip: bool = True
) -> str:
    """Decode a text-like document (``read_text``), normalized; an empty or binary one
    is refused. ``strip=False`` keeps the first line's leading whitespace: in a
    tab-separated file it is an empty first column."""

    try:
        text = read_text(content, declared)
    except UnicodeDecodeError as exc:
        raise DocumentParseError(
            f"Could not decode text document '{filename}' as {exc.encoding}."
        ) from exc
    indent = _LEADING_BLANK_LINES_RE.sub("", text) if not strip else ""
    text = normalize_text(text)
    if not text:
        raise EmptyDocumentError(f"Document '{filename}' has no extractable text.")
    text = indent[: len(indent) - len(indent.lstrip())] + text
    if _looks_binary(text):
        # latin-1 decodes any bytes, so an image or archive renamed to .txt was indexed
        # as pages of control characters.
        raise DocumentParseError(
            f"'{filename}' looks like a binary file, not text; upload it in its own format."
        )
    return text


_LEADING_BLANK_LINES_RE = re.compile(r"\A(?:[^\S\r\n]*[\r\n]+)+")

# Control characters other than tab, line and page breaks: text has next to none.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_BINARY_SAMPLE_CHARS = 4096
_BINARY_MAX_SHARE = 0.1


def _looks_binary(text: str) -> bool:
    sample = text[:_BINARY_SAMPLE_CHARS]
    return len(_CONTROL_CHARS_RE.findall(sample)) > _BINARY_MAX_SHARE * len(sample)


# A picture written into the text (Google Docs' Markdown export): hundreds of passages of
# base64. Its definition line goes whole ("[image1]: <data:image/png;base64,...>").
_DATA_URI = r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=]{64,}"
_DATA_URI_LINE_RE = re.compile(rf"^[ \t]*\[[^\]\n]+\]:[ \t]*<?{_DATA_URI}>?[ \t]*$", re.MULTILINE)
_DATA_URI_RE = re.compile(_DATA_URI)


# The line under a table's header: "| --- | :---: |".
_TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
_BREAK_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _table_cells(line: str) -> list[str]:
    line = line.strip()
    line = line.removeprefix("|")
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells = (cell.replace("\\|", "|").strip() for cell in _CELL_SPLIT_RE.split(line))
    return [_BREAK_TAG_RE.sub(" ", cell) for cell in cells]


def _with_named_rows(lines: list[str]) -> tuple[list[str], bool]:
    """``lines`` with every table row naming its columns, as the other formats write
    them: "| Name: Item 22; City: Oslo". Only a table's first passage held its header, so
    "| Item 22 | Oslo | 5 |" in the fourth said of what. Also whether there is a table
    or fenced code at all."""

    written: list[str] = []
    fences = FenceTracker()
    found = False
    index = 0
    while index < len(lines):
        line = lines[index]
        rule = lines[index + 1] if index + 1 < len(lines) else ""
        index += 1
        if fences.is_code(line):
            written.append(line)
            found = True
            continue
        written.append(line)
        if "|" not in line or "|" not in rule or not _TABLE_RULE_RE.match(rule):
            continue
        header = _table_cells(line)
        rows: list[list[str]] = []
        end = index + 1
        while end < len(lines) and "|" in lines[end] and not _MARKDOWN_HEADING_RE.match(lines[end]):
            rows.append(_table_cells(lines[end]))
            end += 1
        if len(header) != len(_table_cells(rule)) or not any(map(any, rows)):
            continue
        # Without a single name, "col1: ..." would say less than the row itself.
        named = any(header)
        shown = [render_row(header, row) if named else " | ".join(row) for row in rows]
        filled = {at for row in rows for at, cell in enumerate(row) if cell}
        if any(name and at not in filled for at, name in enumerate(header)):
            # A column nobody filled in ("Done") is named by no row.
            shown.insert(0, " | ".join(header))
        # Apart from the text on either side, which is no part of a row.
        written[-1:] = ["", *(f"| {row}" for row in shown if row), ""]
        found = True
        index = end
    return written, found


def parse_markdown_document(filename: str, text: str) -> list[DocumentSection]:
    """Split Markdown into sections using heading text as citation metadata.

    Recognizes ATX headings (``# Heading``) and setext H1 headings (``Title`` on its
    own line followed by a line of ``=``). Setext H2 (``---`` underline) is not
    treated as a heading — it's ambiguous with a CommonMark thematic break (``<hr>``).
    """

    sections: list[DocumentSection] = []
    current_section = DEFAULT_SECTION
    buffer: list[str] = []

    def flush() -> None:
        section_text = normalize_text("\n".join(buffer))
        if section_text:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=current_section,
                    text=section_text,
                    boundary="semantic",
                    fenced=fenced,
                )
            )

    lines = _DATA_URI_RE.sub("", _DATA_URI_LINE_RE.sub("", text)).splitlines()
    lines, fenced = _with_named_rows(lines)
    fences = FenceTracker()
    index = 0
    while index < len(lines):
        line = lines[index]
        if fences.is_code(line):
            buffer.append(line)
            index += 1
            continue
        atx_match = _MARKDOWN_HEADING_RE.match(line)
        if atx_match:
            flush()
            current_section = cap_section(atx_match.group(1).strip())
            buffer = [line]
            index += 1
            continue

        next_line = lines[index + 1] if index + 1 < len(lines) else ""
        if line.strip() and _SETEXT_H1_UNDERLINE_RE.match(next_line):
            flush()
            current_section = cap_section(line.strip())
            buffer = [line, next_line]
            index += 2
            continue

        buffer.append(line)
        index += 1

    flush()
    if not sections:
        raise EmptyDocumentError(f"Markdown document '{filename}' has no extractable text.")
    return sections


def looks_like_markdown(text: str) -> bool:
    """Heuristic used only for ``.txt`` uploads: content with two or more heading
    lines (ATX ``#`` or setext ``===``) is treated as Markdown saved with the wrong
    extension, so it gets heading-based section splitting instead of one giant chunk.
    """

    lines = text.splitlines()
    fences = FenceTracker()
    heading_count = 0
    for index, line in enumerate(lines):
        if fences.is_code(line):
            continue
        next_line = lines[index + 1] if index + 1 < len(lines) else ""
        is_heading = bool(_MARKDOWN_HEADING_RE.match(line)) or (
            bool(line.strip()) and bool(_SETEXT_H1_UNDERLINE_RE.match(next_line))
        )
        if is_heading:
            heading_count += 1
        if heading_count >= _MIN_MARKDOWN_HEADINGS_FOR_TXT_SNIFF:
            return True
    return False


def parse_plain_text_document(filename: str, text: str) -> list[DocumentSection]:
    """Split plain text into blank-line-delimited paragraph sections.

    Each paragraph becomes its own ``DocumentSection`` labeled via ``infer_section``,
    so a multi-paragraph .txt upload no longer collapses into a single section (and
    therefore, for short files, a single chunk) covering the whole document.
    """

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        paragraphs = [text]
    return [
        DocumentSection(filename=filename, page=1, section=infer_section(paragraph), text=paragraph)
        for paragraph in paragraphs
    ]

"""RTF: the text of a Rich Text Format document, paragraph by paragraph.

A small reader, no dependency: control words are dropped except the ones that are text
(``\\par``, ``\\line``, ``\\tab``, ``\\'hh`` bytes, ``\\uN`` characters, the escaped
braces and backslash), and the groups that hold no body text (font and colour tables,
the style sheet, document info, pictures, ``{\\*...}`` destinations) are skipped whole.
Paragraphs then go through the plain-text parser, which splits and labels them.
"""

from __future__ import annotations

import re
import sys

from api.parsers.common import (
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    leaves_out_struck,
)
from api.parsers.text import parse_plain_text_document

# Groups whose content is never body text.
_SKIPPED_DESTINATIONS = frozenset(
    {
        "fonttbl",
        "colortbl",
        "stylesheet",
        "info",
        "pict",
        "object",
        "header",
        "footer",
        "headerl",
        "headerr",
        "headerf",
        "footerl",
        "footerr",
        "footerf",
        "listtable",
        "listoverridetable",
        "rsidtbl",
        "generator",
        "xmlnstbl",
        "themedata",
        "datastore",
        "latentstyles",
        "colorschememapping",
    }
)
# Punctuation RTF writes as a control word ("2019\endash 2024", "isn\rquote t").
_CHARACTER_WORDS = {
    "endash": "\u2013",
    "emdash": "\u2014",
    "lquote": "\u2018",
    "rquote": "\u2019",
    "ldblquote": "\u201c",
    "rdblquote": "\u201d",
    "bullet": "\u2022",
    "enspace": " ",
    "emspace": " ",
    "qmspace": " ",
}
_TOKEN_RE = re.compile(
    r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]+"
)
# Nesting deeper than this is no real document (a crafted file blowing the stack).
_MAX_DEPTH = 256


def rtf_to_text(source: str, hidden: bool = False) -> str:
    """The body text of the RTF document ``source``, as it reads: without what Track
    Changes has as deleted, nor text formatted hidden unless ``hidden``."""

    if not source.lstrip().startswith("{\\rtf"):
        raise DocumentParseError("It isn't an RTF document (no {\\rtf header).")
    out: list[str] = []
    # Per open group: whether its content is skipped, and how many characters follow a
    # \uN (\ucN, 1 by default) as its fallback, to be dropped, and whether its text is
    # struck out, deleted (Track Changes) or hidden.
    stack: list[tuple[bool, int, bool, bool, bool]] = []
    skipping = struck = deleted = unseen = False
    uc = 1
    pending_skip = 0
    encoding = "cp1252"
    hex_bytes = bytearray()

    def say(text: str) -> None:
        if not (deleted or unseen or (struck and leaves_out_struck(text))):
            out.append(text)

    def flush_hex() -> None:
        if hex_bytes:
            say(hex_bytes.decode(encoding, errors="replace"))
            hex_bytes.clear()

    binary_until = 0
    for match in _TOKEN_RE.finditer(source):
        if match.start() < binary_until:
            continue  # raw bytes of a \\binN (a picture): braces in them mean nothing
        word, number, hex_pair, symbol, brace, text = match.groups()
        if hex_pair is None:
            flush_hex()
        if brace is not None:
            pending_skip = 0  # a \uN's fallback ends with its group
        if brace == "{":
            if len(stack) >= _MAX_DEPTH:
                raise DocumentParseError("The RTF document nests too deeply.")
            stack.append((skipping, uc, struck, deleted, unseen))
            continue
        if brace == "}":
            if stack:
                skipping, uc, struck, deleted, unseen = stack.pop()
            continue
        if pending_skip and (text or hex_pair or symbol):
            # The fallback characters of a \uN, already given as the character itself.
            if text:
                dropped = min(pending_skip, len(text))
                text = text[dropped:]
                pending_skip -= dropped
            else:
                pending_skip -= 1
                continue
        if symbol is not None:
            if symbol in "\r\n":
                # A backslash at a line's end is \par (how macOS writes every paragraph).
                if not skipping:
                    out.append("\n\n")
            elif symbol == "*":
                skipping = True  # an ignorable destination: {\*\name ...}
            elif not skipping and symbol in "\\{}":
                say(symbol)
            elif not skipping and symbol == "~":
                say("\u00a0")
            elif not skipping and symbol in "-_":
                say("-" if symbol == "_" else "")
            continue
        if hex_pair is not None:
            if not skipping:
                hex_bytes.append(int(hex_pair, 16))
            continue
        if word is not None:
            if word in _SKIPPED_DESTINATIONS:
                skipping = True
            elif word == "ansicpg" and number:
                encoding = f"cp{number}"
            elif word == "uc" and number:
                uc = max(0, int(number))
            elif word == "bin" and number:
                binary_until = match.end() + max(0, int(number))
            elif skipping:
                pass
            elif word in _CHARACTER_WORDS:
                if pending_skip:
                    pending_skip -= 1
                else:
                    say(_CHARACTER_WORDS[word])
            elif word == "u" and number:
                code = int(number)
                code += 65536 if code < 0 else 0
                say(chr(code) if 0 <= code <= sys.maxunicode else "\ufffd")
                pending_skip = uc
            elif word in ("strike", "striked"):  # single; double is \striked1
                struck = number != "0"
            elif word == "deleted":
                deleted = number != "0"
            elif word == "v":
                unseen = not hidden and number != "0"
            elif word == "plain":
                struck = deleted = unseen = False
            elif word in ("par", "sect", "page"):
                out.append("\n\n")
            elif word in ("line", "row"):
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append("\t")
            continue
        if text and not skipping:
            say(text)
    flush_hex()
    # A character past U+FFFF is written as two \\uN (a surrogate pair): joined into
    # the one character here; half a pair alone becomes the replacement character.
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def parse_rtf_document(
    filename: str, content: bytes, hidden: bool = False
) -> list[DocumentSection]:
    """``filename``'s paragraphs, split and labelled as plain text is. Text formatted
    hidden is left out unless ``hidden`` (INDEX_HIDDEN_CONTENT), as a Word file's is."""

    try:
        # RTF is 7-bit; anything else comes through \'hh or \uN.
        source = content.decode("latin-1")
        text = rtf_to_text(source, hidden)
    except LookupError as exc:  # an \ansicpg Python has no codec for
        raise DocumentParseError(f"'{filename}' names an unknown code page: {exc}") from exc
    text = re.sub(r"[ \t]+\n", "\n", text)
    if not text.strip():
        raise EmptyDocumentError(f"'{filename}' has no text.")
    return parse_plain_text_document(filename, text)

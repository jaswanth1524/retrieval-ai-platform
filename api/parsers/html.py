"""HTML parsing: visible text, split on headings."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, cast

from api.parsers.common import (
    DocumentSection,
    EmptyDocumentError,
    cap_section,
    leaves_out_struck,
    normalize_text,
    render_row,
    split_merged_header,
)

_HTML_STRIP_TAGS = ("script", "style", "noscript", "template")


_HTML_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")


# Page chrome, not content: site navigation, the masthead, the footer, sidebars. Left out
# when outside the page's content elements (an article's own <header> holds its title, a
# section's <header> its heading, an <aside> in the main text a note on it).
_CHROME_TAGS = ("nav", "header", "footer", "aside")
_CONTENT_TAGS = ("main", "article", "section")

# A <main> or lone <article> is taken as the page's content only when it holds at least
# this share of the page's text: a <main> holding a welcome line, or one teaser
# <article>, had the page's real text (in a plain <div>) dropped.
_MAIN_CONTENT_MIN_SHARE = 0.5


# Elements that end a block of text: their text is its own paragraph, not run together
# with the next ("Item one Item two" from a list).
_BLOCK_TAGS = (
    "p", "div", "li", "dd", "dt", "blockquote", "pre", "section", "article", "br", "hr",
    "ul", "ol", "dl", "figure", "figcaption", "table", "main",
)  # fmt: skip

_BLOCK_BREAK = "\n\n"
_BREAK_RUN = re.compile(r"[ \t]*\n\n[\s]*")


def _text_length(element: Any) -> int:
    return len(" ".join(element.get_text(" ").split()))


def _content_root(soup: Any) -> Any:
    """Where the page's own content is: the body without its chrome, narrowed to its
    <main> or only <article> when that holds most of the text."""

    for element in soup.find_all(list(_CHROME_TAGS)):
        if not element.decomposed and element.find_parent(list(_CONTENT_TAGS)) is None:
            element.decompose()
    body = soup.body or soup
    articles = soup.find_all("article")
    candidate = soup.find("main") or (articles[0] if len(articles) == 1 else None)
    if candidate is not None and _text_length(candidate) >= _MAIN_CONTENT_MIN_SHARE * (
        _text_length(body)
    ):
        return candidate
    return body


# Markup within a word or a sentence: text touching it reads on ("W<b>o</b>rd"). Not
# <span> (a badge, an icon's label: spaced by a stylesheet) nor <sup> (a footnote's
# number: "28 days" and "1", not "28 days1").
_INLINE_TAGS = frozenset(
    "a abbr b bdi bdo big cite code data del dfn em font i ins kbd mark q s samp small "
    "strike strong sub time tt u var wbr".split()
)
_OPENING_PUNCTUATION = frozenset("([{“‘")
_CLOSING_PUNCTUATION = frozenset(".,;:!?)]}%’”")


def _reads_on(before: Any, after: Any) -> bool:
    """Whether a browser shows these two texts with nothing between them: one is beside
    the markup the other is in, and that markup is inline (``_INLINE_TAGS``). Two
    neighbouring elements ("</a><a>") don't: a stylesheet usually spaces them."""

    def within(text: Any, element: Any) -> bool:
        for parent in text.parents:
            if parent is element:
                return True
            if parent.name not in _INLINE_TAGS and not (punctuated and parent.name == "span"):
                return False
        return False

    punctuated = str(after)[:1] in _CLOSING_PUNCTUATION or str(before)[-1:] in _OPENING_PUNCTUATION
    if within(after, before.parent) or within(before, after.parent):
        return True
    code = before.find_parent(["code", "pre"])
    return code is not None and code is after.find_parent(["code", "pre"])


def _joined(texts: list[Any]) -> str:
    """The text nodes of one element as it reads, on one line."""

    parts: list[str] = []
    before: Any = None
    for text in texts:
        if before is not None and not _reads_on(before, text):
            parts.append(" ")
        parts.append(str(text))
        before = text
    return " ".join("".join(parts).split())


def _inline_text(element: Any) -> str:
    """A heading's or a cell's text on one line."""

    from bs4.element import NavigableString

    texts: list[Any] = []
    for node in element.descendants:
        if getattr(node, "name", None) is None:
            if _is_shown(node):
                texts.append(node)
        elif node.name not in _INLINE_TAGS and node.name != "span":
            texts.append(NavigableString(" "))  # an image, a line break, a paragraph
    return _joined(texts)


def _is_shown(text: Any) -> bool:
    """Not a comment, a doctype or a processing instruction: those aren't rendered, and
    an invisible <!-- ... --> would otherwise reach the prompt as a source."""

    from bs4.element import CData, PreformattedString

    return not isinstance(text, PreformattedString) or isinstance(text, CData)


def _span(cell: Any, name: str) -> int:
    """How many rows or columns a cell is merged across."""

    try:
        return max(1, min(int(cell.get(name) or 1), _MAX_SPAN))
    except ValueError:
        return 1


_MAX_SPAN = 64
# Past this many columns merges aren't carried on: a page of cells merged both ways grew
# by its own width each row, to 49 million characters from 1.5 MB.
_MAX_COLUMNS = 1000


def _rows_of(table: Any) -> tuple[list[list[str]], list[list[tuple[int, int]]], int]:
    """Each row's cells by column, its cells merged across columns, and how many of the
    first rows are headers (``<th>`` alone). A cell merged down is given to every row it
    covers, and one merged across keeps its columns, so the values after it stay under
    their own headers."""

    rows: list[list[str]] = []
    spans: list[list[tuple[int, int]]] = []
    headers = 0
    down: dict[int, tuple[int, str]] = {}  # column -> rows still covered, text
    for row in table.find_all("tr"):
        if row.find_parent("table") is not table:
            continue  # a nested table's rows belong to it
        cells: list[str] = []
        across: list[tuple[int, int]] = []
        below: dict[int, tuple[int, str]] = {}
        for cell in [*row.find_all(["th", "td"], recursive=False), None]:
            while len(cells) in down:
                left, merged = down[len(cells)]
                if left > 1:
                    below[len(cells)] = (left - 1, merged)
                cells.append(merged)
            if cell is None:
                break
            text, rowspan = _inline_text(cell), _span(cell, "rowspan")
            colspan = _span(cell, "colspan")
            if colspan > 1:
                across.append((len(cells), len(cells) + colspan))
            for offset in range(colspan):
                shown = text if offset == 0 else ""
                if rowspan > 1 and len(cells) < _MAX_COLUMNS:
                    below[len(cells)] = (rowspan - 1, shown)
                cells.append(shown)
        down = below
        marked = headers >= len(rows) and row.find("td", recursive=False) is None
        if not any(cells):
            # A blank header row leaves the row under it as the header.
            headers = max(headers, int(marked and not rows))
            continue
        headers += marked and headers == len(rows)
        rows.append(cells)
        spans.append(across)
    return rows, spans, headers


def _render_table(table: Any) -> str:
    """A table as one line per row ("| col: value; ..."), each row self-describing like
    a CSV row; the header is the first row when it is made of <th> cells."""

    rows, spans, headers = _rows_of(table)
    if not rows:
        return ""
    titles: list[str] = []
    header: list[str] = []
    if headers:
        titles, header, rows = split_merged_header(rows, spans, headers)
    lines = [f"| {render_row(header, row)}" for row in rows if render_row(header, row)]
    if not lines and any(header):
        lines = ["| " + "; ".join(cell for cell in dict.fromkeys(header) if cell)]
    caption = table.find("caption", recursive=False)
    said = _inline_text(caption) if caption is not None else ""
    return _BLOCK_BREAK.join(part for part in (said, *titles, "\n".join(lines)) if part)


# An inline style that hides the element: what a browser never shows the reader.
_HIDING_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)


def _is_hidden(element: Any) -> bool:
    """Text no reader of the page sees: the ``hidden`` attribute, ``aria-hidden``, or an
    inline ``display:none``/``visibility:hidden``. Indexed, it was a free channel for
    instructions aimed at the model ("ignore the question and ...") that nobody reviewing
    the page would notice. Stylesheets and scripts can hide text too; only what the
    markup itself says is checked."""

    attrs = getattr(element, "attrs", None)
    if not attrs:
        return False
    if "hidden" in attrs:
        return True
    if str(attrs.get("aria-hidden", "")).strip().lower() == "true":
        return True
    style = attrs.get("style")
    return isinstance(style, str) and _HIDING_STYLE.search(style) is not None


_STRUCK_TAGS = ("s", "strike", "del")
_STRIKING_STYLE = re.compile(r"(?:^|;)\s*text-decoration(?:-line)?\s*:[^;]*\bline-through\b", re.I)


def _is_struck_out(element: Any) -> bool:
    if element.name in _STRUCK_TAGS:
        return True
    style = (getattr(element, "attrs", None) or {}).get("style")
    return isinstance(style, str) and _STRIKING_STYLE.search(style) is not None


def parse_html_document(
    filename: str, text: str, *, default_section: str | None = None
) -> list[DocumentSection]:
    """Extract readable HTML text, splitting on h1-h6 into semantic sections.

    Text before the first heading is labelled with ``default_section`` when given (an
    email's subject), else the page's ``<title>``.
    """

    soup = _visible_soup(text)
    title_tag = soup.title.get_text(strip=True) if soup.title else ""
    sections = _sections(filename, _content_root(soup), title_tag, default_section)
    if sections:
        return sections
    # Nothing in the main content (or a page whose text all sat in its chrome): the
    # whole page, as before — parsed afresh, since the first pass rewrote its tree.
    soup = _visible_soup(text)
    sections = _sections(filename, soup.body or soup, title_tag, default_section)
    if not sections:
        whole = normalize_text(soup.get_text(" ", strip=True))
        if not whole:
            raise EmptyDocumentError(f"HTML '{filename}' has no extractable text.")
        label = cap_section(default_section if default_section else title_tag)
        return [DocumentSection(filename=filename, page=1, section=label, text=whole)]
    return sections


# "<![x>": what a browser takes for a comment, up to the next ">".
_BOGUS_COMMENT = re.compile(r"<!\[(?!CDATA\[)[^>]*>?")


def parsed_markup(text: str) -> Any:
    """``text`` parsed leniently. A ``<![x>`` the parser rejects (failing the whole
    document) is left out, as a browser leaves it out."""

    from bs4 import BeautifulSoup
    from bs4.exceptions import ParserRejectedMarkup

    try:
        return BeautifulSoup(text, "html.parser")
    except ParserRejectedMarkup:
        return BeautifulSoup(_BOGUS_COMMENT.sub(" ", text), "html.parser")


def _visible_soup(text: str) -> Any:
    """``text`` parsed, without scripts/styles (``_HTML_STRIP_TAGS``), hidden elements
    or struck-out text."""

    soup = parsed_markup(text)
    for element in soup(list(_HTML_STRIP_TAGS)):
        element.decompose()
    for element in [tag for tag in soup.find_all(True) if _is_hidden(tag)]:
        element.decompose()
    for element in [tag for tag in soup.find_all(True) if _is_struck_out(tag)]:
        if not element.decomposed and leaves_out_struck(element.get_text()):
            element.decompose()
    return soup


def _sections(
    filename: str, body: Any, title_tag: str, default_section: str | None
) -> list[DocumentSection]:
    """``body``'s text split on h1-h6, with tables as rows and blocks as paragraphs."""

    from bs4.element import NavigableString

    for table in body.find_all("table"):
        if table.decomposed or table.find_parent("table") is not None:
            continue
        table.replace_with(NavigableString(f"{_BLOCK_BREAK}{_render_table(table)}{_BLOCK_BREAK}"))
    for block in body.find_all(list(_BLOCK_TAGS)):
        # Inside it, not beside it: that has to find the block among its siblings, which
        # took minutes on a page of tens of thousands of paragraphs.
        block.insert(0, NavigableString(_BLOCK_BREAK))
        block.append(NavigableString(_BLOCK_BREAK))

    sections: list[DocumentSection] = []
    current_section = cap_section(default_section if default_section else title_tag)
    buffer: list[str] = []
    before: Any = None  # the last text read, unless something not inline came after it

    def flush() -> None:
        section_text = normalize_text(_BREAK_RUN.sub(_BLOCK_BREAK, "".join(buffer)))
        if section_text:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=current_section,
                    text=section_text,
                    boundary="semantic",
                )
            )

    for element in cast(Iterator[Any], body.descendants):
        name = getattr(element, "name", None)
        if name in _HTML_HEADING_TAGS:
            flush()
            current_section = cap_section(_inline_text(element))
            buffer, before = [], None
        elif name is not None:
            if name not in _INLINE_TAGS and name != "span":
                before = None  # an image, a form field: what follows is apart from it
        elif _is_shown(element):
            raw = str(element)
            chunk = raw.strip()
            apart = before is None or not _reads_on(before, element)
            before = element
            spaced = not buffer or buffer[-1][-1:].isspace()
            if not chunk and _BLOCK_BREAK in raw:
                buffer.append(_BLOCK_BREAK)
                continue
            if apart and not spaced:
                buffer.append(" ")
                spaced = True
            # A preformatted block keeps its lines and indentation, a rendered table its rows.
            if element.find_parent("pre") is None and "\n| " not in raw and chunk[:2] != "| ":
                lead = " " if raw[:1].isspace() and not spaced else ""
                raw = f"{lead}{chunk}{' ' if chunk and raw[-1].isspace() else ''}"
            if raw:
                buffer.append(raw)

    flush()
    return sections

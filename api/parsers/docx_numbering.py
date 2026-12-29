"""Word's automatic numbers: "4.2" before "Termination", "1." before a step.

Word stores no number with a numbered paragraph, only which list it belongs to and how
deep; the number is worked out as the document is shown. Left out, "what does clause 4.2
say?" matched nothing. ``paragraph_numbers`` works them out as Word does: the list
from the paragraph or its style, each level's start, format and text ("%1.%2"), counted
in document order. A number that can't be worked out (a format not listed here) is left
out: a wrong clause number is worse than none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_LEVELS = 9
_PLACEHOLDER_RE = re.compile(r"%([1-9])")
# Styles based on styles based on ...: a real chain is a few long.
_MAX_STYLE_CHAIN = 32


@dataclass(frozen=True)
class _Level:
    start: int = 0
    number_format: str = "decimal"
    text: str = ""
    # The style that is this level ("Heading 2").
    style: str | None = None
    # Restarts only after this level (1-based) or one above it; 0: never. None: after any.
    restart: int | None = None
    # Every number in it is written 1, 2, 3 (Word's "legal style numbering").
    legal: bool = False


@dataclass
class _List:
    """A ``w:num``: an instance of an abstract list, some levels changed."""

    abstract: str
    levels: dict[int, _Level]
    # Levels this instance starts at a number of its own.
    starts: dict[int, int] = field(default_factory=dict)


@dataclass
class _Style:
    based_on: str | None = None
    list_id: str | None = None
    level: int | None = None


def _value(parent: Any, name: str) -> str | None:
    found = parent.find(f"{_W}{name}") if parent is not None else None
    return None if found is None else found.get(f"{_W}val")


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def _is_on(parent: Any, name: str) -> bool:
    found = parent.find(f"{_W}{name}") if parent is not None else None
    return found is not None and found.get(f"{_W}val") not in ("0", "false", "off")


def _level(element: Any) -> _Level:
    return _Level(
        start=_int(_value(element, "start")) or 0,
        number_format=_value(element, "numFmt") or "decimal",
        text=_value(element, "lvlText") or "",
        style=_value(element, "pStyle"),
        restart=_int(_value(element, "lvlRestart")),
        legal=_is_on(element, "isLgl"),
    )


def _levels(element: Any) -> dict[int, _Level]:
    found = {}
    for level in element.iterchildren(f"{_W}lvl"):
        position = _int(level.get(f"{_W}ilvl"))
        if position is not None and 0 <= position < _LEVELS:
            found[position] = _level(level)
    return found


def _numbering_of(properties: Any) -> tuple[str | None, int | None]:
    """A ``w:pPr``'s list id and level, each None when it doesn't say."""

    numbering = properties.find(f"{_W}numPr") if properties is not None else None
    return _value(numbering, "numId"), _int(_value(numbering, "ilvl"))


def _styles(root: Any) -> tuple[dict[str, _Style], str | None]:
    """The paragraph styles by id, and the one used by paragraphs that name none."""

    styles: dict[str, _Style] = {}
    default = None
    for style in root.iterchildren(f"{_W}style") if root is not None else ():
        if style.get(f"{_W}type") not in (None, "paragraph", "numbering"):
            continue
        name = style.get(f"{_W}styleId")
        if not name:
            continue
        list_id, level = _numbering_of(style.find(f"{_W}pPr"))
        styles[name] = _Style(_value(style, "basedOn"), list_id, level)
        if style.get(f"{_W}type") == "paragraph" and style.get(f"{_W}default") in ("1", "true"):
            default = name
    return styles, default


def _lists(root: Any, styles: dict[str, _Style]) -> dict[str, _List]:
    abstracts: dict[str, dict[int, _Level]] = {}
    linked: dict[str, str] = {}
    for abstract in root.iterchildren(f"{_W}abstractNum"):
        name = abstract.get(f"{_W}abstractNumId")
        abstracts[name] = _levels(abstract)
        # A list style: its levels are those of the list the style names.
        link = _value(abstract, "numStyleLink")
        if link:
            linked[name] = link
    instances = {num.get(f"{_W}numId"): num for num in root.iterchildren(f"{_W}num")}
    lists: dict[str, _List] = {}
    for list_id, num in instances.items():
        abstract = _value(num, "abstractNumId") or ""
        style = styles.get(linked.get(abstract, ""))
        if style is not None and style.list_id in instances:
            abstract = _value(instances[style.list_id], "abstractNumId") or abstract
        entry = _List(abstract, dict(abstracts.get(abstract, {})))
        for override in num.iterchildren(f"{_W}lvlOverride"):
            position = _int(override.get(f"{_W}ilvl"))
            if position is None or not 0 <= position < _LEVELS:
                continue
            own = override.find(f"{_W}lvl")
            if own is not None:
                entry.levels[position] = _level(own)
            start = _int(_value(override, "startOverride"))
            if start is not None:
                entry.starts[position] = start
                if position in entry.levels:
                    entry.levels[position] = replace(entry.levels[position], start=start)
        lists[list_id] = entry
    return lists


def _roman(number: int) -> str:
    out = ""
    for value, letters in (
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
        (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    ):  # fmt: skip
        out += letters * (number // value)
        number %= value
    return out


def _formatted(number: int, number_format: str) -> str | None:
    """``number`` as Word writes it in ``number_format``; None for one not known here."""

    if number_format == "decimal":
        return str(number)
    if number_format == "decimalZero":
        return f"{number:02d}"
    if not 0 < number < 4000:
        return None
    if number_format in ("lowerRoman", "upperRoman"):
        roman = _roman(number)
        return roman if number_format == "lowerRoman" else roman.upper()
    if number_format in ("lowerLetter", "upperLetter"):
        # a … z, then aa, bb: the letter repeated.
        letter = chr(ord("a") + (number - 1) % 26) * ((number - 1) // 26 + 1)
        return letter if number_format == "lowerLetter" else letter.upper()
    return None


class _Numbering:
    def __init__(self, numbering: Any, styles: Any) -> None:
        self._styles, self._default_style = _styles(styles)
        self._lists = _lists(numbering, self._styles)
        # Counts belong to the abstract list: two instances of one go on from each other.
        self._counts: dict[str, dict[int, int]] = {}
        self._started: set[tuple[str, int]] = set()

    def _place(self, properties: Any) -> tuple[_List, str, int] | None:
        """The list, its id and the level a paragraph is in; None for no list."""

        list_id, level = _numbering_of(properties)
        style = _value(properties, "pStyle") or self._default_style
        names: list[str] = []
        while style is not None and style in self._styles and len(names) < _MAX_STYLE_CHAIN:
            if style in names:
                break
            names.append(style)
            entry = self._styles[style]
            if list_id is None:
                list_id = entry.list_id
                if level is None:
                    level = entry.level
            style = entry.based_on
        found = self._lists.get(list_id or "")
        if found is None or list_id is None:  # numId 0 takes a style's numbering off
            return None
        if level is None:
            # A style names only its list; the list says which level the style is.
            level = next(
                (at for name in names for at, own in found.levels.items() if own.style == name), 0
            )
        return (found, list_id, level) if level in found.levels else None

    def number(self, paragraph: Any) -> str:
        """The number Word shows before ``paragraph`` ("" for none), counting it."""

        properties = paragraph.find(f"{_W}pPr")
        mark = properties.find(f"{_W}rPr") if properties is not None else None
        if mark is not None and (
            any(mark.find(f"{_W}{gone}") is not None for gone in ("del", "moveFrom"))
            or _is_on(mark, "vanish")
        ):
            return ""  # a deleted, moved-away or hidden paragraph isn't counted
        place = self._place(properties)
        if place is None:
            return ""
        entry, list_id, level = place
        own = entry.levels[level]
        counts = self._counts.setdefault(entry.abstract, {})
        first_here = (list_id, level) not in self._started
        self._started.add((list_id, level))
        if level not in counts or (first_here and level in entry.starts):
            counts[level] = own.start
        else:
            counts[level] += 1
        for deeper in [at for at in counts if at > level]:
            after = entry.levels.get(deeper, _Level()).restart
            if after is None or level < after:
                del counts[deeper]
        return self._shown(entry, own, counts)

    @staticmethod
    def _shown(entry: _List, own: _Level, counts: dict[int, int]) -> str:
        if own.number_format in ("bullet", "none") or not _PLACEHOLDER_RE.search(own.text):
            return ""
        known = True

        def written(match: re.Match[str]) -> str:
            nonlocal known
            at = int(match.group(1)) - 1
            level = entry.levels.get(at)
            if level is None:
                known = False
                return ""
            number_format = "decimal" if own.legal else level.number_format
            text = _formatted(counts.get(at, level.start), number_format)
            known = known and text is not None
            return text or ""

        shown = _PLACEHOLDER_RE.sub(written, own.text).strip()
        return shown if known else ""


def _part_root(document: Any, kind: str) -> Any:
    """The root element of the document's ``kind`` part ("numbering", "styles"), or None."""

    from docx.oxml import parse_xml

    for rel in document.part.rels.values():
        if rel.is_external or not rel.reltype.endswith(f"/relationships/{kind}"):
            continue
        part = rel.target_part
        element = getattr(part, "element", None)
        return element if element is not None else parse_xml(part.blob)
    return None


def paragraph_numbers(document: Any, paragraphs: Iterable[Any]) -> dict[Any, str]:
    """The number shown before each of ``paragraphs`` (every one of the document's body,
    in order, empty ones included: Word counts them), for those that have one."""

    numbering = _part_root(document, "numbering")
    if numbering is None:
        return {}
    counter = _Numbering(numbering, _part_root(document, "styles"))
    return {paragraph: number for paragraph in paragraphs if (number := counter.number(paragraph))}

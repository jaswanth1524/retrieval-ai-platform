"""JSON documents and source code: text formats with a structure of their own."""

from __future__ import annotations

import json
import re
from typing import Any
from xml.etree import ElementTree

from api.parsers.common import (
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    cap_section,
    infer_section,
)
from api.parsers.text import parse_plain_text_document

# Past this depth a value is written out as compact JSON rather than walked further.
_MAX_JSON_DEPTH = 32
# A list of plain values is one line ("tags: a, b, c") up to this many of them.
_MAX_INLINE_ITEMS = 50

# Source code and configuration read as text, split at blank lines.
CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".go",
        ".java",
        ".rs",
        ".rb",
        ".c",
        ".cpp",
        ".h",
        ".sh",
        ".sql",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".conf",
        ".cfg",
        ".log",
        ".css",
        ".php",
        ".cs",
        ".kt",
        ".swift",
        ".lua",
    }
)


def parse_json_document(filename: str, text: str) -> list[DocumentSection]:
    """One section per top-level key (or per item of a top-level list), each value
    written out as ``path › to › key: value`` lines, one fact a line.

    Each line is a unit of its own (``line_units``): a chunk never ends in the middle
    of a value, and a citation quotes the one fact it rests on.
    """

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DocumentParseError(
            f"'{filename}' is not valid JSON: {exc.msg} (line {exc.lineno})."
        ) from exc
    except RecursionError as exc:
        raise DocumentParseError(f"'{filename}' is nested too deeply to read.") from exc
    except ValueError as exc:
        # Python's limit on integer digits (a number thousands of digits long).
        raise DocumentParseError(f"'{filename}' holds a number too long to read.") from exc

    if isinstance(data, dict):
        items: list[tuple[str, Any]] = [(str(key), value) for key, value in data.items()]
    elif isinstance(data, list):
        items = [(f"Item {number}", value) for number, value in enumerate(data, start=1)]
    else:
        items = [("Value", data)]

    sections: list[DocumentSection] = []
    for label, value in items:
        lines = list(_lines(value, label, 0))
        body = "\n".join(" ".join(line.split()) for line in lines if line.strip())
        if body:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=cap_section(label),
                    text=body,
                    boundary="semantic",
                    line_units=True,
                )
            )
    if not sections:
        raise EmptyDocumentError(f"JSON document '{filename}' has no values to index.")
    return sections


# Records past this are refused, not truncated: a JSONL file is usually a whole export.
_MAX_JSONL_RECORDS = 100_000


def parse_jsonl_document(filename: str, text: str) -> list[DocumentSection]:
    """JSON Lines: one section per record, written out as ``parse_json_document``
    writes a list's items (``Record 3 › key: value``)."""

    records: list[Any] = []
    # Only "\n" ends a record: a JSON string may hold a raw U+2028 or U+0085, which
    # splitlines() would cut it at.
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        if len(records) >= _MAX_JSONL_RECORDS:
            raise DocumentParseError(
                f"'{filename}' has more than {_MAX_JSONL_RECORDS} records; split it."
            )
        try:
            records.append(json.loads(line))
        except (ValueError, RecursionError) as exc:
            raise DocumentParseError(f"'{filename}' line {number} is not valid JSON.") from exc
    sections: list[DocumentSection] = []
    for number, record in enumerate(records, start=1):
        label = f"Record {number}"
        body = "\n".join(
            " ".join(line.split()) for line in _lines(record, label, 0) if line.strip()
        )
        if body:
            sections.append(
                DocumentSection(
                    filename=filename,
                    page=1,
                    section=label,
                    text=body,
                    boundary="semantic",
                    line_units=True,
                )
            )
    if not sections:
        raise EmptyDocumentError(f"JSON Lines document '{filename}' has no records to index.")
    return sections


# Element names of running text: a file with one is a document, not data.
_PROSE_ELEMENTS = frozenset(("p", "para", "paragraph", "simpara", "body", "text", "abstract"))
# A field's value is a few words; a document's sentences are longer or end in a stop.
_VALUE_MAX_WORDS = 12
_VALUE_SHARE = 0.8


def _local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _xml_attributes(element: ElementTree.Element) -> dict[str, str]:
    """An element's attributes that say something (not where its schema is)."""

    return {
        _local_name(name): " ".join(value.split())
        for name, value in element.attrib.items()
        if value.strip() and not name.startswith("{http://www.w3.org/2001/XMLSchema-instance}")
    }


def _is_data(root: ElementTree.Element) -> bool:
    """Whether an XML file is records and fields (an invoice, an export) rather than a
    document: no text beside markup, no paragraphs, and nearly every value a few words."""

    values: list[str] = []
    pending = [(root, 0)]
    while pending:
        element, depth = pending.pop()
        said = (element.text or "").strip()
        if (
            depth >= _MAX_JSON_DEPTH
            or _local_name(element.tag).lower() in _PROSE_ELEMENTS
            or (len(element) and said)
            or any((child.tail or "").strip() for child in element)
        ):
            return False
        if said:
            values.append(said)
        values.extend(_xml_attributes(element).values())
        pending.extend((child, depth + 1) for child in element)
    short = sum(
        len(value.split()) <= _VALUE_MAX_WORDS
        and not (value.endswith((".", "!", "?")) and " " in value)
        for value in values
    )
    return len(values) >= 2 and short >= _VALUE_SHARE * len(values)


def _xml_value(element: ElementTree.Element) -> Any:
    """An element as JSON would hold it: its text, or its attributes and children by
    name (a list where a name repeats)."""

    attributes = _xml_attributes(element)
    text = " ".join((element.text or "").split())
    if not len(element):
        if not attributes:
            return text
        if text:
            named = "; ".join(f"{name}: {value}" for name, value in attributes.items())
            return f"{text} ({named})"
    value: dict[str, Any] = dict(attributes)
    for child in element:
        name, item = _local_name(child.tag), _xml_value(child)
        if item in ("", {}):
            continue
        if name not in value:
            value[name] = item
        elif isinstance(value[name], list):
            value[name].append(item)
        else:
            value[name] = [value[name], item]
    return value


def _data_sections(filename: str, root: ElementTree.Element) -> list[DocumentSection]:
    """A data file's facts as JSON's are written ("invoice › total: 310.50 (currency:
    EUR)"): a section for the plain fields at the top, and one per record under them."""

    path = _local_name(root.tag)
    value = _xml_value(root)
    # A wrapper around the records ("rss › channel") is part of their path.
    while isinstance(value, dict) and len(value) == 1:
        name, inner = next(iter(value.items()))
        if not isinstance(inner, dict):
            break
        path, value = f"{path} › {name}", inner
    fields: list[str] = []
    records: list[tuple[str, Any]] = []
    for name, item in value.items() if isinstance(value, dict) else ():
        if isinstance(item, list) and any(isinstance(entry, dict) for entry in item):
            records.extend(
                (f"{path} › {name} [{number}]", entry) for number, entry in enumerate(item, start=1)
            )
        elif isinstance(item, dict):
            records.append((f"{path} › {name}", item))
        else:
            fields.extend(_lines(item, f"{path} › {name}", 0))
    parts = [(path, fields), *((label, _lines(item, label, 0)) for label, item in records)]
    return [
        DocumentSection(
            filename=filename,
            page=1,
            section=cap_section(label),
            text="\n".join(lines),
            boundary="semantic",
            line_units=True,
        )
        for label, lines in parts
        if lines
    ]


def parse_xml_document(filename: str, content: bytes, text: str) -> list[DocumentSection]:
    """XML read for its text: every element's text on its own line, the markup gone. A
    file of records and fields (``_is_data``) keeps the names, as JSON does: "310.50"
    alone didn't say it was the total. A DTD or entity declaration is refused (billion
    laughs, external entities)."""

    from bs4.element import CData, NavigableString, Script, Stylesheet, TemplateString

    from api.parsers.common import declares_dtd
    from api.parsers.html import parsed_markup

    if declares_dtd(content):
        raise DocumentParseError(f"'{filename}' declares a DTD or entities; it is not read.")
    try:
        root = ElementTree.fromstring(text)  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
        # One element alone has no field to name: read as its text.
        if _is_data(root) and (sections := _data_sections(filename, root)):
            return sections
        read = "\n".join(root.itertext())
    except (ElementTree.ParseError, ValueError):
        # Not well-formed: read leniently. As HTML, whose <style>, <script> and <template>
        # aren't text; here they are elements like any other.
        texts = (NavigableString, CData, Script, Stylesheet, TemplateString)
        read = parsed_markup(text).get_text("\n", types=texts)
    lines = [" ".join(piece.split()) for piece in read.splitlines()]
    body = "\n\n".join(line for line in lines if line)
    if not body:
        raise EmptyDocumentError(f"XML document '{filename}' has no text to index.")
    return parse_plain_text_document(filename, body)


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _lines(value: Any, path: str, depth: int) -> list[str]:
    if depth >= _MAX_JSON_DEPTH:
        return [f"{path}: {json.dumps(value, ensure_ascii=False)}"]
    if isinstance(value, dict):
        if not value:
            return []
        lines: list[str] = []
        for key, item in value.items():
            lines.extend(_lines(item, f"{path} › {key}", depth + 1))
        return lines
    if isinstance(value, list):
        if not value:
            return []
        if len(value) <= _MAX_INLINE_ITEMS and not any(
            isinstance(item, dict | list) for item in value
        ):
            return [f"{path}: {', '.join(_scalar(item) for item in value)}"]
        lines = []
        for number, item in enumerate(value, start=1):
            lines.extend(_lines(item, f"{path} [{number}]", depth + 1))
        return lines
    return [f"{path}: {_scalar(value)}"]


def parse_code_document(filename: str, text: str) -> list[DocumentSection]:
    """Source code, config files and logs, split at blank lines like plain text: a
    block's first line (a function's signature, a config table's name) labels it. Lines
    and indentation stay (``DocumentSection.verbatim``): in YAML and Python they are the
    meaning, and a log read as one line says nothing of what came after what."""

    blocks = [block.strip("\n") for block in re.split(r"\n(?:[^\S\n]*\n)+", text)]
    sections = [
        DocumentSection(
            filename=filename,
            page=1,
            section=infer_section(block.strip()),
            text=block.rstrip(),
            verbatim=True,
        )
        for block in blocks
        if block.strip()
    ]
    if not sections:
        raise EmptyDocumentError(f"'{filename}' is empty.")
    return sections

"""Word's automatic numbers on headings, steps and table columns."""

from __future__ import annotations

import io
from typing import Any

import docx
import pytest

from api.documents import parse_document_bytes
from tests.factories import make_test_settings


def _read(name: str, content: bytes, **settings: Any) -> list[tuple[str, str]]:
    sections = parse_document_bytes(name, content, make_test_settings(**settings))
    return [(section.section, section.text) for section in sections]


def _all_text(name: str, content: bytes, **settings: Any) -> str:
    return "\n".join(f"{label}\n{text}" for label, text in _read(name, content, **settings))


def _docx(fill: Any) -> bytes:
    from docx import Document

    document = Document()
    fill(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _numbering(document: Any, *levels: str, num: str = "", list_id: int = 90) -> None:
    """An abstract list of ``levels`` (``w:lvl`` contents) and its instance ``list_id``."""

    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    root = document.part.numbering_part.element
    body = "".join(f'<w:lvl w:ilvl="{at}">{level}</w:lvl>' for at, level in enumerate(levels))
    first = root.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}num",
    )
    abstract = parse_xml(
        f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{list_id}">{body}</w:abstractNum>'
    )
    first.addprevious(abstract)
    root.append(
        parse_xml(
            f'<w:num {nsdecls("w")} w:numId="{list_id}"><w:abstractNumId w:val="{list_id}"/>'
            f"{num}</w:num>"
        )
    )


def _level(text: str, number_format: str = "decimal", start: int = 1, more: str = "") -> str:
    return (
        f'<w:start w:val="{start}"/><w:numFmt w:val="{number_format}"/>{more}'
        f'<w:lvlText w:val="{text}"/>'
    )


def _numbered(paragraph: Any, level: int = 0, list_id: int = 90) -> None:
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    paragraph._p.get_or_add_pPr().append(
        parse_xml(
            f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/><w:numId w:val="{list_id}"/>'
            "</w:numPr>"
        )
    )


def test_numbered_headings_and_steps_carry_their_numbers() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1."), _level("%1.%2"), _level("(%3)", "lowerLetter"))
        for text, level in (
            ("Payment", 0),
            ("Term", 0),
            ("Length", 1),
            ("Termination", 1),
            ("Notice", 2),
            ("Fees", 2),
            ("Law", 0),
            ("Courts", 1),
        ):
            _numbered(document.add_heading(text, level=level + 1), level)
            document.add_paragraph(f"About {text.lower()}.")

    labels = [label for label, _ in _read("c.docx", _docx(fill))]
    assert labels == [
        "1. Payment",
        "2. Term",
        "2.1 Length",
        "2.2 Termination",
        "(a) Notice",
        "(b) Fees",
        "3. Law",
        "3.1 Courts",
    ]


def test_a_list_style_numbers_its_paragraphs_and_bullets_have_none() -> None:
    def fill(document: Any) -> None:
        for text in ("Pay first", "", "Then sign"):
            document.add_paragraph(text, style="List Number")
        document.add_paragraph("A point", style="List Bullet")

    # Word counts the empty paragraph too: it shows "2." on a line of its own.
    assert _read("l.docx", _docx(fill))[0][1] == "1. Pay first\n\n3. Then sign\n\nA point"


def test_numbers_follow_starts_restarts_and_formats() -> None:
    def fill(document: Any) -> None:
        _numbering(
            document,
            _level("Article %1", "upperRoman", start=4),
            _level("%1.%2", more="<w:isLgl/>"),
        )
        _numbered(document.add_paragraph("Scope"))
        _numbered(document.add_paragraph("Detail"), 1)
        # The same list again under another id, told to start at 9.
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        document.part.numbering_part.element.append(
            parse_xml(
                f'<w:num {nsdecls("w")} w:numId="91"><w:abstractNumId w:val="90"/>'
                '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="9"/></w:lvlOverride></w:num>'
            )
        )
        _numbered(document.add_paragraph("Later"), 0, 91)
        _numbered(document.add_paragraph("Last"), 0, 91)

    assert _read("a.docx", _docx(fill))[0][1].split("\n\n") == [
        "Article IV Scope",
        "4.1 Detail",
        "Article IX Later",
        "Article X Last",
    ]


def test_a_number_that_cannot_be_worked_out_is_left_out() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1.", "japaneseCounting"), _level("%1.%2"))
        _numbered(document.add_paragraph("Scope"))
        _numbered(document.add_paragraph("Detail"), 1)
        _numbered(document.add_paragraph("No such list"), 0, 555)
        document.add_paragraph("Plain")

    assert _read("a.docx", _docx(fill))[0][1] == "Scope\n\nDetail\n\nNo such list\n\nPlain"


def test_a_numbered_table_column_keeps_its_numbers() -> None:
    def fill(document: Any) -> None:
        _numbering(document, _level("%1."))
        table = document.add_table(rows=3, cols=2)
        for at, (first, second) in enumerate((("No", "Task"), ("", "Sweep"), ("", "Mop"))):
            table.cell(at, 0).text, table.cell(at, 1).text = first, second
            if at:
                _numbered(table.cell(at, 0).paragraphs[0])

    assert "| No: 1.; Task: Sweep\n| No: 2.; Task: Mop" in _all_text("t.docx", _docx(fill))


@pytest.mark.parametrize("change", ["moveFrom", "del"])
def test_a_clause_moved_or_deleted_under_track_changes_takes_no_number(change: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    document = docx.Document()
    for text in ("Rent is paid monthly.", "Pets are allowed.", "Notice is six months."):
        document.add_paragraph(text, style="List Number")
    moved = document.paragraphs[1]
    mark, removed = OxmlElement("w:rPr"), OxmlElement(f"w:{change}")
    mark.append(OxmlElement(f"w:{change}"))
    moved._p.get_or_add_pPr().append(mark)
    run = moved._p.find(qn("w:r"))
    moved._p.remove(run)
    removed.append(run)
    moved._p.append(removed)
    content = io.BytesIO()
    document.save(content)
    (section,) = parse_document_bytes("a.docx", content.getvalue(), make_test_settings())
    assert section.text == "1. Rent is paid monthly.\n\n2. Notice is six months."

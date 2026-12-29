"""Word headings are recognised by what makes them headings, not only by a style whose
name starts with "Heading"."""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Any

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from api.documents import parse_document_bytes


def _outline(element: Any, level: int) -> None:
    mark = OxmlElement("w:outlineLvl")
    mark.set(qn("w:val"), str(level))
    element.get_or_add_pPr().append(mark)


def _style(document: Any, name: str, base: str | None = None, level: int | None = None) -> str:
    style = document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
    style.base_style = document.styles[base] if base else None
    if level is not None:
        _outline(style.element, level)
    return name


def _sections(fill: Callable[[Any], None]) -> list[tuple[str, str]]:
    document = Document()
    fill(document)
    out = io.BytesIO()
    document.save(out)
    parsed = parse_document_bytes("a.docx", out.getvalue())
    return [(section.section, section.text) for section in parsed]


def _based_on_heading(document: Any) -> str:
    return _style(document, "Acme Clause", _style(document, "Acme Base", "Heading 1"))


@pytest.mark.parametrize(
    "style",
    [
        _based_on_heading,
        lambda document: _style(document, "Kapitel", level=0),
        lambda document: "Title",
        lambda document: _style(document, "Cover", "Title"),
    ],
    ids=["based on Heading 1", "outline level", "Title", "based on Title"],
)
def test_a_heading_in_a_style_of_its_own_starts_a_section(style: Callable[[Any], str]) -> None:
    def fill(document: Any) -> None:
        name = style(document)
        for title, body in (("Leave", "Twenty days a year."), ("Travel", "Book early.")):
            document.add_paragraph(title, style=name)
            document.add_paragraph(body)

    assert _sections(fill) == [
        ("Leave", "Leave\n\nTwenty days a year."),
        ("Travel", "Travel\n\nBook early."),
    ]


def test_a_paragraph_with_an_outline_level_of_its_own_is_a_heading() -> None:
    def fill(document: Any) -> None:
        document.add_paragraph("Intro text.")
        _outline(document.add_paragraph("Parking")._p, 1)
        document.add_paragraph("Parking is free.")

    assert [label for label, _ in _sections(fill)] == ["Document", "Parking"]


def test_body_text_is_no_heading() -> None:
    def fill(document: Any) -> None:
        document.add_heading("Leave", level=1)
        # Level 9 is body text, whatever the style is based on.
        contents = _style(document, "Contents title", "Heading 1", level=9)
        document.add_paragraph("On this page", style=contents)
        document.add_paragraph("A normal line.", style=_style(document, "Acme Body", "Normal"))
        # Contracts number whole clauses in an outline style: that is their text.
        clause = "The tenant pays the rent on the first working day of each month, " * 3
        document.add_paragraph(clause, style=_style(document, "Clause Level 2", level=1))

    assert [label for label, _ in _sections(fill)] == ["Leave"]


def test_styles_based_on_each_other_do_not_hang() -> None:
    def fill(document: Any) -> None:
        first, second = _style(document, "One"), _style(document, "Two", "One")
        document.styles[first].base_style = document.styles[second]
        document.add_paragraph("Round and round.", style=second)

    assert _sections(fill) == [("Document", "Round and round.")]

"""Word, PowerPoint and OpenDocument: a passage never starts or ends inside a table row or
a list item, and rows stay on lines of their own."""

from __future__ import annotations

import io
from collections.abc import Callable
from html import escape

import pytest
from docx import Document
from pptx import Presentation
from pptx.util import Inches

from api.chunking import HeuristicTokenCounter, _whole_row_sentences
from api.documents import DocumentChunk, chunk_sections, parse_document_bytes
from api.named_rows import columns_of, named_rows
from api.reranking import RerankedChunk
from tests.factories import make_test_settings
from tests.samples import odf_bytes, odp_slide, odt_bytes

HEADER = ["Rule", "Contact", "Days"]
# A cell of two sentences: the chunker breaks prose there, never a row.
ROWS = [[f"Rule {n} applies. Call first", f"Desk {n}", str(n)] for n in range(1, 25)]
ITEMS = [f"Step {n} asks the team lead for a signed form before travelling" for n in range(1, 25)]
AFTER = "Managers approve leave requests"


def _docx(rows: list[list[str]], items: list[str], style: str = "List Bullet") -> bytes:
    document = Document()
    document.add_heading("Leave", level=1)
    if rows:
        table = document.add_table(rows=len(rows), cols=len(rows[0]))
        for row, cells in zip(table.rows, rows, strict=True):
            for cell, text in zip(row.cells, cells, strict=True):
                cell.text = text
    for item in items:
        document.add_paragraph(item, style=style)
    document.add_paragraph(AFTER)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _pptx(rows: list[list[str]], items: list[str]) -> bytes:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Leave"
    box = (Inches(1), Inches(1), Inches(8), Inches(5))
    if rows:
        table = slide.shapes.add_table(len(rows), len(rows[0]), *box).table
        for at, cells in enumerate(rows):
            for column, text in enumerate(cells):
                table.cell(at, column).text = text
    if items:
        slide.shapes.add_textbox(*box).text_frame.text = "\n".join(items)
    slide.shapes.add_textbox(*box).text_frame.text = AFTER
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _odf_table(rows: list[list[str]]) -> str:
    cells = (
        "".join(f"<table:table-cell><text:p>{escape(c)}</text:p></table:table-cell>" for c in row)
        for row in rows
    )
    body = "".join(f"<table:table-row>{row}</table:table-row>" for row in cells)
    return f"<table:table>{body}</table:table>" if rows else ""


def _odf_list(items: list[str]) -> str:
    body = "".join(f"<text:list-item><text:p>{escape(i)}</text:p></text:list-item>" for i in items)
    return f"<text:list>{body}</text:list>" if items else ""


def _odt(rows: list[list[str]], items: list[str]) -> bytes:
    return odt_bytes(_odf_table(rows) + _odf_list(items) + f"<text:p>{AFTER}</text:p>")


def _odp(rows: list[list[str]], items: list[str]) -> bytes:
    frames = (
        f"<draw:frame>{_odf_table(rows)}</draw:frame>"
        f"<draw:frame><draw:text-box>{_odf_list(items)}<text:p>{AFTER}</text:p>"
        "</draw:text-box></draw:frame>"
    )
    slide = odp_slide("Leave", [])
    return odf_bytes("presentation", slide.replace("</draw:page>", f"{frames}</draw:page>"))


Build = Callable[[list[list[str]], list[str]], bytes]
FORMATS: dict[str, Build] = {"docx": _docx, "pptx": _pptx, "odt": _odt, "odp": _odp}


def _chunks(name: str, content: bytes, size: int = 60) -> list[DocumentChunk]:
    settings = make_test_settings(chunk_size_tokens=size, chunk_overlap_tokens=10)
    sections = parse_document_bytes(name, content, settings)
    return chunk_sections(sections, settings, HeuristicTokenCounter())


@pytest.mark.parametrize("kind", FORMATS)
def test_a_table_row_is_never_cut(kind: str) -> None:
    chunks = _chunks(f"a.{kind}", FORMATS[kind]([HEADER, *ROWS], []))
    assert len(chunks) > 5
    lines = [line for chunk in chunks for line in chunk.text.split("\n")]
    whole = {f"| Rule: {rule}; Contact: {desk}; Days: {days}" for rule, desk, days in ROWS}
    rows = [line for line in lines if "Rule " in line]
    assert set(rows) - {"| Rule | Contact | Days"} == whole
    # What follows the table isn't part of its last row.
    assert AFTER in lines


@pytest.mark.parametrize("kind", FORMATS)
def test_a_list_item_is_never_cut(kind: str) -> None:
    chunks = _chunks(f"a.{kind}", FORMATS[kind]([], ITEMS))
    assert len(chunks) > 3
    for item in ITEMS:
        assert any(item in chunk.text for chunk in chunks)
    starts = tuple(["Leave", AFTER, *ITEMS])
    assert all(chunk.text.startswith(starts) for chunk in chunks)
    assert all(chunk.text.endswith(starts) for chunk in chunks)


def test_a_numbered_item_keeps_its_number() -> None:
    chunks = _chunks("a.docx", _docx([], ITEMS, "List Number"))
    for number, item in enumerate(ITEMS, start=1):
        assert any(f"{number}. {item}" in chunk.text for chunk in chunks)
    assert not any(chunk.text.rstrip(".")[-1].isdigit() for chunk in chunks)


def test_an_articles_number_stays_with_it() -> None:
    text = "Article IV. Scope of the lease\n\n4.1. Rent\n\nb. Pets"
    units = _whole_row_sentences(text, 60, HeuristicTokenCounter())
    assert units == ["Article IV. Scope of the lease", "4.1. Rent", "b. Pets"]


def test_a_row_longer_than_a_passage_is_cut_at_a_sentence() -> None:
    long = " ".join(f"Clause {n} says what to do in case {n}." for n in range(1, 21))
    chunks = _chunks("a.docx", _docx([HEADER, [long, "Desk", "1"], *ROWS[:3]], []))
    parts = [chunk.text for chunk in chunks if "Clause" in chunk.text]
    assert len(parts) > 2
    assert all(part.startswith(("Leave", "| Rule: Clause", "Clause")) for part in parts)


def test_a_row_the_question_names_is_found_in_a_word_table() -> None:
    rows = [["Asset", "Site", "Price"], *([f"M-10{n}", f"Hall {n}", f"{n}00"] for n in range(6))]
    [chunk] = _chunks("a.docx", _docx(rows, []), size=400)
    passage = RerankedChunk("p", "a.docx", 1, "Leave", "c", chunk.text, 1.0, 0.9)
    found = named_rows("Where is asset M-103?", [passage])
    assert found == [(1, "| Asset: M-103; Site: Hall 3; Price: 300")]
    assert columns_of(found) == ["Asset", "Site", "Price"]


def test_a_document_that_opens_with_a_table_is_labelled_by_its_words() -> None:
    sections = parse_document_bytes("a.odt", _odt([HEADER, *ROWS[:3]], []))
    assert sections[0].section.startswith("Rule: Rule 1 applies.")

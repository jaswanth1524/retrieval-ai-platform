"""OpenDocument texts, spreadsheets and presentations."""

from __future__ import annotations

import io
import zipfile

import pytest

from api.documents import DocumentParseError, parse_document_bytes
from api.parsers.common import DocumentSection, EmptyDocumentError
from tests.factories import make_test_settings
from tests.samples import odf_bytes, odp_slide, ods_row, odt_bytes


def test_an_odt_reads_headings_paragraphs_lists_and_tables_in_order() -> None:
    body = (
        "<text:p>Preface before any heading.</text:p>"
        '<text:h text:outline-level="1">Leave policy</text:h>'
        '<text:p>Employees accrue<text:s/>twenty<text:s text:c="2"/>days.</text:p>'
        "<text:list><text:list-item><text:p>Carry over five.</text:p></text:list-item></text:list>"
        "<text:tracked-changes><text:changed-region><text:deletion>"
        "<text:p>Deleted text.</text:p></text:deletion></text:changed-region>"
        "</text:tracked-changes>"
        '<text:h text:outline-level="2">Rates</text:h>'
        "<table:table>"
        "<table:table-row><table:table-cell><text:p>Type</text:p></table:table-cell>"
        "<table:table-cell><text:p>Days</text:p></table:table-cell></table:table-row>"
        "<table:table-row><table:table-cell><text:p>Annual</text:p></table:table-cell>"
        "<table:table-cell><text:p>20</text:p></table:table-cell></table:table-row>"
        "</table:table>"
    )
    sections = parse_document_bytes("policy.odt", odt_bytes(body))

    assert [section.section for section in sections] == [
        "Preface before any heading.",
        "Leave policy",
        "Rates",
    ]
    # <text:s/> is a space, <text:s text:c="2"/> two.
    assert "Employees accrue twenty  days." in sections[1].text
    assert "Carry over five." in sections[1].text
    assert "Deleted text" not in " ".join(section.text for section in sections)
    assert "Type: Annual; Days: 20" in sections[2].text


def test_malformed_odt_counts_and_deep_nesting_are_read_safely() -> None:
    spaces = '<text:p>a<text:s text:c="x"/>b<text:s text:c="2000000000"/>c</text:p>'
    table = (
        "<table:table><table:table-row>"
        '<table:table-cell table:number-columns-repeated="many"><text:p>Only</text:p>'
        "</table:table-cell></table:table-row></table:table>"
    )
    deep_inline = "<text:p>" + "<text:span>" * 2000 + "deep inline" + "</text:span>" * 2000
    deep_inline += "</text:p>"
    deep_blocks = "<text:section>" * 2000 + "<text:p>deep block</text:p>"
    deep_blocks += "</text:section>" * 2000
    sections = parse_document_bytes(
        "crafted.odt", odt_bytes(spaces + table + deep_inline + deep_blocks)
    )
    text = " ".join(section.text for section in sections)
    # A bad count is one space; a two-billion one is capped, not gigabytes of spaces.
    assert "a b" in text and len(text) < 500
    assert "Only" in text and "deep inline" in text and "deep block" in text


def test_an_odt_declaring_a_dtd_is_refused() -> None:
    sneaky = odt_bytes("<text:p>x</text:p>", extra_members={"styles.xml": b"<!DOCTYPE x []><x/>"})
    with pytest.raises(DocumentParseError, match="DTD"):
        parse_document_bytes("sneaky.odt", sneaky)
    with pytest.raises(DocumentParseError):
        parse_document_bytes("broken.odt", b"not a zip")


def _parse(name: str, content: bytes, **settings: object) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings(**settings))


def test_a_spreadsheet_keeps_row_numbers_and_skips_padding() -> None:
    content = odf_bytes(
        "spreadsheet",
        '<table:table table:name="Team">'
        + ods_row("Name", "Role")
        + ods_row("Ada", "Lead")
        # A sheet's padding: a million empty rows, never written out.
        + ods_row(repeat=1_000_000)
        + ods_row("Lin", "Ops")
        + "</table:table>"
        + '<table:table table:name="Empty"></table:table>',
    )

    (section,) = _parse("team.ods", content)

    assert section.page == 1 and section.section == "Team · Rows 2-1000003"
    assert section.text == "Name: Ada; Role: Lead\nName: Lin; Role: Ops"
    assert section.line_rows == (2, 1000003)


def test_a_spreadsheet_past_the_cell_limit_is_refused() -> None:
    content = odf_bytes(
        "spreadsheet",
        '<table:table table:name="Big">' + ods_row("a", "b", repeat=50) + "</table:table>",
    )
    with pytest.raises(DocumentParseError, match="MAX_SPREADSHEET_CELLS"):
        _parse("big.ods", content, max_spreadsheet_cells=20)


def test_slides_are_pages_titled_by_their_title_frame() -> None:
    content = odf_bytes(
        "presentation",
        odp_slide("Plan", ["Ship it."]) + odp_slide(None, []) + odp_slide(None, ["Q&amp;A"]),
    )

    sections = _parse("deck.odp", content)

    assert [(s.page, s.section, s.text) for s in sections] == [
        (1, "Plan", "Plan\n\nShip it."),
        (3, "Slide 3", "Q&A"),
    ]
    with pytest.raises(EmptyDocumentError):
        _parse("blank.odp", odf_bytes("presentation", odp_slide(None, [])))


def test_a_doctype_in_an_open_document_is_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("content.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>')
    for name in ("x.ods", "x.odp"):
        with pytest.raises(DocumentParseError):
            _parse(name, buffer.getvalue())


def _sections(name: str, content: bytes) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings())


def test_slide_text_in_custom_shapes_and_groups_is_read() -> None:
    slide = (
        "<draw:page>"
        '<draw:frame presentation:class="title"><draw:text-box><text:p>Plan</text:p>'
        "</draw:text-box></draw:frame>"
        "<draw:custom-shape><text:p>Boxed step one</text:p></draw:custom-shape>"
        "<draw:g><draw:g><draw:frame><draw:text-box><text:p>Grouped step two</text:p>"
        "</draw:text-box></draw:frame></draw:g></draw:g>"
        "</draw:page>"
    )
    (section,) = _sections("deck.odp", odf_bytes("presentation", slide))
    assert section.section == "Plan"
    assert "Boxed step one" in section.text and "Grouped step two" in section.text


def _text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


_ODF = "urn:oasis:names:tc:opendocument:xmlns"


def _odt(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "content.xml",
            f'<office:document-content xmlns:office="{_ODF}:office:1.0" '
            f'xmlns:text="{_ODF}:text:1.0" xmlns:draw="{_ODF}:drawing:1.0"><office:body>'
            f"<office:text>{body}</office:text></office:body></office:document-content>",
        )
    return out.getvalue()


_NOTE = (
    '<text:note text:note-class="{kind}"><text:note-citation>1</text:note-citation>'
    "<text:note-body><text:p>{text}</text:p></text:note-body></text:note>"
)


def test_writer_notes_follow_their_paragraph() -> None:
    # The note's number and text were read into the line: "The fee is 401Excluding VAT.".
    note = _NOTE.format(kind="footnote", text="Excluding VAT.")
    end = _NOTE.format(kind="endnote", text="Annex.")
    content = _odt(
        f"<text:h>Fees{end}</text:h><text:p>The fee is 40{note} euros.</text:p>"
        "<text:p>Next.</text:p>"
    )
    (section,) = parse_document_bytes("a.odt", content)
    assert section.section == "Fees"
    assert section.text == (
        "Fees\nEndnote: Annex.\n\nThe fee is 40 euros.\nFootnote: Excluding VAT.\n\nNext."
    )


def test_writer_text_boxes_are_lines_of_their_own() -> None:
    lines = "<text:p>One</text:p><text:p>Two</text:p>"
    box = f"<draw:frame><draw:text-box>{lines}</draw:text-box></draw:frame>"
    assert _text("a.odt", _odt(f"<text:p>Before{box}after</text:p>")).split() == [
        "Before",
        "One",
        "Two",
        "after",
    ]


def _all(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


def _cell(text: str, attributes: str = "", inner: str = "") -> str:
    said = f"<text:p>{text}</text:p>" if text else ""
    return f"<table:table-cell {attributes}>{inner}{said}</table:table-cell>"


def _covered(columns: int = 1) -> str:
    return f'<table:covered-table-cell table:number-columns-repeated="{columns}"/>'


def _row(*cells: str, attributes: str = "") -> str:
    return f"<table:table-row {attributes}>{''.join(cells)}</table:table-row>"


DOWN_2 = 'table:number-rows-spanned="2"'


def _ods(*rows: str, columns: str = "") -> str:
    body = f'<table:table table:name="T">{columns}{"".join(rows)}</table:table>'
    content = odf_bytes("spreadsheet", body)
    return _all(parse_document_bytes("t.ods", content, make_test_settings()))


def test_a_comment_on_an_ods_cell_is_not_its_value() -> None:
    comment = "<office:annotation><text:p>ask finance before using</text:p></office:annotation>"
    assert (
        _ods(
            _row(_cell("Item"), _cell("Price", inner=comment)),
            _row(_cell("Bolt"), _cell("42")),
            _row(_cell("Nut"), _cell("7", inner=comment)),
        )
        == "Item: Bolt; Price: 42\nItem: Nut; Price: 7"
    )


def test_an_ods_cell_merged_down_gives_each_row_its_value() -> None:
    assert (
        _ods(
            ods_row("Region", "City", "Rate"),
            _row(_cell("North", DOWN_2), _cell("Oslo"), _cell("60")),
            _row(_covered(), _cell("Bergen"), _cell("55")),
            ods_row("South", "Rome", "50"),
            _row(_cell(""), _cell("Remote"), _cell("40")),
        )
        == "Region: North; City: Oslo; Rate: 60\nRegion: North; City: Bergen; Rate: 55\n"
        "Region: South; City: Rome; Rate: 50\nCity: Remote; Rate: 40"
    )


def test_a_merged_ods_cell_invents_no_rows() -> None:
    hidden = (
        '<table:table-column table:number-columns-repeated="2"/>'
        '<table:table-column table:visibility="collapse"/>'
    )
    three = 'table:number-rows-spanned="4"'
    rows = [
        ods_row("Region", "City", "Note"),
        _row(_cell("North", three), _cell("Oslo"), _cell("")),
        # Nothing of its own; then only what a hidden column holds.
        _row(_covered(), _cell(""), _cell("")),
        _row(_covered(), _cell(""), _cell("secret")),
        _row(_covered(), _cell("Bergen"), _cell("")),
    ]
    assert _ods(*rows, columns=hidden) == "Region: North; City: Oslo\nRegion: North; City: Bergen"


def test_hidden_ods_rows_keep_the_merge_and_the_columns_right() -> None:
    three = 'table:number-rows-spanned="3"'
    hidden = 'table:visibility="collapse"'
    # A hidden row inside the merge still uses up one of its rows.
    assert (
        _ods(
            ods_row("Region", "City"),
            _row(_cell("North", three), _cell("Oslo")),
            _row(_covered(), _cell("Hiddenby"), attributes=hidden),
            _row(_covered(), _cell("Bergen")),
            # Covered by a merge across, not by North's.
            _row(_cell("Total", 'table:number-columns-spanned="2"'), _covered(), _cell("9")),
        )
        == "Region: North; City: Oslo\nRegion: North; City: Bergen\nRegion: Total; col3: 9"
    )


def test_an_ods_merge_over_a_collapsed_run_of_rows_ends_where_it_says() -> None:
    # Rows 3-5 are written once with a repeat count: counted as one row, the merge was
    # still open at the row below, whose cell is covered by a merge across.
    four = 'table:number-rows-spanned="4"'
    text = _ods(
        ods_row("Kind", "Region", "City"),
        _row(_cell("a"), _cell("North", four), _cell("Oslo")),
        _row(_cell("b"), _covered(), _cell("Bergen"), attributes='table:number-rows-repeated="3"'),
        _row(_cell("Total", 'table:number-columns-spanned="2"'), _covered(), _cell("9")),
    )
    assert text.splitlines() == [
        "Kind: a; Region: North; City: Oslo",
        *["Kind: b; Region: North; City: Bergen"] * 3,
        "Kind: Total; City: 9",
    ]


MERGED_TABLE = "<table:table>{}{}{}</table:table>".format(
    ods_row("Region", "City"),
    _row(_cell("North", DOWN_2), _cell("Oslo")),
    _row(_covered(), _cell("Bergen")),
)


def test_odt_and_odp_tables_carry_a_merged_cell_down_too() -> None:
    merged = "| Region: North; City: Oslo\n| Region: North; City: Bergen"
    (document,) = parse_document_bytes("t.odt", odt_bytes(MERGED_TABLE))
    assert document.text.replace("\n\n", "\n") == merged
    slide = f"<draw:page><draw:frame>{MERGED_TABLE}</draw:frame></draw:page>"
    (presented,) = parse_document_bytes("t.odp", odf_bytes("presentation", slide))
    assert presented.text == merged


def test_a_hidden_merged_odt_cell_stays_hidden_in_the_rows_below() -> None:
    style = '<text:p text:display="none">secret</text:p>'
    table = "<table:table>{}{}{}</table:table>".format(
        ods_row("Region", "City"),
        _row(_cell("", DOWN_2, inner=style), _cell("Oslo")),
        _row(_covered(), _cell("Bergen")),
    )
    assert "secret" not in _all(parse_document_bytes("t.odt", odt_bytes(table)))


def test_odt_text_boxes_anchored_to_the_page_are_read() -> None:
    box = (
        '<draw:frame text:anchor-type="page"><draw:text-box><text:p>Refund limit: 40</text:p>'
        "<text:p>Ask Ada.</text:p></draw:text-box></draw:frame>"
    )
    shape = (
        '<draw:custom-shape text:anchor-type="page"><text:p>Closed in May.</text:p>'
        "</draw:custom-shape>"
    )
    picture = (
        '<draw:frame text:anchor-type="page"><draw:image/>'
        '<svg:title xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0">'
        "Company logo</svg:title></draw:frame>"
    )
    content = odf_bytes("text", f"{picture}<text:p>Body.</text:p>{box}{shape}")
    text = _all(parse_document_bytes("t.odt", content))
    assert text == "Body.\n\nRefund limit: 40\nAsk Ada.\n\nClosed in May."


def test_odt_numbered_paragraphs_are_read() -> None:
    body = (
        "<text:p>Rules.</text:p><text:numbered-paragraph><text:number>1.</text:number>"
        "<text:p>Lock the door.</text:p></text:numbered-paragraph>"
    )
    text = _all(parse_document_bytes("t.odt", odt_bytes(body)))
    assert text == "Rules.\n\nLock the door."


def test_zip_builders_here_make_readable_files() -> None:
    # Guards the hand-built samples above: a broken builder would "fail before" too.
    with zipfile.ZipFile(io.BytesIO(odt_bytes(MERGED_TABLE))) as archive:
        assert archive.testzip() is None

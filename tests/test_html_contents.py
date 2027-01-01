"""HTML and Markdown: merged cells, inline markup, code and headings keep their words."""

from __future__ import annotations

import pytest

from api.documents import DocumentSection, parse_document_bytes
from tests.factories import make_test_settings


def _parse(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def _text(name: str, content: bytes | str) -> str:
    return "\n\n".join(section.text for section in _parse(name, content))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pandas.tsv", "\tcity\tdays\n0\tBerlin\t28\n1\tParis\t25\n"),
        ("pandas.tsv", "\n \n\tcity\tdays\r\n0\tBerlin\t28\r\n1\tParis\t25\r\n"),
        ("pandas.csv", ",city,days\n0,Berlin,28\n1,Paris,25\n"),
    ],
)
def test_an_empty_first_header_keeps_the_columns_in_place(name: str, content: str) -> None:
    assert "col1: 0; city: Berlin; days: 28" in _text(name, content)


def test_merged_html_cells_keep_values_under_their_headers() -> None:
    table = """<table><caption>Leave <b>by office</b></caption>
    <tr><th>Region</th><th>City</th><th colspan="2">Days</th><th>Note</th></tr>
    <tr><td rowspan="2">Europe</td><td>Berlin</td><td>28</td><td>30</td><td>a</td></tr>
    <tr><td>Paris</td><td colspan="2">25</td><td>b</td></tr>
    <tr><td>Asia</td><td>Tokyo</td><td>20</td><td>22</td><td>c</td></tr></table>"""
    assert _text("t.html", table).split("\n\n") == [
        "Leave by office",
        "| Region: Europe; City: Berlin; Days: 28; Days: 30; Note: a\n"
        "| Region: Europe; City: Paris; Days: 25; Note: b\n"
        "| Region: Asia; City: Tokyo; Days: 20; Days: 22; Note: c",
    ]


@pytest.mark.parametrize("span", ["0", "-3", "x", "999999999"])
def test_a_senseless_span_is_survived(span: str) -> None:
    text = _text(
        "t.html", f'<table><tr><td colspan="{span}" rowspan="{span}">Leave</td></tr></table>'
    )
    assert text == "Leave"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("W<b>o</b>rd", "Word"),
        ("H<sub>2</sub>O, <i>very</i> cold.", "H2O, very cold."),
        ("See <a href='#'>the policy</a>.", "See the policy."),
        ("Hello <!-- -->World<!-- -->!", "Hello World!"),
        ("(<span>api</span>), <span>x</span>.", "(api), x."),
        # Apart in a browser, or spaced by a stylesheet: never run together.
        ("one<br>two", "one\n\ntwo"),
        ("<a>Home</a><a>About</a>", "Home About"),
        ("<b>New</b><i>Item</i>", "New Item"),
        ("<span>New</span>Item", "New Item"),
        ("<label>Name</label><input><label>City</label>", "Name City"),
        ("left<img src='x'>right", "left right"),
        ("28 days<sup>1</sup>", "28 days 1"),
        ("<button>Send</button>now", "Send now"),
        ("<h2>Leave</h2>Text", "Leave Text"),
    ],
)
def test_inline_markup_neither_splits_a_word_nor_joins_two(markup: str, expected: str) -> None:
    assert _text("p.html", f"<div>{markup}</div>") == expected


def test_highlighted_code_keeps_its_lines() -> None:
    code = "<pre><code><span>def</span> f():\n    <span>return</span> 1</code></pre>"
    assert _text("p.html", code) == "def f():\n    return 1"


def test_a_heading_and_a_cell_with_markup_keep_their_words_whole() -> None:
    page = "<h2>L<b>ea</b>ve</h2><table><tr><td>B<i>erl</i>in</td></tr></table>"
    (section,) = _parse("p.html", page)
    assert section.section == "Leave" and "\n\nBerlin" in section.text


def test_a_picture_inside_markdown_is_not_text() -> None:
    picture = "data:image/png;base64," + "iVBORw0KGgo" * 400 + "=="
    markdown = (
        f"# Leave\n\n![Chart][image1] ![Logo]({picture})\n\n28 days.\n\n[image1]: <{picture}>\n"
    )

    text = _text("doc.md", markdown)

    assert text == "# Leave\n\n![Chart][image1] ![Logo]()\n\n28 days."


def test_cells_merged_both_ways_do_not_grow_the_table_without_end() -> None:
    row = "<tr>" + "<td colspan=64 rowspan=64>x</td>" * 20 + "</tr>"
    sections = parse_document_bytes("a.html", f"<table>{row * 60}</table>".encode())
    # 466,000 characters without a limit on what is carried down, and 49 million for 3,000
    # rows; about 25,000 with it.
    assert sum(len(s.text) for s in sections) < 100_000

"""Web pages and emails that use tables to place things: headings, paragraphs and the real
tables inside them are read as such; a table of data stays one."""

from __future__ import annotations

from email.message import EmailMessage

import pytest

from api.chunking import HeuristicTokenCounter
from api.documents import chunk_sections, parse_document_bytes
from tests.factories import make_test_settings

HOURS = """<table><tr><th>Store</th><th>Opens</th></tr><tr><td>Oslo</td><td>9:00</td></tr>
<tr><td>Bergen</td><td>10:00</td></tr></table>"""

NEWSLETTER = f"""<html><body><table width="100%" role="presentation"><tr><td align="center">
<table width="600"><tr><td><img src="logo.png" alt=""></td></tr>
<tr><td><h1>Spring sale</h1>
<p>Our sale runs from 4 May to 18 May.</p><p>Tools are 20% off.</p></td></tr>
<tr><td><table><tr><td><h2>Mowers</h2><p>From 199 euros.</p></td><td>&nbsp;</td>
<td><h2>Trimmers</h2><p>From 49 euros.</p></td></tr></table></td></tr>
<tr><td>{HOURS}</td></tr><tr><td>Unsubscribe any time.</td></tr></table>
</td></tr></table></body></html>"""


def _sections(page: str) -> list[tuple[str, str]]:
    parsed = parse_document_bytes("page.html", page.encode())
    return [(section.section, section.text) for section in parsed]


def test_a_newsletter_keeps_its_headings_and_the_table_inside() -> None:
    assert _sections(NEWSLETTER) == [
        ("Spring sale", "Spring sale\n\nOur sale runs from 4 May to 18 May.\n\nTools are 20% off."),
        ("Mowers", "Mowers\n\nFrom 199 euros."),
        (
            "Trimmers",
            "Trimmers\n\nFrom 49 euros.\n\n| Store: Oslo; Opens: 9:00\n"
            "| Store: Bergen; Opens: 10:00\n\nUnsubscribe any time.",
        ),
    ]


def test_an_emails_layout_table_is_read_the_same() -> None:
    message = EmailMessage()
    message["Subject"] = "Sale"
    message.set_content(NEWSLETTER, subtype="html")
    labels = [each.section for each in parse_document_bytes("sale.eml", bytes(message))]
    assert labels == ["Sale", "Spring sale", "Mowers", "Trimmers"]


def test_an_order_email_keeps_each_item_with_its_price() -> None:
    def item(name: str, more: str, count: int, price: str) -> str:
        product = f"<table><tr><td><img src=a></td><td><p>{name}</p><p>{more}</p></td></tr></table>"
        return f"<tr><td>{product}</td><td>{count}</td><td>{price}</td></tr>"

    long = "A linen one, woven in Portugal and dyed by hand, to be washed at sixty degrees"
    page = f"""<table><tr><td><table><tr><td colspan="3"><h2>Your order 1042</h2></td></tr>
    <tr><td>Item</td><td>Qty</td><td>Price</td></tr>
    {item("Blue mug", "Size M", 2, "€24")}{item("Tea towel", long, 1, "€9")}
    <tr><td>Total</td><td></td><td>€33</td></tr></table></td></tr>
    <tr><td><h2>Delivery</h2>By post.</td></tr></table>"""
    assert _sections(page) == [
        (
            "Your order 1042",
            "Your order 1042\n\n| col1: Item; col2: Qty; col3: Price\n"
            "| col1: Blue mug Size M; col2: 2; col3: €24\n"
            f"| col1: Tea towel {long}; col2: 1; col3: €9\n| col1: Total; col3: €33",
        ),
        ("Delivery", "Delivery By post."),
    ]


def test_an_old_website_laid_out_in_a_table_is_read_as_a_page() -> None:
    page = """<table border=0><tr><td colspan=2><h1>Kayak Club</h1></td></tr>
    <tr><td><a href=1>Home</a><br><a href=2>Trips</a></td>
    <td><h2>Trips</h2>We paddle every Sunday.<br><br>Bring a towel.
    <h3>Prices</h3><table border=1><tr><td>Member</td><td>10</td></tr>
    <tr><td>Guest</td><td>15</td></tr></table></td></tr>
    <tr><td colspan=2>Copyright 2004</td></tr></table>"""
    assert _sections(page) == [
        ("Kayak Club", "Kayak Club\n\nHome\n\nTrips"),
        ("Trips", "Trips We paddle every Sunday.\n\nBring a towel."),
        (
            "Prices",
            "Prices\n\n| col1: Member; col2: 10\n| col1: Guest; col2: 15\n\nCopyright 2004",
        ),
    ]


LONG = "Twenty days of paid leave are granted every year.</p><p>Unused days carry over to March."
DATA_TABLES = {
    "a Word table with paragraphs in its cells": (
        f"""<table class=MsoNormalTable><tr><td><p class=MsoNormal><b>Topic</b><o:p></o:p></p></td>
        <td><p class=MsoNormal><b>Rule</b></p></td></tr>
        <tr><td><p>Leave</p></td><td><p>{LONG}</p></td></tr>
        <tr><td><p>Travel</p></td><td><p>Economy only.</p></td></tr></table>""",
        f"| col1: Topic; col2: Rule\n| col1: Leave; col2: {LONG.replace('</p><p>', ' ')}\n"
        "| col1: Travel; col2: Economy only.",
    ),
    "an infobox": (
        """<table class=infobox><tr><th colspan=2>Norway</th></tr>
        <tr><td colspan=2>Coat of arms</td></tr><tr><th>Capital</th><td>Oslo</td></tr>
        <tr><th>Languages</th><td><ul><li>Norwegian</li><li>Sami</li></ul></td></tr></table>""",
        "| Norway: Coat of arms\n| Norway: Capital; Norway: Oslo\n"
        "| Norway: Languages; Norway: Norwegian Sami",
    ),
    "a price list with headings for column names": (
        """<table><tr><td></td><td><h3>Basic</h3>€5</td><td><h3>Pro</h3>€9</td></tr>
        <tr><td>Users</td><td>5</td><td>10</td></tr></table>""",
        "| col2: Basic €5; col3: Pro €9\n| col1: Users; col2: 5; col3: 10",
    ),
    "a region with a heading, merged down": (
        """<table><tr><td rowspan=2><h3>Europe</h3></td><td>Berlin</td></tr>
        <tr><td>Paris</td></tr></table>""",
        "| col1: Europe; col2: Berlin\n| col1: Europe; col2: Paris",
    ),
    "a list of jobs with a heading in each": (
        "<table>"
        + "".join(
            f"<tr><td>{year}</td><td><h3>{job}</h3>{'Ran the billing service. ' * 5}</td></tr>"
            for year, job in ((2019, "Engineer"), (2015, "Analyst"))
        )
        + "</table>",
        "| col1: 2019; col2: Engineer " + ("Ran the billing service. " * 5).strip() + "\n"
        "| col1: 2015; col2: Analyst " + ("Ran the billing service. " * 5).strip(),
    ),
}


@pytest.mark.parametrize("name", DATA_TABLES)
def test_a_table_of_data_stays_a_table(name: str) -> None:
    page, expected = DATA_TABLES[name]
    assert [text for _, text in _sections(page)] == [expected]


def test_a_menu_merged_down_beside_a_page_keeps_the_pages_headings() -> None:
    text = "We paddle every Sunday at ten and are back by four, whatever the weather is like."
    page = f"""<table><tr><td rowspan=2>Home</td><td><h2>Trips</h2><p>{text}</p></td></tr>
    <tr><td><h2>Prices</h2><p>{text}</p></td></tr></table>"""
    assert [label for label, _ in _sections(page)] == ["Document", "Trips", "Prices"]


def test_a_heading_between_a_tables_rows_starts_a_section_under_the_same_columns() -> None:
    page = """<table><tr><th>Drink</th><th>Price</th></tr><tr><td colspan=2><h4>Hot</h4></td></tr>
    <tr><td>Tea</td><td>2</td></tr><tr><td colspan=2><h4>Cold</h4></td></tr>
    <tr><td>Cola</td><td>3</td></tr></table>"""
    assert _sections(page) == [
        ("Hot", "Hot\n\n| Drink: Tea; Price: 2"),
        ("Cold", "Cold\n\n| Drink: Cola; Price: 3"),
    ]


def test_tables_nested_past_any_real_page_are_read_whole() -> None:
    page = "<table><tr><td>" * 300 + "<h2>Deep</h2>Text" + "</td></tr></table>" * 300
    assert "Deep" in _sections(page)[0][1] and "Text" in _sections(page)[-1][1]


def test_a_row_with_sentences_in_its_cells_is_not_cut() -> None:
    rows = "".join(f"<tr><td>Rule {n} applies. Call first</td><td>{n}</td></tr>" for n in range(20))
    settings = make_test_settings(chunk_size_tokens=60, chunk_overlap_tokens=10)
    page = f"<table><tr><th>Rule</th><th>Days</th></tr>{rows}</table>"
    chunks = chunk_sections(
        parse_document_bytes("a.html", page.encode(), settings), settings, HeuristicTokenCounter()
    )
    lines = {line for chunk in chunks for line in chunk.text.split("\n")}
    assert lines == {f"| Rule: Rule {n} applies. Call first; Days: {n}" for n in range(20)}

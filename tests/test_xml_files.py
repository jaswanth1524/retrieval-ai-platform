"""XML: field names, attributes, records and encodings."""

from __future__ import annotations

from typing import Any

import pytest

from api.documents import parse_document_bytes
from api.parsers.common import DocumentSection
from tests.factories import make_test_settings


def _text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


@pytest.mark.parametrize("tail", ["</item>", "</item><unclosed>"])
def test_xml_elements_named_as_html_ones_are_read(tail: str) -> None:
    # Read as HTML, <style>, <script> and <template> were taken for code and dropped.
    source = (
        '<?xml version="1.0" encoding="UTF-8"?><item><name>Chair</name><style>Oak</style>'
        f"<template>T-100</template><script>Latin</script><note><![CDATA[a < b]]></note>{tail}"
    )
    read = _text("a.xml", source.encode()).split()
    assert [word for word in read if word in ("Chair", "Oak", "T-100", "Latin", "a", "<", "b")] == [
        "Chair",
        "Oak",
        "T-100",
        "Latin",
        "a",
        "<",
        "b",
    ]


def _all(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


_META = '<html><head><meta charset="{}"></head><body><p>{}</p></body></html>'


@pytest.mark.parametrize(
    ("label", "codec", "text"),
    [
        ("iso-8859-1", "cp1252", "The “2026” policy — it’s €80"),
        ("gb2312", "gb18030", "朱镕基 年假政策"),
        ("shift_jis", "cp932", "①有給休暇は二十日"),
        ("euc-kr", "cp949", "똠방각하 연차 휴가"),
        ("undefined", "utf-8", "Congé payé"),
    ],
)
def test_an_html_charset_is_read_as_browsers_read_its_label(
    label: str, codec: str, text: str
) -> None:
    page = _META.format(label, text).encode(codec)
    (section,) = parse_document_bytes("page.html", page)
    assert section.text == text


def test_xml_in_a_declared_encoding_is_read_in_it() -> None:
    said = "Отпуск 25 дней"
    declared = f'<?xml version="1.0" encoding="windows-1251"?><a><b>{said}</b></a>'
    assert _all(parse_document_bytes("a.xml", declared.encode("cp1251"))) == said
    # UTF-8 bytes under a stale declaration read as UTF-8, as they always have.
    assert _all(parse_document_bytes("a.xml", declared.encode())) == said
    unknown = declared.replace("windows-1251", "undefined").encode()
    assert _all(parse_document_bytes("a.xml", unknown)) == said


def _read(name: str, content: bytes, **settings: Any) -> list[tuple[str, str]]:
    sections = parse_document_bytes(name, content, make_test_settings(**settings))
    return [(section.section, section.text) for section in sections]


def _all_text(name: str, content: bytes, **settings: Any) -> str:
    return "\n".join(f"{label}\n{text}" for label, text in _read(name, content, **settings))


def test_an_invoice_keeps_its_field_names_and_attributes() -> None:
    xml = (
        b'<invoice xmlns="urn:x" no="A-17"><customer>Baker Ltd</customer>'
        b'<total currency="EUR">310.50</total><due>2026-03-01</due></invoice>'
    )
    assert _read("i.xml", xml) == [
        (
            "invoice",
            "invoice › no: A-17\ninvoice › customer: Baker Ltd\n"
            "invoice › total: 310.50 (currency: EUR)\ninvoice › due: 2026-03-01",
        )
    ]


def test_records_are_a_section_each() -> None:
    items = b"<item id='1'><name>Pen</name></item><item id='2'><name>Ink</name></item>"
    xml = b"<shop><list>" + items + b"</list></shop>"
    assert _read("p.xml", xml) == [
        (
            "shop › list › item [1]",
            "shop › list › item [1] › id: 1\nshop › list › item [1] › name: Pen",
        ),
        (
            "shop › list › item [2]",
            "shop › list › item [2] › id: 2\nshop › list › item [2] › name: Ink",
        ),
    ]


@pytest.mark.parametrize(
    "xml",
    [
        b"<doc><title>Leave</title><p>Twenty days</p><p>Ask first</p></doc>",  # paragraphs
        b"<doc><a>Book <b>early</b> please</a><c>x</c></doc>",  # text beside markup
        b"<doc><rule>Book fourteen days ahead.</rule><rule>Economy by default.</rule></doc>",
    ],
)
def test_running_text_in_xml_reads_as_before(xml: bytes) -> None:
    assert "›" not in _all_text("d.xml", xml)


def test_deeply_nested_xml_is_still_read() -> None:
    xml = b"<a>" * 500 + b"deep" + b"</a>" * 500
    assert _all_text("n.xml", xml).splitlines()[-1] == "deep"


def test_an_xml_file_of_one_element_is_read() -> None:
    sections = parse_document_bytes(
        "p.xml", b'<price currency="EUR">310.50</price>', make_test_settings()
    )
    assert "310.50" in sections[0].text

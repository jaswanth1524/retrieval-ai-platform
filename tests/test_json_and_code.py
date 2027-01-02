"""JSON, JSON Lines and source code."""

from __future__ import annotations

import json
from typing import Any

import pytest

from api.chunking import HeuristicTokenCounter
from api.documents import (
    DocumentParseError,
    EmptyDocumentError,
    chunk_sections,
    parse_document_bytes,
)
from tests.factories import make_test_settings


def test_json_is_one_section_per_top_level_key_with_one_fact_per_line() -> None:
    document = {
        "service": {"name": "billing", "owners": ["ada", "grace"], "limits": {"rps": 50}},
        "contacts": [{"team": "search", "lead": "lin"}],
        "debug": False,
        "empty": {},
    }
    sections = parse_document_bytes("config.json", json.dumps(document).encode())

    assert [section.section for section in sections] == ["service", "contacts", "debug"]
    assert sections[0].text.split("\n") == [
        "service › name: billing",
        "service › owners: ada, grace",
        "service › limits › rps: 50",
    ]
    assert sections[1].text.split("\n") == [
        "contacts [1] › team: search",
        "contacts [1] › lead: lin",
    ]
    assert sections[2].text == "debug: false"


def test_a_json_list_is_one_section_per_item_and_bad_json_is_named() -> None:
    sections = parse_document_bytes("rows.json", b'[{"a": 1}, {"a": 2}]')
    assert [section.section for section in sections] == ["Item 1", "Item 2"]
    with pytest.raises(DocumentParseError, match="not valid JSON"):
        parse_document_bytes("bad.json", b'{"a": ')
    with pytest.raises(EmptyDocumentError):
        parse_document_bytes("nothing.json", b"{}")


def test_deep_json_is_written_out_rather_than_walked_forever() -> None:
    nested: Any = "bottom"
    for _ in range(60):
        nested = {"k": nested}
    (section,) = parse_document_bytes("deep.json", json.dumps({"top": nested}).encode())
    assert "bottom" in section.text


def test_source_code_is_split_at_blank_lines_and_labelled_by_each_block() -> None:
    code = b"def add(a, b):\n    return a + b\n\n\ndef total(items):\n    return sum(items)\n"
    sections = parse_document_bytes("maths.py", code)
    assert [section.section for section in sections] == ["def add(a, b):", "def total(items):"]
    chunks = chunk_sections(sections, make_test_settings(), HeuristicTokenCounter())
    assert any("return sum(items)" in chunk.text for chunk in chunks)


def test_a_json_number_too_long_to_read_is_named() -> None:
    with pytest.raises(DocumentParseError, match="number too long"):
        parse_document_bytes("big.json", b'{"n": 1' + b"1" * 5000 + b"}")


def test_a_json_citation_quotes_the_one_fact() -> None:
    from api.citations import attach_spans, source_citations
    from api.reranking import RerankedChunk

    document = {"service": {"name": "billing", "owners": ["ada", "grace"], "rps_limit": 50}}
    settings = make_test_settings()
    (chunk,) = chunk_sections(
        parse_document_bytes("service.json", json.dumps(document).encode(), settings),
        settings,
        HeuristicTokenCounter(),
    )
    assert chunk.text.split("\n") == [
        "service › name: billing",
        "service › owners: ada, grace",
        "service › rps_limit: 50",
    ]
    ranked = RerankedChunk(
        point_id="p",
        filename="service.json",
        page=1,
        section=chunk.section,
        chunk_id="c",
        text=chunk.text,
        retrieval_score=0.1,
        rerank_score=0.9,
    )
    [cited] = attach_spans(
        "The billing service rps_limit is 50 [1].", source_citations([ranked]), [ranked]
    )
    assert [span.quote for span in cited.spans] == ["service › rps_limit: 50"]


@pytest.mark.parametrize("separator", ["\u2028", "\x85"])
def test_json_lines_may_hold_unicode_line_separators(separator: str) -> None:
    # Valid inside a JSON string; splitting on them refused the whole file.
    record = json.dumps({"note": f"one{separator}two"}, ensure_ascii=False)
    sections = parse_document_bytes("a.jsonl", f"{record}\n\n{record}\n".encode())
    assert [section.section for section in sections] == ["Record 1", "Record 2"]
    assert "one two" in sections[0].text

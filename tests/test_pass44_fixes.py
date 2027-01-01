"""Pass 44: what a read-through of pass 43 found (each test fails on the code before)."""

from __future__ import annotations

from api.extraction import ExtractionField, parse_extraction
from api.reranking import RerankedChunk

# ---- MCP extract_fields ------------------------------------------------------------------


# ---- Extraction replies -------------------------------------------------------------------


def test_a_brace_inside_a_line_value_is_not_read_as_the_json_reply() -> None:
    # Any {...} that parsed as JSON was taken as the whole reply: every field not found.
    passage = RerankedChunk("p1", "c.md", 1, "Terms", "c1", "Acme; total = {a: 1}", 1.0, 1.0)
    reply = 'vendor: Acme [1]\nformula: total = {"a": 1} [1]'
    values = parse_extraction(
        reply, [ExtractionField("vendor"), ExtractionField("formula")], [passage]
    )
    assert [(value.status, value.value) for value in values] == [
        ("found", "Acme"),
        ("found", 'total = {"a": 1}'),
    ]


def test_a_json_value_holding_a_wanted_name_is_not_read_as_the_json_reply() -> None:
    # The value's "vendor" key replaced the reply's own vendor line, and config was lost.
    passage = RerankedChunk("p1", "c.md", 1, "Terms", "c1", "Acme", 1.0, 1.0)
    fields = [ExtractionField("vendor"), ExtractionField("config")]
    values = parse_extraction('vendor: Acme [1]\nconfig: {"vendor": "x"} [1]', fields, [passage])
    assert [value.value for value in values] == ["Acme", '{"vendor": "x"}']
    # A whole reply in JSON, after a sentence or in a fence, still reads as one.
    reply = 'Here it is:\n```json\n{"vendor": "Acme [1]", "config": null}\n```'
    values = parse_extraction(reply, fields, [passage])
    assert [value.status for value in values] == ["found", "not_found"]

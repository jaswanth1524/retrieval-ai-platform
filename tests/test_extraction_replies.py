"""Reading a model's extraction reply: JSON, lists, tables and fields it left out."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from typing import Any

import pytest

from api.extraction import ExtractionField, extract_row, parse_extraction
from api.llm import ChatMessage, reset_finish_reason
from api.reranking import RerankedChunk
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.helpers.answers import passage_of


def _passage() -> RerankedChunk:
    return RerankedChunk(
        "p1",
        "c.md",
        1,
        "Terms",
        "c1",
        "The rate is .5% from 1 March and the vendor is Acme Inc.",
        1.0,
        1.0,
    )


@pytest.mark.parametrize(
    ("reply", "fields", "expected"),
    [
        ("rate: .5% [1]", ["rate"], [("found", ".5%")]),
        ("vendor: Acme Inc. [1]", ["vendor"], [("found", "Acme Inc.")]),
        ("vendor: Acme [1].", ["vendor"], [("found", "Acme")]),
        ("1. vendor: Acme [1]", ["vendor"], [("found", "Acme")]),
        ("`vendor`: Acme [1]", ["vendor"], [("found", "Acme")]),
        ("Start date: 1 March [1]", ["start_date"], [("found", "1 March")]),
        (
            '{"vendor": "Acme [1]", "end": null}',
            ["vendor", "end"],
            [("found", "Acme"), ("not_found", None)],
        ),
        ('{"vendor": {"value": "Acme", "source": 1}}', ["vendor"], [("found", "Acme")]),
        ('Here:\n```json\n{"vendor": "Acme [1]"}\n```', ["vendor"], [("found", "Acme")]),
        ("vendor: NOT FOUND in the sources [1]", ["vendor"], [("not_found", None)]),
        ("vendor: item not found in stock [1]", ["vendor"], [("found", "item not found in stock")]),
    ],
)
def test_replies_are_read_as_models_write_them(
    reply: str, fields: list[str], expected: list[tuple[str, str | None]]
) -> None:
    values = parse_extraction(reply, [ExtractionField(name) for name in fields], [_passage()])
    assert [(value.status, value.value) for value in values] == expected


class _CutGenerator:
    def __init__(self) -> None:
        self.max_tokens = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.max_tokens = int(settings.llm_max_tokens)
        reset_finish_reason("length")
        return "f0: Acme [1]"

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        raise NotImplementedError


def test_a_long_field_list_gets_room_and_a_cut_reply_is_flagged() -> None:
    fields = [ExtractionField(f"f{n}") for n in range(20)]
    generator = _CutGenerator()
    row = extract_row("c.md", fields, [_passage()], generator, make_test_settings())
    assert generator.max_tokens >= 20 * 40
    assert row.truncated
    assert [value.status for value in row.values][:2] == ["found", "not_found"]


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


def _chunk(number: int, text: str, expanded: str | None = None) -> RerankedChunk:
    return RerankedChunk(
        point_id=f"p{number}",
        filename="c.md",
        page=1,
        section="Terms",
        chunk_id=f"c{number}",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
        expanded_text=expanded,
    )


@pytest.mark.parametrize(
    "reply",
    ["parties:\n- Acme [1].\n- Beta [2].", "parties:\n- **Acme** [1]\n- **Beta** [2]"],
)
def test_a_list_values_items_lose_their_own_marks(reply: str) -> None:
    # Joined first and cleaned after, they read "Acme., Beta" and "Acme**, **Beta".
    passages = [_chunk(1, "Acme"), _chunk(2, "Beta")]
    (value,) = parse_extraction(reply, [ExtractionField("parties", "")], passages)
    assert (value.status, value.value) == ("found", "Acme, Beta")
    assert [source.source_number for source in value.sources] == [1, 2]


def test_a_field_named_again_with_its_value_is_read() -> None:
    fields = [ExtractionField("total", ""), ExtractionField("vendor", "")]
    reply = "- total:\n- vendor:\n\ntotal: 40 euros [1]\nvendor: Acme [1]\nvendor: Beta [1]"
    values = parse_extraction(reply, fields, [_chunk(1, "Acme, 40 euros")])
    # The first value given still wins over a later one.
    assert [value.value for value in values] == ["40 euros", "Acme"]


LISTED = [ExtractionField("parties"), ExtractionField("total")]


PASSAGES = [_chunk(1, "Acme signs."), _chunk(2, "Beta signs. The total is 5.")]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("parties:\n- Acme [1]\n- Beta [2]\ntotal: 5 [2]", "Acme, Beta"),
        ("**Parties:**\n\n1. Acme [1]\n2. Beta [2]\n**Total:** 5 [2]", "Acme, Beta"),
        ("- parties:\n  - Buyer: Acme [1]\n  - Seller: Beta [2]\n- total: 5 [2]", None),
        ("parties:\nAcme and Beta [1, 2]\ntotal: 5 [2]", "Acme and Beta"),
    ],
)
def test_a_value_written_as_a_list_is_read(reply: str, expected: str | None) -> None:
    parties, total = parse_extraction(reply, LISTED, PASSAGES)
    assert parties.status == "found"
    assert parties.value == (expected or "Buyer: Acme, Seller: Beta")
    assert [source.chunk_id for source in parties.sources] == ["c1", "c2"]
    assert (total.status, total.value) == ("found", "5")


def test_what_follows_a_list_is_not_part_of_it() -> None:
    note = "parties:\n- Acme [1]\nNote: see clause 4 [2]\n- and this [2]"
    parties, total = parse_extraction(note, LISTED, PASSAGES)
    assert parties.value == "Acme" and total.status == "not_found"
    for empty in ("parties:\n- NOT FOUND", "parties:\nI hope this helps.", "parties:"):
        assert parse_extraction(empty, LISTED, PASSAGES)[0].status == "not_found"


def _extracted(reply: str) -> list[tuple[str, str | None]]:
    passages = [
        passage_of("The supplier is Acme Ltd. The total is 40 euros."),
        dataclasses.replace(passage_of("The start date is 1 May 2026."), chunk_id="c2"),
    ]
    fields = [ExtractionField(name) for name in ("Supplier", "Total", "Start date")]
    return [(each.status, each.value) for each in parse_extraction(reply, fields, passages)]


ALL_FOUND = [("found", "Acme Ltd"), ("found", "40 euros"), ("found", "1 May 2026")]


@pytest.mark.parametrize("cited", ['"[1]"', '"1"', '["1"]', '"Source 1"', "1", "[1]"])
@pytest.mark.parametrize("key", ["source", "sources", "citation", "citations"])
def test_a_json_reply_may_name_its_source_in_any_way(key: str, cited: str) -> None:
    """Only a bare number counted: the value was marked as backed by nothing."""

    reply = {
        name: {"value": said, key: json.loads(cited)}
        for name, said in (("Supplier", "Acme Ltd"), ("Total", "40 euros"))
    }
    assert _extracted(json.dumps(reply))[:2] == ALL_FOUND[:2]


@pytest.mark.parametrize(
    "reply",
    [
        "| Field | Value |\n|---|---|\n| Supplier | Acme Ltd [1] |\n| **Total** | 40 euros [1] |\n"
        "| Start date | 1 May 2026 [2] |",
        "| Field | Value | Source |\n|:--|:--|--|\n| Supplier | Acme Ltd | [1] |\n"
        "| Total | 40 euros | [1] |\n| Start date | 1 May 2026 | [2] |",
        '[{"field": "Supplier", "value": "Acme Ltd", "source": 1}, {"field": "Total", "value": '
        '"40 euros", "source": 1}, {"name": "start_date", "value": "1 May 2026", "source": 2}]',
        '{"fields": [{"field": "Supplier", "value": "Acme Ltd", "source": 1}, {"field": "Total", '
        '"value": "40 euros", "source": 1}, {"field": "Start date", "value": "1 May 2026 [2]"}]}',
    ],
)
def test_a_table_or_a_list_of_fields_is_read(reply: str) -> None:
    """Every field read as "not found"."""

    assert _extracted(reply) == ALL_FOUND


@pytest.mark.parametrize(
    "said",
    ["N/A", "n/a.", "None", "Not specified", "not mentioned", "Unknown", "-", "Not stated [1]"],
)
def test_a_field_said_to_be_missing_is_not_a_value(said: str) -> None:
    """The table showed "N/A" as what the document says, with no source."""

    assert _extracted(f"Supplier: {said}")[0] == ("not_found", None)


def test_none_with_its_source_is_a_value() -> None:
    assert _extracted("Supplier: None [1]")[0] == ("found", "None")
    assert _extracted("Supplier: Unknown Pleasures Ltd [1]")[0][0] == "found"


def test_the_comma_between_two_citations_is_no_part_of_the_value() -> None:
    assert _extracted("Total: 40 euros [1], [2]")[1] == ("found", "40 euros")
    # 50 is in no passage.
    assert _extracted("Total: 40, or 50 [1]")[1] == ("not_in_source", "40, or 50")


@pytest.mark.parametrize(
    "reply",
    [
        "| Supplier | Total | Start date |\n|---|---|---|\n"
        "| Acme Ltd [1] | 40 euros [1] | 1 May 2026 [2] |",
        "| Document | Supplier | Total | Start date |\n|---|---|---|---|\n"
        "| a.md | Acme Ltd [1] | 40 euros [1] | 1 May 2026 [2] |",
        "| Field | Value | Source |\n|---|---|---|\n| Supplier | Acme Ltd | 1 |\n"
        "| Total | 40 euros | 1 |\n| Start date | 1 May 2026 | Source 2 |",
        "| Supplier | Acme Ltd [1] |\n|---|---|\n| Total | 40 euros [1] |\n"
        "| Start date | 1 May 2026 [2] |",
    ],
)
def test_a_table_is_read_whichever_way_it_lies(reply: str) -> None:
    """With the fields as columns, Supplier was "Total Start date"."""

    assert _extracted(reply) == ALL_FOUND


def test_not_available_with_its_source_is_a_value() -> None:
    """ "Parking: not available" can be what the document says."""

    for said in ("Not available", "Not applicable", "Not provided"):
        assert _extracted(f"Supplier: {said} [1]")[0] == ("found", said)
        assert _extracted(f"Supplier: {said}")[0] == ("not_found", None)
    assert _extracted("Supplier: Not specified [1]")[0] == ("not_found", None)

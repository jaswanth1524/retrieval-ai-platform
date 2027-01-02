"""Extraction: a value its source doesn't state is marked, and what was already read is
kept when a model call, or the client following the job, fails."""

from __future__ import annotations

import argparse
import io
from collections.abc import Sequence
from typing import Any

import pytest

from api.extraction import ExtractionField, parse_extraction, read_row
from api.reranking import RerankedChunk
from cli import mcp_server
from cli.client import DocragError
from cli.document_commands import cmd_extract
from tests.factories import make_test_settings


def _chunk(number: int, text: str) -> RerankedChunk:
    return RerankedChunk(
        point_id=f"p{number}",
        chunk_id=f"c{number}",
        filename="lease.md",
        page=number,
        section="Terms",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("4,200 EUR [1]", "not_in_source"),
        ("4,500 EUR [1]", "found"),
        ("EUR 4500 [1]", "found"),
        ("1 May 2026 [3]", "not_in_source"),
        ("2026-03-01 [3]", "found"),
        ("Acme Ltd [1]", "found"),
        ("4,500 EUR [3]", "not_in_source"),  # stated, but not where it says
        ("4,500 EUR [2]", "found"),  # a line that runs over to the next passage
    ],
)
def test_a_figure_its_source_does_not_state_is_marked(value: str, status: str) -> None:
    passages = [
        _chunk(1, "The rent is 4,500 EUR a month."),
        _chunk(2, "The tenant keeps the garden."),
        _chunk(3, "It starts 1 March 2026."),
    ]
    (read,) = parse_extraction(f"rent: {value}", [ExtractionField("rent")], passages)
    assert read.status == status
    assert read.value and read.sources


class _Generator:
    """Fails each call whose number is in ``failing``."""

    def __init__(self, failing: set[int]) -> None:
        self.failing = failing
        self.calls = 0

    def complete(self, messages: Sequence[Any], settings: Any) -> str:
        self.calls += 1
        if self.calls in self.failing:
            raise RuntimeError("model gone")
        return "one: alpha [1]\ntwo: beta [1]"


def _read(generator: _Generator) -> Any:
    whole = [_chunk(n, f"passage {n} alpha beta " + "x" * 300) for n in range(1, 9)]
    # Each field's best passages fill a prompt of their own: two groups, two calls.
    return read_row(
        "lease.md",
        whole,
        450,
        [ExtractionField("one"), ExtractionField("two")],
        lambda query: [whole[0]] if "one" in query else [whole[7]],
        generator,  # type: ignore[arg-type]
        make_test_settings(llm_provider="openai", openai_api_key="k"),
        lambda: False,
    )


def test_one_failed_call_is_asked_again() -> None:
    row = _read(_Generator({1}))
    assert [value.status for value in row.values] == ["found", "found"]
    assert row.incomplete is None


def test_a_call_that_keeps_failing_costs_only_its_own_fields() -> None:
    row = _read(_Generator({2, 3}))
    assert [(value.field, value.status) for value in row.values] == [
        ("one", "found"),
        ("two", "not_read"),
    ]
    assert row.incomplete and "two" in row.incomplete


def test_a_document_no_call_could_read_is_an_error_as_before() -> None:
    generator = _Generator(set(range(1, 20)))
    with pytest.raises(RuntimeError):
        _read(generator)
    assert generator.calls == 3  # the second group isn't asked twice of a model that is down


ROW = {
    "filename": "a.md",
    "values": [{"field": "v", "status": "found", "value": "7", "sources": [{"page": 2}]}],
}


class _JobClient:
    def __init__(self, error: BaseException) -> None:
        self.replies: list[Any] = [
            {"state": "running", "fields": ["v"], "done": 1, "total": 2, "rows": [ROW]},
            error,
        ]
        self.cancelled = 0

    def start_extraction(self, fields: Any, filenames: Any) -> dict[str, Any]:
        return {"extraction_id": "x1"}

    def extraction(self, extraction_id: str) -> dict[str, Any]:
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return dict(reply)

    def cancel_extraction(self, extraction_id: str) -> dict[str, Any]:
        self.cancelled += 1
        raise DocragError("gone")


@pytest.mark.parametrize(
    ("error", "code"), [(KeyboardInterrupt(), 130), (DocragError("no", status_code=403), 1)]
)
def test_the_cli_writes_the_rows_already_read(
    error: BaseException, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _JobClient(error)
    out = io.StringIO()
    args = argparse.Namespace(field=["v"], doc=["a.md", "b.md"], format="csv", poll=0.0)
    assert cmd_extract(client, args, out) == code  # type: ignore[arg-type]
    assert "a.md,7,p. 2" in out.getvalue()
    assert client.cancelled == 1
    assert "1 of 2" in capsys.readouterr().err


def test_the_mcp_tool_returns_the_rows_already_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "_EXTRACT_POLL_SECONDS", 0.0)
    client = _JobClient(DocragError("no", status_code=403))
    text = mcp_server._run_extraction(
        client,  # type: ignore[arg-type]
        [{"name": "v", "description": ""}],
        ["a.md", "b.md"],
        lambda: False,
    )
    assert "| a.md | 7 (p. 2) |" in text
    assert "stopped" in text.lower() and "no" in text


def test_the_tables_say_what_was_not_read_or_not_stated() -> None:
    row = {
        "filename": "a.md",
        "incomplete": "not read: two (model gone)",
        "values": [
            {"field": "one", "status": "not_in_source", "value": "4,200", "sources": [{"page": 3}]},
            {"field": "two", "status": "not_read"},
        ],
    }
    text = mcp_server.format_extraction({"state": "done", "fields": ["one", "two"], "rows": [row]})
    assert "4,200 (p. 3 doesn't state it)" in text
    assert "not read: two (model gone)" in text

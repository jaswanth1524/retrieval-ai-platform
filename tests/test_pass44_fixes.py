"""Pass 44: what a read-through of pass 43 found (each test fails on the code before)."""

from __future__ import annotations

from typing import Any

import pytest

from api.extraction import ExtractionField, parse_extraction
from api.reranking import RerankedChunk
from cli import mcp_server
from cli.client import DocragError

# ---- MCP extract_fields ------------------------------------------------------------------


class _ExtractionClient:
    """Starts a job, then answers polls from ``polls`` (a dict, or an error to raise)."""

    def __init__(self, polls: list[Any]) -> None:
        self.polls = polls
        self.cancelled = 0

    def start_extraction(self, fields: Any, filenames: Any) -> dict[str, Any]:
        return {"extraction_id": "x1"}

    def extraction(self, extraction_id: str) -> dict[str, Any]:
        reply = self.polls.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return dict(reply)

    def cancel_extraction(self, extraction_id: str) -> dict[str, Any]:
        self.cancelled += 1
        return {"state": "cancelled", "fields": [], "rows": []}


@pytest.fixture(autouse=True)
def _no_poll_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "_EXTRACT_POLL_SECONDS", 0.0)


def _run(client: _ExtractionClient) -> str:
    return mcp_server._run_extraction(
        client,  # type: ignore[arg-type]
        [{"name": "vendor", "description": ""}],
        ["a.md"],
        lambda: False,
    )


def test_a_failed_poll_stops_the_job_instead_of_leaving_it_running() -> None:
    # A refused poll used to end the tool with the job still spending a model call per
    # document on the server, nobody reading it.
    client = _ExtractionClient([DocragError("Forbidden", status_code=403)])
    with pytest.raises(DocragError):
        _run(client)
    assert client.cancelled == 1


def test_a_busy_server_is_polled_again_before_giving_up() -> None:
    done = {"state": "done", "fields": ["vendor"], "rows": [], "done": 1, "total": 1}
    client = _ExtractionClient([DocragError("busy", status_code=503), DocragError("gone"), done])
    assert _run(client).startswith("Extraction done")
    assert client.cancelled == 0

    busy = [DocragError("busy", status_code=503)] * mcp_server._EXTRACT_POLL_ATTEMPTS
    client = _ExtractionClient(list(busy))
    with pytest.raises(DocragError):
        _run(client)
    assert client.cancelled == 1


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

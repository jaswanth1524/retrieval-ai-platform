"""``docrag calculate``, over the server's own route."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from cli.client import StreamResult
from cli.mcp_server import format_answer
from tests.test_cli import mock_client, run

RESULT = {
    "value": "1,300",
    "rows_used": 2,
    "rows_skipped": 1,
    "total_rows": 1,
    "rows": "2, 4",
    "groups": [{"group": "Jan", "value": "1,200.5", "rows_used": 1}],
    "held_by": [],
    "notes": ["1 hidden row(s) left out."],
}


def test_a_calculation_is_asked_for_and_shown(capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=RESULT)

    code, out = run(
        mock_client(handler),
        *("calculate", "sales.csv", "sum", "Q1", "--by", "Month"),
        *("--where", "Region = North", "--where", "Q1>=99.5", "--where", "Note~a=b"),
    )
    assert code == 0
    ((path, body),) = asked
    assert path == "/documents/sales.csv/calculate"
    assert body == {
        "operation": "sum",
        "column": "Q1",
        "group_by": "Month",
        "filters": [
            {"column": "Region", "test": "equals", "value": "North"},
            {"column": "Q1", "test": "greater_or_equal", "value": "99.5"},
            {"column": "Note", "test": "contains", "value": "a=b"},
        ],
    }
    assert out.splitlines() == [
        "Jan: 1,200.5",
        "All together: 1,300",
        "from 2 row(s) (2, 4); 1 without a number skipped; 1 total row(s) left out",
        "note: 1 hidden row(s) left out.",
    ]
    for bad in (("sum",), ("count", "--where", "Region")):
        assert run(mock_client(handler), "calculate", "sales.csv", *bad)[0] == 2
    assert len(asked) == 1 and "COLUMN=VALUE" in capsys.readouterr().err


def _asked(*args: str, result: dict[str, object] | None = None) -> tuple[dict[str, object], str]:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={**RESULT, "notes": [], **(result or {})})

    code, out = run(mock_client(handler), "calculate", "s.csv", *args)
    assert code == 0
    return bodies[0], out


def test_places_shares_and_differences_are_asked_for() -> None:
    body, _ = _asked("max", "Q1", "--top", "3", "--nth")
    assert body == {"operation": "max", "column": "Q1", "filters": [], "top": 3, "nth": True}
    open_ = {"column": "Status", "test": "equals", "value": "Open"}
    west = {"column": "Region", "test": "equals", "value": "West"}
    body, _ = _asked("count", "--where", "Status=Open", "--share")
    assert body == {"operation": "count", "filters": [open_], "share_of": []}
    body, _ = _asked("count", "--where", "Status=Open", "--of", "Region=West")
    assert body["filters"] == [west, open_] and body["share_of"] == [west]
    body, _ = _asked("sum", "Q1", "--by", "Region", "--difference", "East", "West")
    assert body["difference"] == ["East", "West"]


def test_places_shares_and_differences_are_shown() -> None:
    groups = [
        {"group": "East", "value": "1,000", "rows_used": 1},
        {"group": "West", "value": "300", "rows_used": 1},
    ]
    query = {"operation": "sum", "difference": ["East", "West"]}
    _, out = _asked("sum", "Q1", result={"query": query, "groups": groups, "value": "700"})
    assert out.splitlines()[:3] == ["East: 1,000", "West: 300", "Difference: 700"]
    top = {"operation": "sum", "top": 2}
    _, out = _asked("sum", "Q1", result={"query": top, "groups": groups, "tied": 1})
    assert out.splitlines()[2:4] == ["Together: 1,300", "1 more with the same value as the last"]
    averages = {"operation": "average", "top": 2}
    _, out = _asked("average", "Q1", result={"query": averages, "groups": groups})
    assert "ogether" not in out
    share = [{"group": "East", "value": "77%", "amount": "1,000", "rows_used": 1}]
    _, out = _asked("sum", "Q1", result={"query": {"share_of": []}, "groups": share})
    assert out.startswith("East: 77% (1,000)")


def test_options_that_need_another_say_so(capsys: pytest.CaptureFixture[str]) -> None:
    client = mock_client(lambda _: httpx.Response(500))
    for args, said in (
        (("max", "Q1", "--nth"), "--nth needs --top or --bottom"),
        (("sum", "Q1", "--difference", "A", "B"), "--difference needs --by"),
        (("sum", "Q1", "--per", "month"), "--per month needs --by"),
    ):
        assert run(client, "calculate", "s.csv", *args)[0] == 2
        assert said in capsys.readouterr().err


def test_the_word_list_is_listed_without_saying_so(tmp_path: Path) -> None:
    entries = {"workspace": "default", "entries": [{"term": "PTO", "meaning": "annual leave"}]}
    code, out = run(mock_client(lambda _: httpx.Response(200, json=entries)), "glossary")
    assert code == 0 and "annual leave" in out


def test_an_agent_is_told_a_figure_was_calculated() -> None:
    """The rows quoted under the source don't hold it."""

    source = {"source_number": 1, "filename": "s.csv", "page": 1, "section": "Rows 2-9"}
    calculation = {"text": 'The sum of "Q1" is 1,300.', "rows_used": 40}
    done = {"answer": "1,300 [1].", "sources": [{**source, "calculation": calculation}]}
    assert '    Calculated: The sum of "Q1" is 1,300.' in format_answer(StreamResult(done, []))

"""Pass 49: ``docrag calculate``, over the server's own route."""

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

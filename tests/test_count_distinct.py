"""How many different values a column holds: ``count_distinct``, never the number of rows."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, cast

import pytest

from api.calculation import TableFilter, TableQuery
from api.question_calculations import SYSTEM_PROMPT, plan_calculation
from api.table_query import (
    TableQueryError,
    TableResult,
    calculate,
    describe_result,
    describe_tables,
)
from tests.factories import make_test_settings

ORDERS = (
    "Order,Customer,Country,Units,Day\n"
    "1,Acme,Norway,5,2026-01-03\n"
    "2,ACME ,Norway,2,2026-01-09\n"
    "3,Birch\u2011Lee,Chile,1,2026-02-03\n"
    "4,Birch-Lee,Chile,9,2026-02-04\n"
    "5,Cole  &  Co,Norway,4,2026-02-05\n"
    "6,Cole & Co,Chile,3,2026-03-01\n"
    "7,,Chile,3,2026-03-02\n"
    "Total,,,27,\n"
)


def _run(text: str = ORDERS, column: str | None = "Customer", **rest: Any) -> TableResult:
    query = TableQuery("count_distinct", column, **rest)
    return calculate(query, "orders.csv", text.encode(), make_test_settings())


def test_values_are_one_however_they_are_written() -> None:
    found = _run()
    assert (found.value, found.rows_used, found.rows_skipped, found.total_rows) == ("3", 6, 1, 1)
    said = describe_result(found)
    assert said.startswith('The number of different values in "Customer" is 3.')
    assert "6 rows used, 1 without a value skipped; 1 total row left out" in said


def test_the_total_rows_own_word_is_no_value() -> None:
    assert _run("Region,V\nNorth,5\nSouth,7\nNorth,2\nTotal,14\n", "Region").value == "2"


def test_each_group_has_its_own_number() -> None:
    found = _run(group_by="Country")
    assert [(g.group, g.value, g.rows_used) for g in found.groups] == [
        ("Norway", "2", 3),
        ("Chile", "2", 3),
    ]
    assert found.value == "3"
    said = describe_result(found)
    # Two and two aren't four customers.
    assert "grand total" not in said and "3 different values over all rows" in said
    by_month = _run(group_by="Day", group_by_period="month")
    assert [(g.group, g.value) for g in by_month.groups] == [
        ("2026-02", "2"),
        ("2026-01", "1"),
        ("2026-03", "1"),
    ]


def test_conditions_and_dates_and_numbers_count_too() -> None:
    norway = (TableFilter("Country", "equals", "Norway"),)
    assert _run(filters=norway).value == "2"
    assert _run(column="Units").value == "6"
    assert _run(filters=(TableFilter("Country", "equals", "Peru"),)).value == "0"
    with pytest.raises(TableQueryError, match="Name the column"):
        _run(column=None)


class Planner:
    def __init__(self, **reply: Any) -> None:
        self.reply = {
            "calculate": True,
            "sheet": None,
            "operation": "count",
            "column": None,
            "filters": [],
            "group_by": None,
        } | reply
        self.system = ""

    def complete(self, messages: Any, settings: Any) -> str:
        self.system = messages[0]["content"]
        return json.dumps(self.reply)


def _plan(question: str, **reply: Any) -> tuple[Any, ...] | None:
    settings = make_test_settings()
    sheets = describe_tables("orders.csv", ORDERS.encode(), settings)
    query = plan_calculation(question, "orders.csv", sheets, cast(Any, Planner(**reply)), settings)
    return None if query is None else (query.operation, query.column, query.group_by)


DISTINCT = ("count_distinct", "Customer", None)


@pytest.mark.parametrize(
    ("question", "reply", "expected"),
    [
        # A request without its column is none.
        ("How many different customers ordered?", {"operation": "count_distinct"}, None),
        (
            "How many different customers ordered?",
            {"operation": "count_distinct", "column": "Customer"},
            DISTINCT,
        ),
        # A count of rows is another figure.
        ("How many different customers ordered?", {}, DISTINCT),
        ("How many different customers ordered?", {"column": "Customer"}, DISTINCT),
        ("How many unique customers are there?", {"group_by": "Customer"}, DISTINCT),
        ("What is the number of distinct customers?", {"column": "Order"}, DISTINCT),
        (
            "How many different customers ordered?",
            {"operation": "sum", "column": "Units"},
            DISTINCT,
        ),
        ("How many different countries do we ship to?", {}, ("count_distinct", "Country", None)),
        (
            "How many different customers did we have per country?",
            {"group_by": "Country"},
            ("count_distinct", "Customer", "Country"),
        ),
        ("Wie viele verschiedene Customer gibt es?", {}, DISTINCT),
        # Nothing says which column they are in.
        ("How many different suppliers do we have?", {}, None),
        # Nobody asked for different ones.
        ("How many orders are there?", {"operation": "count_distinct", "column": "Order"}, None),
        ("How many orders are there?", {}, ("count", None, None)),
        ("How many orders came from different customers?", {}, ("count", None, None)),
    ],
)
def test_a_question_about_different_values_is_never_a_count_of_rows(
    question: str, reply: dict[str, Any], expected: tuple[Any, ...] | None
) -> None:
    assert _plan(question, **reply) == expected


@pytest.mark.parametrize(
    ("question", "column", "expected"),
    [
        # llama3.1:8b over a sheet without customers: "160 different customers", its orders.
        ("How many different suppliers ordered in 2026?", "Order", None),
        ("How many different suppliers order pumps?", "Order", None),
        # The column the question names, not the one the model took.
        ("How many different customers ordered?", "Order", "Customer"),
        ("How many different customers order pumps?", "Order", "Customer"),
        ("How many different customer names are there?", "Customer", "Customer"),
        ("How many different loyal customers are there?", "Customer", "Customer"),
        ("How many different kinds of units are there?", "Units", "Units"),
        ("Wie viele verschiedene Customers gibt es?", "Customer", "Customer"),
    ],
)
def test_the_column_counted_is_the_one_the_question_names(
    question: str, column: str, expected: str | None
) -> None:
    found = _plan(question, operation="count_distinct", column=column)
    assert found == (None if expected is None else ("count_distinct", expected, None))


def test_only_a_question_about_different_values_brings_the_rule() -> None:
    settings = make_test_settings()
    sheets = describe_tables("orders.csv", ORDERS.encode(), settings)
    for question, told in (
        ("How many orders are there?", False),
        ("How many different customers are there?", True),
    ):
        planner = Planner()
        plan_calculation(question, "orders.csv", sheets, cast(Any, planner), settings)
        assert planner.system.startswith(SYSTEM_PROMPT)
        assert ('"count_distinct"' in planner.system) is told


def test_the_command_line_and_the_route_take_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cli.__main__ import build_parser
    from cli.document_commands import cmd_calculate
    from tests.routes_http.support import upload_and_wait
    from tests.test_pass49_question_calculations import PlanningGenerator, _asking

    with _asking(tmp_path, PlanningGenerator()) as client:
        assert upload_and_wait(client, "orders.csv", ORDERS.encode())["state"] == "done"

        class Server:
            def calculate(self, name: str, query: dict[str, Any]) -> dict[str, Any]:
                return dict(client.post(f"/documents/{name}/calculate", json=query).json())

        args = build_parser().parse_args(
            ["calculate", "orders.csv", "count_distinct", "Customer", "--by", "Country"]
        )
        out = io.StringIO()
        assert cmd_calculate(cast(Any, Server()), args, out) == 0
    assert out.getvalue().splitlines()[:3] == ["Norway: 2", "Chile: 2", "All together: 3"]
    assert "; 1 without a value skipped; 1 total row(s) left out" in out.getvalue()

"""Medians, and one result per month, quarter or year, over a spreadsheet."""

from __future__ import annotations

import datetime
import json
import random
import statistics
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from api.calculation import Calculation, TableFilter, TableQuery
from api.question_calculations import (
    SYSTEM_PROMPT,
    asks_for_calculation,
    plan_calculation,
    query_from_reply,
)
from api.table_query import (
    MAX_GROUPS_ASKED,
    SheetColumns,
    TableQueryError,
    TableResult,
    calculate,
    describe_result,
    describe_tables,
)
from tests.factories import make_test_settings
from tests.helpers.calculations import PlanningGenerator, asking
from tests.routes_http.support import upload_and_wait
from tests.test_cli import mock_client, run

ORDERS = """Order,Day,Region,Amount
1,2025-12-30,North,100
2,2026-01-04,South,30
3,2026-01-31,North,50
4,2026-02-01,North,n/a
5,2026-04-02 09:30:00,South,200
6,,South,7
Total,,,387
"""


def _run(content: str, **query: Any) -> TableResult:
    return calculate(TableQuery(**query), "s.csv", content.encode(), make_test_settings())


def _groups(result: TableResult) -> list[tuple[str, str | None]]:
    return [(each.group, each.value) for each in result.groups]


def test_a_median_is_the_middle_not_the_average() -> None:
    assert _run(ORDERS, operation="median", column="Amount").value == "50"
    even = _run("A,B\nx,€1.00\ny,€2.00\nz,€9.00\nw,€4.00\n", operation="median", column="B")
    assert even.value == "€3" or even.value == "€3.00"
    by_region = _run(ORDERS, operation="median", column="Amount", group_by="Region")
    # Largest first, by the median: South's 7, 30, 200 (its average, 79, would lead).
    assert _groups(by_region) == [("North", "75"), ("South", "30")]
    assert 'The median of "Amount"' in describe_result(by_region)


@pytest.mark.parametrize(
    ("period", "groups"),
    [
        (
            "month",
            [
                ("2026-04", "200"),
                ("2025-12", "100"),
                ("2026-01", "80"),
                ("(no date)", "7"),
                ("2026-02", None),
            ],
        ),
        (
            "quarter",
            [("2026-Q2", "200"), ("2025-Q4", "100"), ("2026-Q1", "80"), ("(no date)", "7")],
        ),
        ("year", [("2026", "280"), ("2025", "100"), ("(no date)", "7")]),
    ],
)
def test_dates_are_put_together_by_period(
    period: str, groups: list[tuple[str, str | None]]
) -> None:
    found = _run(ORDERS, operation="sum", column="Amount", group_by="day", group_by_period=period)
    assert _groups(found) == groups
    assert (found.value, found.query.group_by, found.query.group_by_period) == (
        "387",
        "Day",
        period,
    )


def test_periods_are_told_in_the_order_of_time() -> None:
    found = _run(
        ORDERS, operation="sum", column="Amount", group_by="Day", group_by_period="quarter"
    )
    assert describe_result(found).startswith(
        'The sum of "Amount", for each quarter of "Day", in order: 2025-Q4: 100; 2026-Q1: 80; '
        "2026-Q2: 200; (no date): 7. The largest is 2026-Q2: 200. The smallest is 2026-Q1: 80. "
        "The grand total is 387."
    )


def test_many_days_are_few_months() -> None:
    """The limit on groups counts the months, not the days."""

    start = datetime.date(2020, 1, 1)
    rows = "".join(f"{start + datetime.timedelta(days=at)},1\n" for at in range(2000))
    found = _run(
        "Day,N\n" + rows, operation="sum", column="N", group_by="Day", group_by_period="month"
    )
    assert len(found.groups) == 66 and found.value == "2,000"
    said = describe_result(found)
    assert "in order: 16 earlier ones left out; 2021-05: 31; " in said and "2025-06: 22." in said
    with pytest.raises(TableQueryError, match="at most 200 groups"):
        _run("Day,N\n" + rows, operation="sum", column="N", group_by="Day")


def test_a_period_needs_dates() -> None:
    with pytest.raises(TableQueryError, match="'Region' has no dates written YYYY-MM-DD"):
        _run(ORDERS, operation="count", group_by="Region", group_by_period="month")
    with pytest.raises(TableQueryError, match="Name the column of dates to group by month"):
        _run(ORDERS, operation="count", group_by_period="month")


def test_random_sheets_against_figures_worked_out_apart() -> None:
    chance = random.Random(5)
    for _ in range(150):
        rows = [
            (
                datetime.date(2024, 1, 1) + datetime.timedelta(days=chance.randrange(900)),
                Decimal(chance.randrange(1, 90_000)) / 100,
            )
            for _ in range(chance.randrange(1, 40))
        ]
        text = "Day,V\n" + "".join(f"{day},{value}\n" for day, value in rows)
        kept: dict[str, list[Decimal]] = defaultdict(list)
        for day, value in rows:
            kept[f"{day.year}-Q{(day.month - 1) // 3 + 1}"].append(value)
        found = _run(
            text, operation="median", column="V", group_by="Day", group_by_period="quarter"
        )
        shown = {each.group: Decimal((each.value or "").replace(",", "")) for each in found.groups}
        assert set(shown) == set(kept)
        for name, values in kept.items():
            assert abs(shown[name] - statistics.median(values)) <= Decimal("0.005"), text


def test_an_answer_kept_before_periods_still_loads() -> None:
    old = {"operation": "sum", "column": "Q1", "sheet": "S", "filters": [], "group_by": "Region"}
    kept = {"query": old, "value": "5", "rows_used": 1, "rows_skipped": 0, "text": "5"}
    assert Calculation.from_dict(kept).query == TableQuery("sum", "Q1", "S", (), "Region")


# --- In questions ----------------------------------------------------------------------

SHEETS = [
    SheetColumns(
        "S",
        (("Day", ("2024-01-05", "2025-03-01")), ("Region", ("North", "South")), ("Amount", ("5",))),
        rows=9,
    )
]


class Planner:
    def __init__(self, **reply: Any) -> None:
        self.reply = {"calculate": True, "sheet": "S", "operation": "sum", "column": "Amount"}
        self.reply |= reply
        self.asked: list[dict[str, str]] = []

    def complete(self, messages: Sequence[dict[str, str]], settings: object) -> str:
        self.asked = list(messages)
        return json.dumps(self.reply)


def _plan(question: str, **reply: Any) -> TableQuery | None:
    return plan_calculation(
        question, "s.xlsx", SHEETS, cast(Any, Planner(**reply)), make_test_settings()
    )


def _day(test: str, value: str) -> dict[str, str]:
    return {"column": "Day", "test": test, "value": value}


YEAR_2024 = (
    TableFilter("Day", "greater_or_equal", "2024-01-01"),
    TableFilter("Day", "less", "2025-01-01"),
)


@pytest.mark.parametrize(
    "question",
    [
        "What is the total Amount for the North region?",
        "How many quarters does the programme last?",
        "What was the total in March 2026?",
    ],
)
def test_other_questions_get_the_prompt_they_always_had(question: str) -> None:
    """A few more lines in every prompt had llama3.1:8b add conditions nobody asked for."""

    planner = Planner()
    plan_calculation(question, "s.xlsx", SHEETS, cast(Any, planner), make_test_settings())
    assert planner.asked[0]["content"] == SYSTEM_PROMPT
    assert "group_by_period" not in json.dumps(planner.asked)


def test_the_words_bring_their_rules() -> None:
    planner = Planner()
    for question, rule in (
        ("What is the median Amount?", '"median"'),
        ("What is the total Amount per month?", '"group_by_period"'),
        ("Was ist die Summe pro Monat?", '"group_by_period"'),
    ):
        plan_calculation(question, "s.xlsx", SHEETS, cast(Any, planner), make_test_settings())
        system = planner.asked[0]["content"]
        assert system.startswith(SYSTEM_PROMPT) and rule in system.removeprefix(SYSTEM_PROMPT)


@pytest.mark.parametrize(
    ("question", "asks"),
    [
        ("Show the monthly revenue.", True),
        ("Revenue for every quarter, please.", True),
        ("Show median revenue.", True),
        ("Umsatz pro Quartal", True),
        ("Show the monthly storage fee.", False),
        ("When is the yearly subscription due?", False),
        ("Which department approves travel?", False),
        ("Which site had the fewest visitors?", True),
        ("Which line was the busiest?", True),
        ("Which depot has the greatest load?", True),
        ("Welcher Standort hatte die meisten Besucher?", True),
        ("Welches Lager hatte die wenigsten Pakete?", True),
        ("Quel site a eu le plus de visiteurs ?", True),
    ],
)
def test_what_asks_for_a_calculation(question: str, asks: bool) -> None:
    assert asks_for_calculation(question) is asks


@pytest.mark.parametrize(
    ("question", "filters", "period", "expected"),
    [
        # gpt-4o-mini looked at January alone, llama3.1:8b at every year.
        (
            "In which month of 2024 was the total Amount highest?",
            [_day("greater_or_equal", "2024-01-01"), _day("less", "2024-02-01")],
            "month",
            YEAR_2024,
        ),
        ("In which month of 2024 was the total Amount highest?", [], "month", YEAR_2024),
        # A range that was asked for stays.
        (
            "Total Amount per month from January to June 2024?",
            [_day("greater_or_equal", "2024-01-01"), _day("less_or_equal", "2024-06-30")],
            "month",
            (
                TableFilter("Day", "greater_or_equal", "2024-01-01"),
                TableFilter("Day", "less_or_equal", "2024-06-30"),
            ),
        ),
        # Dates nobody named are none.
        (
            "What is the total Amount for each month?",
            [_day("greater_or_equal", "2024-01-01"), _day("less", "2025-01-01")],
            "month",
            (),
        ),
        ("What is the total Amount for each month?", [], "month", ()),
    ],
)
def test_a_period_covers_what_the_question_names(
    question: str, filters: list[dict[str, str]], period: str, expected: tuple[TableFilter, ...]
) -> None:
    query = _plan(question, filters=filters, group_by="Day", group_by_period=period)
    assert query is not None and query.filters == expected


@pytest.mark.parametrize(
    "question",
    [
        "Total Amount per month since 2024?",
        "Compare the total Amount per month in 2023 and 2024.",
    ],
)
def test_a_range_left_out_is_not_guessed(question: str) -> None:
    assert _plan(question, filters=[], group_by="Day", group_by_period="month") is None


def test_the_period_is_the_one_asked_for() -> None:
    query = _plan(
        "In which month of 2024 was the most sold?", group_by="Day", group_by_period="year"
    )
    assert query is not None and (query.group_by_period, query.filters) == ("month", YEAR_2024)
    assert query_from_reply(json.dumps({**Planner().reply, "group_by_period": "week"})) is None


def test_a_median_nobody_asked_for_is_no_calculation() -> None:
    assert _plan("What is the total Amount?", operation="median") is None
    assert _plan("What is the median Amount?", operation="median") is not None


def test_groups_listed_as_conditions_are_dropped() -> None:
    listed = [{"column": "Region", "test": "equals", "value": each} for each in ("North", "South")]
    query = _plan("How much did each region sell in total?", filters=listed, group_by="Region")
    assert query is not None and query.filters == ()
    named = _plan("Total for North, by region?", filters=listed[:1], group_by="Region")
    assert named is not None and len(named.filters) == 1


def _over(sheet: str, question: str, **reply: Any) -> tuple[Any, ...] | None:
    """What a model's reply to ``question`` over ``sheet`` is worked out as."""

    sheets = describe_tables("s.csv", sheet.encode(), make_test_settings())
    planner = cast(Any, Planner(**({"sheet": None} | reply)))
    query = plan_calculation(question, "s.csv", sheets, planner, make_test_settings())
    if query is None:
        return None
    tests = [(each.column, each.test, each.value) for each in query.filters]
    return (query.operation, query.column, query.group_by, query.group_by_period, tests)


def _sheet(header: str, *rows: str) -> str:
    return "\n".join([header, *rows])


MONTHS = _sheet(
    "Month,Year,Site,Used", *(f"{m},{y},{s},{n}" for m in ("January", "Feb.", "March")
    for y in (2024, 2025) for n, s in enumerate(("Pier", "Fort"), 3)), "Total,,,42"
)  # fmt: skip
READINGS = _sheet(
    "Period,Meter,kWh", *(f"2025-0{m},{s},{m * n}" for m in (1, 2, 3)
    for n, s in enumerate(("Hall", "Yard"), 3)),
)  # fmt: skip
PARCELS = _sheet(
    "Delivered,Depot,Parcels", *(f"2025-0{m}-1{n},{d},{m * n}" for m in (1, 2, 3)
    for n, d in enumerate(("Hull", "Bath"), 3)),
)  # fmt: skip
PRICES = _sheet("Product,Shop,Price", "Lamp,East,5", "Lamp,West,9", "Desk,East,7", "Desk,West,8")
CLIENTS = _sheet(
    "Customer,Country,Spend", *(f"C{n},{'NO' if n % 2 else 'CL'},{n}" for n in range(9))
)


@pytest.mark.parametrize(
    ("sheet", "question", "reply", "expected"),
    [
        # The column holds the months already. (Each reply is one that llama3.1:8b, qwen2.5
        # or gpt-4o-mini gave to a question like it.)
        (READINGS, "How much energy was used per month?",
         {"column": "kWh", "group_by": "Period", "group_by_period": "month"},
         ("sum", "kWh", "Period", None, [])),
        (MONTHS, "How much was used per month?",
         {"column": "Used", "group_by": "Month", "group_by_period": "month"},
         ("sum", "Used", "Month", None, [])),
        (MONTHS, "How much was used each year?",
         {"column": "Used", "group_by": "Year", "group_by_period": "year"},
         ("sum", "Used", "Year", None, [])),
        # Not when it holds others: refused as it is worked out.
        (MONTHS, "How much was used per quarter?",
         {"column": "Used", "group_by": "Month", "group_by_period": "quarter"},
         ("sum", "Used", "Month", "quarter", [])),
        # Of one year: by its own column, by the months' own, or not at all.
        (MONTHS, "How much was used per month in 2024?",
         {"column": "Used", "group_by": "Month", "group_by_period": "month",
          "filters": [{"column": "Year", "test": "equals", "value": "2024"}]},
         ("sum", "Used", "Month", None, [("Year", "equals", "2024")])),
        (READINGS, "Which month of 2025 used the most energy?",
         {"operation": "max", "column": "kWh", "group_by": "Period", "group_by_period": "month"},
         ("sum", "kWh", "Period", None, [("Period", "contains", "2025")])),
        (MONTHS, "How much was used per month in 2024?",
         {"column": "Used", "group_by": "Month"}, None),
        # The most of a group is its total, not its largest row.
        (READINGS, "Which meter used the least energy?",
         {"operation": "min", "column": "kWh", "group_by": "Meter"},
         ("sum", "kWh", "Meter", None, [])),
        (READINGS, "Which meter used the least energy?", {"operation": "min", "column": "kWh"},
         ("sum", "kWh", "Meter", None, [])),
        (READINGS, "Which meter was the busiest?", {"operation": "max", "column": "kWh"},
         ("sum", "kWh", "Meter", None, [])),
        (READINGS, "Welcher Zähler hatte die wenigsten kWh?",
         {"operation": "min", "column": "kWh", "group_by": "Meter"},
         ("sum", "kWh", "Meter", None, [])),
        (READINGS, "Quel compteur a eu le plus de kWh ?",
         {"operation": "max", "column": "kWh", "group_by": "Meter"},
         ("sum", "kWh", "Meter", None, [])),
        (READINGS, "Welche einzelne Ablesung hatte die meisten kWh?",
         {"operation": "max", "column": "kWh"}, ("max", "kWh", None, None, [])),
        (PARCELS, "In which month were the most parcels delivered?",
         {"operation": "max", "column": "Parcels"},
         ("sum", "Parcels", "Delivered", "month", [])),
        (MONTHS, "Which month had the highest use in total?",
         {"operation": "max", "column": "Used"},
         ("sum", "Used", "Month", None, [])),
        # But a price, the largest one, one row's own, and a customer with one row.
        (PRICES, "Which product costs the most?",
         {"operation": "max", "column": "Price", "group_by": "Product"},
         ("max", "Price", "Product", None, [])),
        (READINGS, "Welche Zähler kosten am meisten?",
         {"operation": "max", "column": "kWh", "group_by": "Meter"},
         ("max", "kWh", "Meter", None, [])),
        (READINGS, "Quel compteur coûte le plus d'argent ?",
         {"operation": "max", "column": "kWh", "group_by": "Meter"},
         ("max", "kWh", "Meter", None, [])),
        (READINGS, "Welcher Zähler hat am meisten verbraucht?",
         {"operation": "max", "column": "kWh", "group_by": "Meter"},
         ("sum", "kWh", "Meter", None, [])),
        (PRICES, "Which product has the most expensive offer?",
         {"operation": "max", "column": "Price"}, ("max", "Price", None, None, [])),
        (READINGS, "Which meter had the highest reading?", {"operation": "max", "column": "kWh"},
         ("max", "kWh", None, None, [])),
        (PARCELS, "Which depot got the most parcels on one day?",
         {"operation": "max", "column": "Parcels", "group_by": "Depot"},
         ("max", "Parcels", "Depot", None, [])),
        (PARCELS, "Which depot had days with at least 5 parcels?",
         {"operation": "max", "column": "Parcels", "group_by": "Depot"},
         ("max", "Parcels", "Depot", None, [])),
        (CLIENTS, "Which customer spent the most?", {"operation": "max", "column": "Spend"},
         ("max", "Spend", None, None, [])),
        # The group the question names, left out of the reply.
        (PARCELS, "What are the monthly parcels for Hull?",
         {"column": "Parcels", "filters": [{"column": "Depot", "test": "equals", "value": "Hull"}]},
         ("sum", "Parcels", "Delivered", "month", [("Depot", "equals", "Hull")])),
        (PARCELS, "What was the highest number of parcels each month?",
         {"operation": "max", "column": "Parcels"},
         ("max", "Parcels", "Delivered", "month", [])),
        (PARCELS, "Which month had the largest delivery?",
         {"operation": "max", "column": "Parcels"},
         ("max", "Parcels", None, None, [])),
        # An average of the rows is no average month.
        (PARCELS, "What is the average monthly number of parcels?",
         {"operation": "average", "column": "Parcels"}, None),
        # Every value as a condition of its own: no row is all of them.
        (CLIENTS, "What is the total spend per country?",
         {"column": "Spend", "filters": [
             {"column": "Country", "test": "equals", "value": each} for each in ("NO", "CL")]},
         ("sum", "Spend", "Country", None, [])),
    ],
)  # fmt: skip
def test_a_reply_is_put_right_by_what_the_sheet_holds(
    sheet: str, question: str, reply: dict[str, Any], expected: tuple[Any, ...] | None
) -> None:
    assert _over(sheet, question, **reply) == expected


def test_a_monthly_pay_is_a_column_of_its_own() -> None:
    sheet = _sheet("Name,Monthly bonus,Started", "Ada,10,2024-01-05", "Ben,20,2025-01-05")
    found = _over(sheet, "What is the total monthly bonus?", column="Monthly bonus")
    assert found == ("sum", "Monthly bonus", None, None, [])


def test_a_question_may_have_more_groups_than_a_result_lists() -> None:
    """\"Which customer spent the most?" over 300 customers had no figure at all."""

    content = _sheet("Customer,Spend", *(f"C{n},{n}" for n in range(300) for _ in (1, 2)))
    query = TableQuery("sum", "Spend", group_by="Customer")
    settings = make_test_settings()
    with pytest.raises(TableQueryError, match="300 different values; at most 200"):
        calculate(query, "s.csv", content.encode(), settings)
    result = calculate(query, "s.csv", content.encode(), settings, max_groups=MAX_GROUPS_ASKED)
    said = describe_result(result)
    assert "largest first: C299: 598;" in said and "the smallest being C0: 0" in said
    assert len(said) < 1500


# --- Through the API and the command line ----------------------------------------------


def test_a_question_per_month_is_answered_from_the_whole_sheet(tmp_path: Path) -> None:
    plan = {
        **Planner().reply,
        "sheet": None,
        "filters": [],
        "group_by": "Day",
        "group_by_period": "month",
    }
    generator = PlanningGenerator(plan, "April 2026 was highest, with 200 [1].")
    generator.complete = _planned_by_prefix(generator)  # type: ignore[method-assign]
    with asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "orders.csv", ORDERS.encode())["state"] == "done"
        asked = {"question": "Which month had the highest total Amount?"}
        done = client.post("/questions", json=asked).json()
        calculation = done["sources"][0]["calculation"]
        assert calculation["query"]["group_by_period"] == "month"
        assert "The largest is 2026-04: 200." in calculation["text"]
        assert done["unsupported_numbers"] == 0
        # Checked again, and shared, it is worked out per month again.
        source = {**done["sources"][0], "calculation": calculation["query"]}
        again = client.post(
            "/questions/recheck", json={"answer": done["answer"], "sources": [source]}
        )
        assert again.status_code == 200 and again.json()["still_holds"]
        url = "/documents/orders.csv/calculate"
        body = {"operation": "count", "group_by": "Day", "group_by_period": "year"}
        found = client.post(url, json=body).json()
        assert [each["group"] for each in found["groups"]] == ["2026", "2025", "(no date)"]
        without = client.post(url, json={"operation": "count", "group_by_period": "year"})
        assert without.status_code == 400 and "column of dates" in without.json()["detail"]


def _planned_by_prefix(generator: PlanningGenerator) -> Any:
    def complete(messages: Sequence[dict[str, str]], settings: Any) -> str:
        if messages[0]["content"].startswith(SYSTEM_PROMPT):
            return json.dumps(generator.plan)
        return generator.answer

    return complete


def test_the_command_line_asks_per_period(capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[dict[str, Any]] = []
    groups = [
        {"group": "2026-03", "value": "9", "rows_used": 1},
        {"group": "(no date)", "value": "5", "rows_used": 1},
        {"group": "2025-11", "value": "2", "rows_used": 1},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"value": "16", "rows_used": 3, "groups": groups})

    command = ("calculate", "s.csv", "median", "Amount", "--by", "Day", "--per", "month")
    code, out = run(mock_client(handler), *command)
    assert code == 0 and asked[0]["group_by_period"] == "month"
    assert out.splitlines()[:4] == ["2025-11: 2", "2026-03: 9", "(no date): 5", "All together: 16"]
    assert run(mock_client(handler), "calculate", "s.csv", "count", "--per", "year")[0] == 2
    assert "--per year needs --by" in capsys.readouterr().err and len(asked) == 1

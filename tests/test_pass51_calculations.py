"""Pass 51: a calculated figure is right or refused (api/table_query.py)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, cast

import pytest

from api.calculation import TableFilter, TableQuery
from api.question_calculations import SYSTEM_PROMPT, asks_for_calculation, plan_calculation
from api.table_query import (
    SheetColumns,
    TableQueryError,
    TableResult,
    calculate,
    describe_result,
    describe_tables,
)
from tests.factories import make_test_settings


def _run(
    text: str, operation: str = "sum", column: str | None = "V", **rest: object
) -> TableResult:
    query = TableQuery(operation, column, **rest)  # type: ignore[arg-type]
    return calculate(query, "t.csv", text.encode(), make_test_settings())


def _where(column: str, test: str, value: str) -> tuple[TableFilter, ...]:
    return (TableFilter(column, test, value),)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("rows", "total", "left_out"),
    [
        # Two people called Max, the first with the largest figure so far: it was 82.
        ("Anna,36\nBen,16\nMax,36\nMax,30\n", "118", 0),
        ("Anna,2\nBen,5\nCount,2\nCount,9\n", "18", 0),
        ("Anna,18\nEast,24\nMin,18\nMax,14\nMax,1\n", "75", 0),
        # One Max among the people and the sheet's own under them.
        ("Anna,36\nBen,16\nMax,40\nTotal,92\nAverage,30.67\nMax,40\nMin,16\n", "92", 4),
        ("Anna,36\nBen,16\nMax,40\nMax,40\nMin,16\n", "92", 2),
    ],
)
def test_people_called_max_are_no_statistic(rows: str, total: str, left_out: int) -> None:
    found = _run("Name,V\n" + rows)
    assert (found.value, found.total_rows) == (total, left_out)


@pytest.mark.parametrize(
    ("cells", "total"),
    [
        (("500", "£1.2m"), "£1,200,500"),
        (("£1.2m", "£800k", "£2bn"), "£2,002,000,000"),
        (("€1.2 Mio.", "€300 Tsd"), "€1,500,000"),
        (("1.5k", "2 thousand"), "3,500"),
        (("$1.25M", "-$250K"), "$1,000,000"),
        (("10 kg", "20 kg"), "30 kg"),
        (("10kg", "20.5 KG", "5"), "35.5 kg"),
        (("1 hour", "2 hours", "3.5 hrs"), "6.5 hours"),
        (("5 m", "2.5 m"), "7.5 m"),  # metres
        (("12 m²", "8 m2"), "20 m²"),
        (("21.5 °C", "-1.5 °C"), "20 °C"),
        (("1e2", "5"), "105"),
        (("5", "n/a", "", "-", "tbc"), "5"),
    ],
)
def test_units_and_thousands_are_read(cells: tuple[str, ...], total: str) -> None:
    rows = "".join(f"r{n},{cell}\n" for n, cell in enumerate(cells))
    found = _run("Name,V\n" + rows)
    assert found.value == total
    assert "This is exact" in describe_result(found)


@pytest.mark.parametrize(
    ("cells", "why"),
    [
        (("10 kg", "500 g"), "mixes units"),
        (("10 kg", "£5"), "mixes units"),
        (("£10", "10p"), "can't be read as numbers: '10p'"),
        (("500", "12-15"), "'12-15'"),
        (("500", "~7"), "'~7'"),
        (("500", "approx. 700"), "'approx. 700'"),
        (("500", "US$5"), "'US$5'"),
        (("500", "5M"), "'5M'"),  # million, or mega what?
        (("500", "6'2"), "6'2"),
        (("500", "10 20"), "10 20"),
        (("500", "2026-01-05"), "2026-01-05"),
        (("1", "2-3", "4-5", "6-7", "8-9", "8-9"), "'2-3', '4-5', '6-7' and 1 more"),
    ],
)
def test_a_number_that_cannot_be_read_is_never_left_out(cells: tuple[str, ...], why: str) -> None:
    """500 and "12-15" added up to 500, "exact: calculated from every row"."""

    rows = "".join(f"r{n},{cell}\n" for n, cell in enumerate(cells))
    for operation in ("sum", "average", "max", "min", "median"):
        with pytest.raises(TableQueryError, match=re.escape(why)):
            _run("Name,V\n" + rows, operation)
    # Not among the rows asked about, it changes nothing.
    first = _run("Name,V\n" + rows, filters=_where("Name", "equals", "r0"))
    assert first.rows_used == 1


def test_words_with_a_number_in_them_are_named() -> None:
    found = _run("Name,V\na,500\nb,see note 3\nc,n/a\nd,INV-100\n")
    assert (found.value, found.rows_skipped) == ("500", 3)
    said = describe_result(found)
    assert 'without the cells that say "see note 3", "INV-100"' in said
    assert "exact" not in said
    assert found.notes == ("Left out, as words with a number in them: 'see note 3', 'INV-100'.",)


def test_a_condition_never_leaves_out_what_it_cannot_read() -> None:
    """How many over 5, of 3, 8, 10 kg and £1.2k: "1. This is exact"."""

    over = _where("V", "greater", "5")

    def count(*cells: str, where: tuple[TableFilter, ...] = over) -> TableResult:
        rows = "".join(f"r{n},{cell}\n" for n, cell in enumerate(cells))
        return _run("Name,V\n" + rows, "count", None, filters=where)

    with pytest.raises(TableQueryError, match="mixes units"):
        count("3", "8", "10 kg", "£1.2k")
    with pytest.raises(TableQueryError, match="'9-10'"):
        count("3", "8", "9-10")
    with pytest.raises(TableQueryError, match="mixes units"):
        count("10 kg", "500 g", where=_where("V", "greater", "5 kg"))
    assert count("3 kg", "8 kg", "10 kg").value == "2"
    assert count("3 kg", "8 kg", where=_where("V", "greater", "5 kg")).value == "1"
    assert count("£1.2m", "£800k", where=_where("V", "greater", "1 million")).value == "1"
    assert "without the cells" in describe_result(count("8", "see page 9"))
    # Its row is out for another reason: nothing to refuse.
    both = (*over, *_where("Name", "not_equals", "r2"))
    assert count("3", "8", "9-10", where=both).value == "1"


def test_a_summed_up_sheet_with_units_leaves_its_totals_out() -> None:
    found = _run("Name,V\na,10 kg\nb,20 kg\nTotal,30 kg\nAverage,15 kg\nMax,20 kg\n")
    assert (found.value, found.total_rows) == ("30 kg", 3)
    millions = _run("Name,V\na,£1.25m\nb,£1.5m\nc,£2m\nAverage,£1.58m\nMax,£2m\n")
    assert (millions.value, millions.total_rows) == ("£4,750,000", 2)


def test_a_house_number_is_only_itself() -> None:
    flats = "Flat,V\n1A,10\n1B,20\n1,40\n"
    assert _run(flats, filters=_where("Flat", "equals", "1")).value == "40"
    assert _run(flats, filters=_where("Flat", "equals", "1a")).value == "10"


@pytest.mark.parametrize(
    ("dates", "march"),
    [
        (("31/12/2025", "05/03/2026", "7/3/2026"), 2),  # the 31 says the day is first
        (("12/31/2025", "03/05/2026", "3/7/2026"), 2),
        (("31.12.2025", "05.03.2026", "7.3.2026"), 2),
        (("2025/12/31", "2026/03/05", "2026-3-7"), 2),
        (("31/12/2025 18:30", "05/03/2026 9:05", "tbc"), 1),
        (("12/31/2025 6:30 PM", "03/05/2026 12:01 am", ""), 1),
        (("03/03/2026", "04/04/2026"), 1),  # the same either way
    ],
)
def test_dates_are_read_as_their_column_writes_them(dates: tuple[str, ...], march: int) -> None:
    rows = "".join(f"r{n},{date},1\n" for n, date in enumerate(dates))
    text = "Name,D,V\n" + rows
    within = (*_where("D", "greater_or_equal", "2026-03-01"), *_where("D", "less", "2026-04-01"))
    assert _run(text, "count", None, filters=within).value == str(march)
    grouped = _run(text, group_by="D", group_by_period="month")
    assert {group.group: group.rows_used for group in grouped.groups}["2026-03"] == march


@pytest.mark.parametrize(
    ("dates", "why"),
    [
        (("01/02/2026", "03/04/2026"), "none says whether the day or the month comes first"),
        (("2026-01-05", "05/02/2026", "2026-03-01"), "written in two ways"),
        (("31/12/2025", "12/31/2025"), "written in two ways"),
        (("31/12/2025", "30.12.2025"), "written in two ways"),
        (("31/12/2025", "05/02/26"), "can't be read as dates: '05/02/26'"),
        (("31/12/2025", "31/02/2026"), "'31/02/2026'"),
        (("2026-01-05", "12 March 2026"), "'12 March 2026'"),
    ],
)
def test_dates_that_need_a_guess_are_refused(dates: tuple[str, ...], why: str) -> None:
    """Of 2026-01-05, 05/02/2026 and 2026-03-01, two were since January, "exact"."""

    text = "Name,D,V\n" + "".join(f"r{n},{date},1\n" for n, date in enumerate(dates))
    since = _where("D", "greater_or_equal", "2020-01-01")
    with pytest.raises(TableQueryError, match=re.escape(why)):
        _run(text, "count", None, filters=since)
    with pytest.raises(TableQueryError, match=re.escape(why)):
        _run(text, group_by="D", group_by_period="month")


def test_a_date_is_asked_for_in_any_plain_way() -> None:
    text = "Name,D,V\na,31/12/2025,1\nb,05/03/2026,2\n"
    for asked in ("2026-03-05", "05/03/2026", "5/3/2026"):
        assert _run(text, filters=_where("D", "equals", asked)).value == "2", asked
        assert _run(text, filters=_where("D", "not_equals", asked)).value == "1", asked
    iso = "Name,D,V\na,2025-12-31,1\nb,2026-03-05,2\n"
    assert _run(iso, filters=_where("D", "less", "31/01/2026")).value == "1"
    with pytest.raises(TableQueryError, match="none says"):
        _run(iso, filters=_where("D", "less", "05/03/2026"))
    # Nobody can say which day it is, but the cell reads just so.
    unclear = "Name,D,V\na,01/02/2026,1\nb,05/03/2026,2\n"
    assert _run(unclear, filters=_where("D", "equals", "05/03/2026")).value == "2"


def test_a_row_with_words_for_its_date_is_named() -> None:
    found = _run(
        "Name,D,V\na,2026-01-05,1\nb,see row 9,2\n",
        filters=_where("D", "greater", "2026-01-01"),
    )
    assert found.value == "1" and found.unclear == ("see row 9",)


def test_the_latest_and_the_earliest_date() -> None:
    text = "Site,Inspected,V\nHull,31/12/2025,1\nLeith,05/03/2026,2\nHull,07/02/2026,3\nBath,,4\n"
    latest = _run(text, "max", "Inspected")
    assert (latest.value, latest.rows_used, latest.rows_skipped) == ("2026-03-05", 3, 1)
    assert latest.held_by == ("Site: Leith; Inspected: 05/03/2026; V: 2",)
    assert describe_result(latest).startswith('The latest date of "Inspected" is 2026-03-05.')
    hull = _run(text, "max", "Inspected", filters=_where("Site", "equals", "Hull"))
    assert hull.value == "2026-02-07"
    earliest = _run(text, "min", "Inspected")
    assert earliest.value == "2025-12-31"
    assert "earliest date" in describe_result(earliest)
    each = _run(text, "max", "Inspected", group_by="Site")
    assert [(group.group, group.value) for group in each.groups] == [
        ("Leith", "2026-03-05"),
        ("Hull", "2026-02-07"),
        ("Bath", None),
    ]
    assert "latest first: Leith: 2026-03-05" in describe_result(each)
    timed = _run("A,At\nx,2026-03-05 18:30\ny,2026-03-05 09:00\n", "max", "At")
    assert timed.value == "2026-03-05 18:30"
    # A sum of dates is none.
    with pytest.raises(TableQueryError, match="can't be read as numbers"):
        _run(text, "sum", "Inspected")


@pytest.mark.parametrize(
    ("question", "asks"),
    [
        ("When was the last inspection?", True),
        ("When did Hull last have an inspection?", True),
        ("What is the date of the latest service?", True),
        ("Which machine was serviced most recently?", True),
        ("Which van is the oldest?", True),
        ("Wann war die letzte Wartung?", True),
        ("Quand a eu lieu la dernière inspection ?", True),
        ("¿Cuándo fue la última revisión?", True),
        ("How heavy was the heaviest delivery?", True),
        ("When was the last delivery in May?", True),
        ("when was the last delivery in may?", True),
        ("can you tell me when the last inspection was?", True),
        ("What is the latest an order can be cancelled?", False),
        ("What was the date of the first order?", True),
        ("What is the latest due date?", True),
        ("When is the first payment due?", False),
        ("When may the last guest arrive?", False),
        ("How long did the programme last?", False),
        ("What is on the last page?", False),
        ("When is the office open?", False),
        ("Who signed first?", False),
    ],
)
def test_what_asks_for_the_latest_date(question: str, asks: bool) -> None:
    assert asks_for_calculation(question) is asks


VISITS = """Site,Inspected,V
Hull,31/12/2025,1
Leith,05/03/2026,2
Hull,07/02/2026,3
"""


@pytest.mark.parametrize(
    ("content", "value"),
    [
        ("Site,V\nTotal,3\na,1\nb,2\n", "3"),
        ("Site,V\nTotal,3\na,1\nb,2\nTotal,3\n", "3"),
        ("Site,V\nGrand total,6\na,1\nb,2\nc,3\nAverage,2\n", "6"),
        # Not the sum of the rows under it: a value of its own.
        ("Refund,V\nTotal,9\nPartial,1\nPartial,2\n", "12"),
    ],
)
def test_a_total_above_its_rows_is_left_out(content: str, value: str) -> None:
    """Exported reports put it first: it was added in, and 3 became 6."""

    assert _run(content, operation="sum", column="V").value == value


def test_the_latest_year_has_no_thousands_separator() -> None:
    assert _run("Car,V\na,2019\nb,2024\n", operation="max", column="V").value == "2024"
    assert _run("Car,V\na,2019.0\nb,2024.0\n", operation="max", column="V").value == "2024"
    assert _run("Car,V\na,1500\nb,2024\n", operation="max", column="V").value == "2,024"
    assert _run("Car,V\na,2019\nb,2024\n", operation="sum", column="V").value == "4,043"


class _Replies:
    def __init__(self, **plan: Any) -> None:
        self.plan = {"calculate": True, "sheet": None, "filters": [], "group_by": None, **plan}
        self.system = ""

    def complete(self, messages: Sequence[Any], settings: object) -> str:
        self.system = messages[0]["content"]
        return json.dumps(self.plan)


def _planned(question: str, **plan: Any) -> tuple[TableQuery | None, str]:
    sheets: tuple[SheetColumns, ...] = describe_tables(
        "v.csv", VISITS.encode(), make_test_settings()
    )
    replies = _Replies(**plan)
    planned = plan_calculation(question, "v.csv", sheets, cast(Any, replies), make_test_settings())
    return planned, replies.system


@pytest.mark.parametrize(
    "question",
    ["When was the last inspection?", "Which site was inspected most recently?"],
)
def test_the_latest_date_is_no_total(question: str) -> None:
    """ "Most recently" was taken for "the most", which adds up."""

    query, system = _planned(question, operation="max", column="Inspected")
    assert query == TableQuery("max", "Inspected")
    assert system.startswith(SYSTEM_PROMPT) and system != SYSTEM_PROMPT


def test_a_question_without_a_date_is_asked_as_before() -> None:
    _, system = _planned("What is the total of V?", operation="sum", column="V")
    assert system == SYSTEM_PROMPT


def test_a_month_is_found_in_dates_with_the_day_first() -> None:
    """Left out by the model, the group a question per month asks for is put in."""

    query, _ = _planned("What is the total V per month?", operation="sum", column="V")
    assert query == TableQuery("sum", "V", group_by="Inspected", group_by_period="month")

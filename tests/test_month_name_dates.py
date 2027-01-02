"""Dates with their month's name in a sheet: compared, ranked and put together as dates,
and refused when it can't be told which century or order they are in."""

from __future__ import annotations

import datetime
import random
from typing import Any

import pytest

from api.calculation import TableFilter, TableQuery
from api.figure_dates import MONTHS
from api.table_query import TableQueryError, TableResult, calculate, looks_like_a_date
from tests.factories import make_test_settings


def _run(days: list[str], operation: str = "sum", column: str = "V", **rest: Any) -> TableResult:
    text = "Day;V;W\n" + "".join(f'"{day}";{2**at};x\n' for at, day in enumerate(days))
    query = TableQuery(operation, column, **rest)  # type: ignore[arg-type]
    return calculate(query, "t.csv", text.encode(), make_test_settings())


def _where(test: str, value: str) -> dict[str, Any]:
    return {"filters": (TableFilter("Day", test, value),)}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "written",
    [
        "3 March 2026",
        "03 Mar 2026",
        "3. März 2026",
        "3rd of March, 2026",
        "3 de marzo de 2026",
        "3 mars 2026",
        "March 3, 2026",
        "Mar. 3rd 2026",
        "March 3 2026",
        "03-Mar-2026",
        "3/Mar/2026",
        "2026-Mar-03",
        "2026 March 3",
        "3 March 2026 14:30",
    ],
)
def test_each_way_of_writing_one(written: str) -> None:
    days = ["28 February 2026", written, "1 April 2026"]
    assert looks_like_a_date(written)
    for value in ("2026-03-03", "3 March 2026", "Mar 3, 2026", "03-Mar-26", "3.3.2026"):
        assert _run(days, **_where("equals", value)).value == "2", value
    assert _run(days, **_where("greater_or_equal", "2026-03-01")).value == "6"
    assert _run(days, **_where("less", "2026-03-03")).value == "1"
    months = _run(days, group_by="Day", group_by_period="month").groups
    assert {group.group for group in months} == {"2026-02", "2026-03", "2026-04"}


def test_the_first_and_the_last() -> None:
    days = ["9 January 2026", "November 30, 2025", "2 Feb 2026"]
    first, last = (_run(days, each, "Day") for each in ("min", "max"))
    assert (first.value, last.value, last.dates) == ("2025-11-30", "2026-02-02", True)


def test_beside_dates_in_figures() -> None:
    assert _run(["2026-01-05", "7 March 2026"], "max", "Day").value == "2026-03-07"
    assert _run(["31/12/2025", "7 March 2026"], "max", "Day").value == "2026-03-07"
    with pytest.raises(TableQueryError, match="day or the month comes first"):
        _run(["01/02/2026", "7 March 2026"], "max", "Day")


def test_a_short_year_counts_only_when_the_others_say_its_century() -> None:
    assert _run(["03-Mar-26", "5 May 2025"], "max", "Day").value == "2026-03-03"
    assert _run(["03-Mar-98", "5 May 2003"], "min", "Day").value == "1998-03-03"
    assert _run(["01-Jan-00", "5 May 2003"], "min", "Day").value == "2000-01-01"
    alone = ["03-Mar-26", "05-May-25"]
    for ask in (
        lambda days: _run(days, "max", "Day"),
        lambda days: _run(days, group_by="Day", group_by_period="month"),
        lambda days: _run(days, **_where("greater", "2026-01-01")),
    ):
        with pytest.raises(TableQueryError, match="of which century"):
            ask(alone)
    # As far from the one as from the other.
    with pytest.raises(TableQueryError, match="of which century"):
        _run(["03-Mar-80", "5 May 1955", "5 May 2045"], "max", "Day")
    # As written it is still found.
    assert _run(alone, **_where("equals", "03-Mar-26")).value == "1"


@pytest.mark.parametrize("cell", ["31 February 2026", "3 Mrch 2026", "March 2026", "3 March"])
def test_what_is_no_day_is_refused_not_left_out(cell: str) -> None:
    if cell[0].isdigit():
        with pytest.raises(TableQueryError, match="can't be read as dates"):
            _run(["7 March 2026", cell], "max", "Day")
    else:
        found = _run(["7 March 2026", cell], "max", "Day")
        assert found.unclear == (cell,)


@pytest.mark.parametrize("text", ["May 5", "Room 3 March", "3 marches 2026", "Mar-26", "5 M 2026"])
def test_what_only_looks_like_one(text: str) -> None:
    assert not looks_like_a_date(text)


def test_any_mix_of_forms_is_the_day_it_says() -> None:
    choose = random.Random(54)
    forms = (
        "{d} {name} {y}",
        "{name} {d}, {y}",
        "{d:02d}-{short}-{y}",
        "{d}. {name} {y}",
        "{y}-{m:02d}-{d:02d}",
        "{short} {d} {y}",
    )
    for _ in range(300):
        dates = [
            datetime.date(2019, 1, 1) + datetime.timedelta(days=choose.randrange(3000))
            for _ in range(choose.randint(2, 6))
        ]
        written = [
            choose.choice(forms).format(
                d=day.day,
                m=day.month,
                y=day.year,
                name=MONTHS[day.month - 1],
                short=MONTHS[day.month - 1][:3],
            )
            for day in dates
        ]
        assert _run(written, "max", "Day").value == max(dates).isoformat(), written
        limit = choose.choice(dates)
        kept = sum(2**at for at, day in enumerate(dates) if day >= limit)
        found = _run(written, **_where("greater_or_equal", limit.isoformat()))
        assert found.value == f"{kept:,}", written

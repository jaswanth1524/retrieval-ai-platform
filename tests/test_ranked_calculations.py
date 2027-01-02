"""The nth and the first few, shares and differences, worked out over a sheet."""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

import pytest

from api.calculation import Calculation, TableFilter, TableQuery
from api.table_query import TableQueryError, TableResult, as_calculation, calculate
from tests.factories import make_test_settings

SHEET = b"""Customer,Region,Amount,Date,Score
Ana,East,$900,2026-01-04,80%
Ben,West,$400,2026-01-20,60%
Ana,East,$650,2026-02-02,90%
Cara,West,$650,2026-02-11,70%
Ben,East,$100,2026-03-01,50%
,,n/a,2026-03-02,
Total,,"$2,700",,
"""
EAST = TableFilter("Region", "equals", "East")
ANA = TableFilter("Customer", "equals", "Ana")


def _done(sheet: bytes = SHEET, **query: Any) -> TableResult:
    asked = TableQuery(**{"operation": "sum", "column": "Amount", **query})
    return calculate(asked, "sales.csv", sheet, make_test_settings())


def _words(result: TableResult) -> str:
    return as_calculation(result).text


def test_the_nth_row() -> None:
    second = _done(operation="max", top=2, nth=True)
    assert second.value == "$650" and second.tied == 1
    assert '2nd highest value of "Amount" is $650' in _words(second)
    assert "1 other row has the same value as this one." in _words(second)
    assert "Customer: Ana" in _words(second)
    assert _done(operation="min", bottom=2, nth=True).value == "$400"
    assert _done(operation="max", top=1, nth=True).value == "$900"
    with pytest.raises(TableQueryError, match="Only 5 rows"):
        _done(operation="max", top=6, nth=True)


def test_the_first_few_rows() -> None:
    listed = _done(operation="max", top=2)
    assert listed.value == "$900; $650" and len(listed.held_by) == 2
    assert "2 highest values of" in _words(listed) and "the last of them" in _words(listed)
    assert _done(top=3).value == "$2,200" and _done(top=3).tied == 0
    assert _done(operation="average", bottom=2).value == "$250"
    assert _done(top=50).value == "$2,700"  # the total row isn't one of them
    assert _done(operation="max", column="Date", top=2).value == "2026-03-02; 2026-03-01"


def test_the_first_groups() -> None:
    first = _done(group_by="Customer", top=2)
    assert [each.group for each in first.groups] == ["Ana", "Cara"]
    assert first.value == "$2,200" and "Together: $2,200." in _words(first)
    second = _done(group_by="Customer", top=2, nth=True)
    assert second.value == "$650" and "is Cara: $650." in _words(second)
    lowest = _done(group_by="Customer", bottom=1, nth=True)
    assert lowest.groups[0].group == "Ben" and '"Customer" with the lowest sum' in _words(lowest)
    averages = _done(operation="average", group_by="Customer", top=2)
    assert averages.value == "$775; $650" and "Together" not in _words(averages)
    with pytest.raises(TableQueryError, match="only 3 groups"):
        _done(group_by="Customer", top=4, nth=True)


def test_groups_with_the_same_result_are_named() -> None:
    tied = _done(b"Who,Units\nA,5\nB,3\nC,3\nD,1\n", column="Units", group_by="Who", top=2)
    assert tied.tied == 1 and "1 other has the same value as the last of them." in _words(tied)


def test_a_share_of_the_rows_and_of_a_total() -> None:
    rows = _done(operation="count", column=None, filters=(EAST,), share_of=())
    assert rows.value == "50%" and "3, which is 50% of the 6 of all rows" in _words(rows)
    total = _done(filters=(EAST,), share_of=())
    assert total.value == "61.11%" and "$1,650, which is 61.11% of the $2,700" in _words(total)
    within = _done(filters=(EAST, ANA), share_of=(EAST,))
    assert within.value == "93.94%" and '"Region" is "East"' in _words(within)


def test_a_share_of_every_group() -> None:
    each = _done(group_by="Region", share_of=())
    assert [(one.group, one.value, one.amount) for one in each.groups] == [
        ("East", "61.11%", "$1,650"),
        ("West", "38.89%", "$1,050"),
    ]
    assert "East: 61.11% ($1,650)" in _words(each) and "The whole is $2,700" in _words(each)


def test_a_small_share_is_not_nothing() -> None:
    sheet = b"Kind,Units\nA,1\nB,99999\n"
    only = (TableFilter("Kind", "equals", "A"),)
    assert _done(sheet, column="Units", filters=only, share_of=()).value == "0.001%"


def test_a_share_that_means_nothing_is_refused() -> None:
    for sheet, match in (
        (b"Kind,Units\nA,5\nB,-3\n", "below zero"),
        (b"Kind,Units\nA,0\nB,0\n", "nothing to take"),
    ):
        with pytest.raises(TableQueryError, match=match):
            _done(
                sheet,
                column="Units",
                filters=(TableFilter("Kind", "equals", "A"),),
                share_of=(),
            )


def test_a_difference_of_two_groups_and_of_the_extremes() -> None:
    regions = _done(group_by="Region", difference=("west", "East"))
    assert regions.value == "$600" and regions.query.difference == ("West", "East")
    assert "is $1,650 for East and $1,050 for West. The difference is $600." in _words(regions)
    months = _done(group_by="Date", group_by_period="month", difference=("2026-01", "2026-02"))
    assert months.value == "$0" and "no numbers" not in _words(months)
    spread = _done(operation="range")
    assert spread.value == "$800" and "is $900 and the lowest" in _words(spread)
    with pytest.raises(TableQueryError, match="has no 'North' here. It has: 'East'"):
        _done(group_by="Region", difference=("East", "North"))


@pytest.mark.parametrize(
    "query",
    [
        {"top": 2, "bottom": 2},
        {"nth": True},
        {"top": 0},
        {"top": 1001},
        {"operation": "median", "top": 2},
        {"operation": "min", "top": 2},
        {"top": 2, "nth": True},
        {"operation": "average", "filters": (EAST,), "share_of": ()},
        {"filters": (EAST,), "share_of": (ANA,)},
        {"filters": (EAST,), "share_of": (EAST,)},
        {"filters": (EAST,), "share_of": (), "top": 2},
        {"difference": ("East", "West")},
        {"difference": ("East", "West"), "group_by": "Region", "top": 2},
        {"operation": "range", "group_by": "Region", "top": 1},
    ],
)
def test_what_does_not_go_together_is_refused(query: dict[str, Any]) -> None:
    with pytest.raises(TableQueryError):
        _done(**query)


def test_a_stored_calculation_is_read_back() -> None:
    for result in (
        _done(filters=(EAST,), share_of=()),
        _done(filters=(EAST, ANA), share_of=(EAST,)),
        _done(group_by="Region", difference=("East", "West")),
        _done(operation="max", top=2, nth=True),
    ):
        calculation = as_calculation(result)
        stored = asdict(calculation)
        stored["query"]["filters"] = list(stored["query"]["filters"])
        assert Calculation.from_dict(stored) == calculation
        # Worked out again from what it says of itself (a recheck).
        again = calculate(result.query, "sales.csv", SHEET, make_test_settings())
        assert as_calculation(again) == calculation
    # An answer stored before there were any of these.
    old = asdict(as_calculation(_done()))
    for name in ("top", "bottom", "nth", "share_of", "difference"):
        del old["query"][name]
    assert Calculation.from_dict(old) == replace(as_calculation(_done()))

"""Pass 51: a calculated figure is right or refused (api/table_query.py)."""

from __future__ import annotations

import re

import pytest

from api.calculation import TableFilter, TableQuery
from api.table_query import TableQueryError, TableResult, calculate, describe_result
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

"""Pass 49: figures worked out over a whole spreadsheet (api/table_query.py)."""

from __future__ import annotations

import zipfile
from functools import partial
from io import BytesIO

import pytest
from openpyxl import Workbook

from api.calculation import FilterTest, TableFilter, TableQuery
from api.documents import parse_document_bytes
from api.parse_isolation import read_with_limit
from api.table_query import (
    TableQueryError,
    TableResult,
    calculate,
    describe_result,
    describe_tables,
    parse_amount,
    row_ranges,
)
from tests.factories import make_test_settings

SALES = """Region,Month,Q1,Share,Closed
North,Jan,"1,200.50",25%,2026-01-05
South,Jan,300,35%,2026-01-20
north,Feb,99.5,30%,2026-02-01
North,Feb,n/a,,2026-02-11
East,Feb,,10%,2026-03-01
Total,,1600,,
"""


def _run(content: str | bytes, name: str = "s.csv", **query: object) -> TableResult:
    raw = content.encode() if isinstance(content, str) else content
    return calculate(TableQuery(**query), name, raw, make_test_settings())  # type: ignore[arg-type]


def _where(column: str, test: str, value: str) -> tuple[TableFilter, ...]:
    return (TableFilter(column, test, value),)  # type: ignore[arg-type]


def test_a_sum_over_matching_rows_leaves_out_the_total_row() -> None:
    found = _run(SALES, operation="sum", column="q1", filters=_where("region", "equals", "NORTH"))
    assert (found.value, found.rows_matched, found.rows_used, found.rows_skipped) == (
        "1,300",
        3,
        2,
        1,
    )
    assert found.rows == "2, 4" and found.query.column == "Q1"
    whole = _run(SALES, operation="sum", column="Q1")
    assert (whole.value, whole.total_rows) == ("1,600", 1)


@pytest.mark.parametrize(
    ("query", "value"),
    [
        ({"operation": "average", "column": "Share"}, "25%"),
        ({"operation": "max", "column": "Q1"}, "1,200.5"),
        ({"operation": "min", "column": "Q1"}, "99.5"),
        ({"operation": "count"}, "5"),
        ({"operation": "count", "column": "Q1"}, "4"),
        ({"operation": "count", "filters": _where("Closed", "less", "2026-02-01")}, "2"),
        ({"operation": "count", "filters": _where("Q1", "greater_or_equal", "300")}, "2"),
        ({"operation": "count", "filters": _where("Region", "not_equals", "North")}, "2"),
        ({"operation": "count", "filters": _where("Region", "contains", "th")}, "4"),
        ({"operation": "sum", "column": "Q1", "filters": _where("Region", "equals", "West")}, None),
    ],
)
def test_operations_and_filters(query: dict[str, object], value: str | None) -> None:
    assert _run(SALES, **query).value == value


def test_groups_join_whatever_case_they_are_written_in() -> None:
    found = _run(SALES, operation="sum", column="Q1", group_by="Region")
    assert [(g.group, g.value, g.rows_used) for g in found.groups] == [
        ("North", "1,300", 2),
        ("South", "300", 1),
        ("East", None, 0),
    ]
    said = describe_result(found)
    assert 'for each "Region", largest first: North: 1,300; South: 300' in said
    assert "The grand total is 1,600." in said
    assert "North: 1,300" in said and "3 rows used, 2 without a number skipped" in said


def test_decimal_arithmetic_has_no_float_noise() -> None:
    rows = "\n".join(["Item,Cost", *(f"a{n},0.1" for n in range(3)), "b,0.2"])
    assert _run(rows, operation="sum", column="Cost").value == "0.5"
    assert _run("A,B\nx,1\ny,1\nz,2\n", operation="average", column="B").value == "1.33"


def test_european_numbers_are_read_as_written() -> None:
    text = 'Posten;Betrag\na;"1.234,56"\nb;"1.000"\nc;"12,5"\n'
    assert _run(text, operation="sum", column="Betrag").value == "2,247.06"
    mixed = 'Posten;Betrag\na;"1.234,56"\nb;"1,234.56"\n'
    with pytest.raises(TableQueryError, match="written in two ways"):
        _run(mixed, operation="sum", column="Betrag")


def test_currencies_are_kept_and_never_mixed() -> None:
    text = "Item,Price\na,$1200.30\nb,-$200\nc,50\n"
    assert _run(text, operation="sum", column="Price").value == "$1,050.30"
    assert _run("Item,Price\na,100 EUR\nb,5 EUR\n", operation="sum", column="Price").value == (
        "105 EUR"
    )
    mixed = "Item,Price\na,$5\nb,€5\nb,$6\n"
    with pytest.raises(TableQueryError, match="mixes units"):
        _run(mixed, operation="sum", column="Price")
    # Filtered to one of them, there is nothing mixed.
    only = _run(mixed, operation="sum", column="Price", filters=_where("Item", "equals", "a"))
    assert only.value == "$5"
    with pytest.raises(TableQueryError, match="mixes units"):
        _run("Item,Share\na,25%\nb,0.25\n", operation="sum", column="Share")


@pytest.mark.parametrize(
    ("text", "digits", "negative", "unit"),
    [
        ("(1,200)", "1,200", True, ""),
        ("-€5", "5", True, "€"),
        ("5-", "5", True, ""),
        ("1 234,50 zł", "1234,50", False, "zł"),
        ("USD 7", "7", False, "USD"),
        ("1e+20", "1e+20", False, ""),
    ],
)
def test_amounts(text: str, digits: str, negative: bool, unit: str) -> None:
    found = parse_amount(text)
    assert found is not None
    assert (found.digits, found.negative, found.unit) == (digits, negative, unit)


@pytest.mark.parametrize(
    "text", ["", "n/a", "2026-01-05", "1.2.3", "12,34,5", "A1", "+44 20 x", "--5"]
)
def test_what_is_not_an_amount(text: str) -> None:
    assert parse_amount(text) is None


def test_what_cannot_be_worked_out_says_why() -> None:
    with pytest.raises(TableQueryError, match="no column 'Q9': it has 'Region', 'Month', 'Q1'"):
        _run(SALES, operation="sum", column="Q9")
    with pytest.raises(TableQueryError, match="Name the column"):
        _run(SALES, operation="sum")
    with pytest.raises(TableQueryError, match="neither a number nor a date"):
        _run(SALES, operation="count", filters=_where("Q1", "greater", "lots"))
    with pytest.raises(TableQueryError, match="2 columns named 'A'"):
        _run("A,A\n1,2\n", operation="sum", column="A")
    with pytest.raises(TableQueryError, match="not a spreadsheet"):
        _run("x", "notes.txt", operation="count")


def _workbook() -> bytes:
    book = Workbook()
    first = book.active
    first.title = "Sales"
    first.append(["Sales report 2026"])
    first.append(["Region", "Q1", "Rate", "Formula"])
    first.append(["North", 1200.3, 0.25, "=B3*2"])
    first.append(["South", 10, 0.5, 4])
    first["B3"].number_format = "[$€-407]#,##0.00"
    first["B4"].number_format = "[$€-407]#,##0.00"
    first["C3"].number_format = first["C4"].number_format = "0%"
    second = book.create_sheet("Costs")
    second.append(["Region", "Cost"])
    second.append(["North", 5])
    second.append(["South", 7])
    second.row_dimensions[3].hidden = True
    saved = BytesIO()
    book.save(saved)
    return saved.getvalue()


def test_a_workbook_is_read_as_it_is_indexed() -> None:
    book = _workbook()
    # Named by its column when only one sheet has it.
    total = _run(book, "b.xlsx", operation="sum", column="Q1")
    assert (total.sheet, total.value, total.rows) == ("Sales", "€1,210.30", "3-4")
    assert _run(book, "b.xlsx", operation="average", column="Rate").value == "37.5%"
    with pytest.raises(TableQueryError, match="Name the sheet .*'Sales', 'Costs'"):
        _run(book, "b.xlsx", operation="count", filters=_where("Region", "equals", "North"))
    # Hidden rows aren't indexed, so they aren't counted either, and it says so.
    cost = _run(book, "b.xlsx", operation="sum", column="Cost", sheet="costs")
    assert cost.value == "5" and "hidden" in " ".join(cost.notes)
    with pytest.raises(TableQueryError, match="'Formula' holds formulas without a saved value"):
        _run(book, "b.xlsx", operation="sum", column="Formula")


def test_tables_are_described_with_their_values() -> None:
    sales, costs = describe_tables("b.xlsx", _workbook(), make_test_settings())
    assert (sales.sheet, sales.rows, costs.sheet) == ("Sales", 2, "Costs")
    assert dict(sales.columns)["Region"] == ("North", "South")


def test_it_runs_in_the_parse_process() -> None:
    settings = make_test_settings(parse_timeout_seconds=60)
    query = TableQuery("sum", "Q1")
    found = read_with_limit(partial(calculate, query), "s.csv", SALES.encode(), settings)
    assert found.value == "1,600"
    with pytest.raises(TableQueryError, match="no column"):
        read_with_limit(
            partial(calculate, TableQuery("sum", "Nope")), "s.csv", SALES.encode(), settings
        )


def test_row_ranges() -> None:
    assert row_ranges([4, 5, 6, 9, 11, 12]) == "4-6, 9, 11-12"
    assert row_ranges(range(1, 100, 2)).endswith(", …")


def test_a_code_is_not_matched_by_its_number_alone() -> None:
    """ "XYZ-100" was equal to "ABC-100": the letters were read as a currency."""

    parts = "Part,Price,Qty\nABC-100,USD 100,1\nXYZ-100,EUR 100,2\nABC-200,100,3\n"
    for column, value, total in (
        ("Part", "XYZ-100", "2"),
        ("Price", "EUR 100", "5"),  # a bare 100 is either
        ("Price", "100", "6"),
    ):
        found = _run(parts, operation="sum", column="Qty", filters=_where(column, "equals", value))
        assert found.value == total, value
    assert parse_amount("INV-100") is None and parse_amount("EUR-5") is not None


def test_a_day_includes_its_times_and_other_date_forms_are_refused() -> None:
    log = "When,Day,Qty\n2026-03-31 18:30,31/03/2026,1\n2026-04-01,01/04/2026,2\n"
    for test, total in (("less_or_equal", "1"), ("equals", "1"), ("greater", "2")):
        found = _run(log, operation="sum", column="Qty", filters=_where("When", test, "2026-03-31"))
        assert found.value == total, test
    with pytest.raises(TableQueryError, match="no dates written YYYY-MM-DD"):
        _run(log, operation="sum", column="Qty", filters=_where("Day", "less", "2026-04-01"))


def test_a_note_under_the_table_is_not_a_row() -> None:
    assert _run("A,B\n1,2\n3,4\nSource: ministry\n* provisional\n", operation="count").value == "2"
    assert _run("Name,Note\nx,1\nSource,\ny,2\n", operation="count").value == "3"


def test_a_number_asked_for_is_read_whichever_way_it_is_written() -> None:
    """ "More than 30,000" of a column of "44.382,24" counted every row above thirty."""

    german = "Case;Amount\na;44.382,24\nb;12.000,00\nc;30.000,00\nd;99,5\n"
    english = 'Case,Amount\na,"44,382.24"\nb,"12,000.00"\nc,"30,000.00"\nd,99.5\n'
    for sheet in (german, english):
        for asked in ("30,000", "30.000", "30000", "30,000.00", "30.000,00"):
            found = _run(sheet, operation="count", filters=_where("Amount", "greater", asked))
            assert found.value == "1", (sheet[:12], asked)
        for asked in ("99.5", "99,5"):
            found = _run(sheet, operation="count", filters=_where("Amount", "equals", asked))
            assert found.value == "1", (sheet[:12], asked)
    grams = "Part,Kg\na,1.250\nb,0.900\n"
    assert _run(grams, operation="count", filters=_where("Kg", "less", "1.250")).value == "1"


def _figure(text: str, query: TableQuery) -> TableResult:
    return calculate(query, "t.csv", text.encode(), make_test_settings())


@pytest.mark.parametrize(
    ("text", "total"),
    [
        ("A;V\na;0,125\nb;0,250\nc;0,375\n", "0.75"),
        ("A;V\na;1.234.567\nb;1.000\n", "1,235,567"),
        # The other column says how this file writes its decimals.
        ("A;V;P\na;1.234;1,5\nb;12.500;2,5\n", "13,734"),
        # A height and two figures in a cell aren't numbers; "1 200" is.
        ("A,V\na,6'2\nb,10 20\nc,1 200\n", "1,200"),
        ("A,V\na,€10\nb,EUR 20\n", "€30"),
        ("A,V\na,0.30000000000000004\nb,0.1\n", "0.4"),
    ],
)
def test_numbers_are_read_as_the_file_writes_them(text: str, total: str) -> None:
    assert _figure(text, TableQuery("sum", "V")).value == total


@pytest.mark.parametrize(
    ("text", "left_out"),
    [
        ("R,V\nNorth,10\nNorth,20\nNorth Total,30\nSouth,30\nSouth Total,30\nGrand Total,60\n", 3),
        ("R,I,V\nNorth,a,10\nNorth,b,20\nNorth,Total,30\nSouth,a,30\nSouth,Total,30\n", 2),
        ("R,V\nNorth,10\nEast,20\nSouth,30\n,60\n", 1),
        # Not totals: a company, and a column whose values include "Total".
        ("R,V\nTotal Energies,40\nShell,20\n", 0),
        ("R,D,V\nNorth,Partial,10\nNorth,Total,25\nSouth,Total,25\n", 0),
    ],
)
def test_totals_already_in_the_sheet_are_not_added_again(text: str, left_out: int) -> None:
    result = _figure(text, TableQuery("sum", "V"))
    assert (result.value, result.total_rows) == ("60", left_out)


def test_a_condition_about_totals() -> None:
    text = "R,V\nNorth,10\nEast,50\nTotal,60\nGrand Total,60\n"
    without = TableFilter("R", "not_equals", "Total")
    assert _figure(text, TableQuery("sum", "V", filters=(without,))).value == "60"
    itself = TableFilter("R", "equals", "Grand Total")
    assert _figure(text, TableQuery("sum", "V", filters=(itself,))).value == "60"


@pytest.mark.parametrize(
    ("test", "value", "rows"),
    [
        ("greater", "USD 100", 1),
        ("greater", "$100", 1),
        ("equals", "€150", 1),
        ("greater", "100", 2),
    ],
)
def test_amounts_compare_within_their_currency(test: FilterTest, value: str, rows: int) -> None:
    query = TableQuery("count", filters=(TableFilter("P", test, value),))
    assert _figure("A,P\na,USD 120\nb,EUR 150\nc,USD 90\n", query).rows_used == rows


def test_a_day_asked_of_dates_written_otherwise_is_refused() -> None:
    query = TableQuery("count", filters=(TableFilter("D", "equals", "2026-03-31"),))
    with pytest.raises(TableQueryError, match="YYYY-MM-DD"):
        _figure("D,V\n31/03/2026,1\n01/04/2026,2\n", query)


def test_a_long_list_of_groups_still_says_the_smallest() -> None:
    text = "C,V\n" + "".join(f"c{n},{n + 1}\n" for n in range(80))
    said = describe_result(_figure(text, TableQuery("sum", "V", group_by="C")))
    assert "and 30 more, the smallest being c0: 1." in said


@pytest.mark.parametrize(
    ("text", "total"),
    [
        # A semicolon between the cells: a program that writes decimal commas.
        ("R;V\nN;1.234\nS;12.500\n", "13,734"),
        ("R;V\nN;950\nS;1.234\n", "2,184"),
        # A column of versions doesn't say how the amounts are written.
        ("R;V;P;Version\nN;1.234;1,5;2.0\nS;12.500;2,5;2.0\n", "13,734"),
        ("R,V\nN,1.234\nS,12.500\n", "13.734"),
        ("R\tV\nN\t1,234\nS\t12,500\n", "13,734"),
    ],
)
def test_whole_numbers_with_a_separator_are_read_by_the_rest_of_the_file(
    text: str, total: str
) -> None:
    assert _figure(text, TableQuery("sum", "V")).value == total


def test_numbers_nothing_in_the_file_explains_are_refused() -> None:
    with pytest.raises(TableQueryError, match="a thousand or a decimal"):
        _figure("R\tV\nN\t1.234\nS\t12.500\n", TableQuery("sum", "V"))


@pytest.mark.parametrize(
    ("rows", "total", "left_out"),
    [
        ("Partial,10|Total,25|Partial,5|Total,25", "65", 0),
        ("Partial,10|Total,25|Partial,5", "40", 0),
        ("a,10|b,20|Total,30|c,30|Total,30|Grand Total,60", "60", 3),
        ("a,10|b,20|Subtotal,30|VAT,6|Total,36", "36", 2),
        # The last one counts the first "Total" in: that's a value.
        ("Partial,10|Partial,20|Total,25|Grand Total,55", "55", 1),
        ("Total,7|Partial,10|Total,25|,42", "42", 1),
    ],
)
def test_total_as_a_value_of_the_first_column(rows: str, total: str, left_out: int) -> None:
    text = "Damage,V\n" + rows.replace("|", "\n") + "\n"
    result = _figure(text, TableQuery("sum", "V"))
    assert (result.value, result.total_rows) == (total, left_out)
    assert ("left out" in describe_result(result)) == (left_out > 0)


def _ods(rows: list[list[str | tuple[str, str, str]]]) -> bytes:
    def cell(value: str | tuple[str, str, str]) -> str:
        if isinstance(value, str):
            return f"<table:table-cell><text:p>{value}</text:p></table:table-cell>"
        kind, stored, shown = value
        attribute = "date-value" if kind == "date" else "value"
        return (
            f'<table:table-cell office:value-type="{kind}" office:{attribute}="{stored}">'
            f"<text:p>{shown}</text:p></table:table-cell>"
        )

    names = "".join(
        f' xmlns:{name}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"'
        for name in ("office", "table", "text")
    )
    body = "".join(f"<table:table-row>{''.join(map(cell, row))}</table:table-row>" for row in rows)
    packed = BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(
            "content.xml",
            f"<office:document-content{names}><office:body><office:spreadsheet>"
            f'<table:table table:name="S">{body}</table:table></office:spreadsheet>'
            "</office:body></office:document-content>",
        )
    return packed.getvalue()


def test_an_ods_sheet_adds_up_what_is_stored_not_what_is_shown() -> None:
    data = _ods(
        [
            ["Sales 2026"],
            ["Region", "V", "Price", "Share", "Day"],
            [
                "N",
                ("float", "1234", "1.234"),
                ("currency", "1.111", "1,1 €"),
                ("percentage", "0.255", "26%"),
                ("date", "2026-03-31", "31/03/26"),
            ],
            [
                "S",
                ("float", "12500", "12.500"),
                ("currency", "2.219", "2,2 €"),
                ("percentage", "0.25", "25%"),
                ("date", "2026-04-01", "01/04/26"),
            ],
        ]
    )

    def figure(column: str, *filters: TableFilter) -> str | None:
        query = TableQuery("sum", column, filters=filters)
        return calculate(query, "t.ods", data, make_test_settings()).value

    assert [figure("V"), figure("Price"), figure("Share")] == ["13,734", "€3.33", "50.5%"]
    assert figure("V", TableFilter("Day", "equals", "2026-03-31")) == "1,234"
    # What is indexed stays what the sheet shows, under its title.
    sections = parse_document_bytes("t.ods", data, make_test_settings())
    assert "Sales 2026" in " ".join(section.section for section in sections)
    said = " ".join(section.text for section in sections)
    assert "Region: N; V: 1.234; Price: 1,1 €; Share: 26%; Day: 31/03/26" in said

"""CSV files: which separator, which quotes, and how numbers are written."""

from __future__ import annotations

import pytest

from api.calculation import TableFilter, TableQuery
from api.documents import parse_document_bytes
from api.table_query import TableQueryError, calculate
from tests.factories import make_test_settings


def test_one_long_csv_cell_does_not_fail_the_file() -> None:
    from api.parsers.csv import parse_csv_document

    sections = parse_csv_document("long.csv", "name,notes\nx," + "y" * 200_000 + "\n")
    assert sections and "y" * 1000 in sections[0].text


@pytest.mark.parametrize("line", ["sep=;", '"sep=;"', "SEP=;"])
def test_excels_separator_line_names_the_separator_of_a_csv(line: str) -> None:
    (section,) = parse_document_bytes(
        "a.csv", f"{line}\r\nName;City\r\nAnn;Paris, France\r\nBob;Rome\r\n".encode()
    )
    assert section.text == "Name: Ann; City: Paris, France\nName: Bob; City: Rome"
    # Numbered as Excel shows them: it doesn't show the sep= line.
    assert section.section == "Rows 2-3"


def test_a_csv_cell_quoted_after_a_space_is_one_cell() -> None:
    content = b'Name, Notes, City\nAnn, "Likes tea, coffee", Paris\n'
    (section,) = parse_document_bytes("a.csv", content)
    assert section.text == "Name: Ann; Notes: Likes tea, coffee; City: Paris"


def test_an_ordinary_csv_header_naming_sep_is_a_header() -> None:
    (section,) = parse_document_bytes("a.csv", b"sep,city\n3,Paris\n")
    assert section.text == "sep: 3; city: Paris"


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("Report\n\nA;B\n1,5;2\n2,5;3\n", "A: 1,5; B: 2"),
        ("Umsatz, gesamt\nRegion;Q1\nNord;1,5\nSüd;2,5\n", "Region: Nord; Q1: 1,5"),
        ("A,B\n1;5,2\n2;5,3\n", "A: 1;5; B: 2"),
    ],
)
def test_a_title_line_does_not_hide_a_csv_files_separator(text: str, first: str) -> None:
    rows = [s for s in parse_document_bytes("a.csv", text.encode(), make_test_settings())]
    assert rows[-1].text.splitlines()[0] == first


@pytest.mark.parametrize("separator", ["\t", ";"])
def test_short_last_rows_do_not_hide_the_separator(separator: str) -> None:
    """Its last empty cells gone, a total row made commas in the amounts look steadier."""

    rows = ["Region|Damage|Amount|Date"]
    rows += [f"North|Partial|{1000 + n}.50|2026-01-02".replace("1", "1,", 1) for n in range(6)]
    text = "\n".join([*rows, "Grand Total||9,000.00"]).replace("|", separator)
    first = parse_document_bytes("export.csv", text.encode(), make_test_settings())[0].text
    assert first.startswith("Region: North; Damage: Partial; Amount: 1,000.50; Date: 2026-01-02")


def test_a_thousands_comma_between_semicolons_is_not_a_decimal() -> None:
    """The semicolons alone made 65,829 and 41,318 add up to 107.147, "exact"."""

    query, settings = TableQuery(operation="sum", column="Cost"), make_test_settings()
    with pytest.raises(TableQueryError, match="1,234"):
        calculate(query, "t.csv", b"Name;Cost\nA;65,829\nB;41,318\nC;512\n", settings)
    # What the column itself, or another one, says is still taken.
    for content, total in (
        (b"Name;Cost\nA;65,829\nB;1,5\n", "67.329"),
        (b"Name;Cost;Rate\nA;65,829;0,5\nB;41,318;0,25\n", "107.147"),
        (b"Name;Cost;Rate\nA;65,829;0.5\nB;41,318;0.25\n", "107,147"),
        (b"Name;Cost\nA;65.829\nB;41.318\n", "107,147"),
    ):
        assert calculate(query, "t.csv", content, settings).value == total


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("t.tsv", "Item\tAmount\tUnits\nA\t1.234\t1\nB\tn/a\t2\nC\t2.345\t3\n"),
        ("t.csv", "Item;Amount;Units\nA;65,829;1\nB;n/a;2\nC;12,345;3\n"),
    ],
)
def test_a_condition_on_words_needs_no_way_of_writing_numbers(filename: str, content: str) -> None:
    query = TableQuery("sum", "Units", None, (TableFilter("Amount", "not_equals", "n/a"),), None)
    assert calculate(query, filename, content.encode(), make_test_settings()).value == "4"

"""A register's filters and sorting: no document that fits is ever left out, and one that
can't be compared stays, marked."""

from __future__ import annotations

import random
from decimal import Decimal

import pytest

from api.register_values import FilterError, Notation, amount_readings, date_readings, parse_filter
from api.registers import RegisterRow, RowState, StoredRow, shown_rows

FIELDS = ["rent", "start-date", "Party name"]


def _row(
    name: str, value: str | None, status: str = "found", state: RowState = "read", field: str = "x"
) -> RegisterRow:
    values = ({"field": field, "status": status, "value": value, "sources": []},)
    return RegisterRow(name, state, StoredRow(name, "sha", values), "sha")


# (value, status, state, what "rent >= 30,000 EUR" must say of it), judged by hand: yes, no,
# or ? for one that must be shown and marked.
RENTS: list[tuple[str | None, str, RowState, str]] = [
    ("40,000 EUR", "found", "read", "yes"),
    ("EUR 40.000", "found", "read", "yes"),
    ("€40 000.00", "found", "read", "yes"),
    ("40.000,00 €", "found", "read", "yes"),
    ("30000 EUR", "found", "read", "yes"),
    ("€1.2m", "found", "read", "yes"),
    ("0.5 million EUR", "found", "read", "yes"),
    ("29,999.99 EUR", "found", "read", "no"),
    ("€900", "found", "read", "no"),
    ("(40,000) EUR", "found", "read", "no"),
    ("12.500,00 EUR", "found", "read", "no"),
    # Can't be told, each for its own reason.
    ("45,000 USD", "found", "read", "?"),
    ("20,000 USD", "found", "read", "?"),
    ("20,000", "found", "read", "?"),
    ("40,000 EUR per year", "found", "read", "?"),
    ("approx. 20,000 EUR", "found", "read", "?"),
    ("10,000 to 40,000 EUR", "found", "read", "?"),
    ("KWD 31.500", "found", "read", "?"),
    ("see annex 2", "found", "read", "?"),
    ("", "found", "read", "?"),
    # Not sure to be what the document says.
    ("100 EUR", "unsupported", "read", "?"),
    ("100 EUR", "not_in_source", "read", "?"),
    ("100 EUR", "some_new_status", "read", "?"),
    (None, "not_found", "read", "?"),
    (None, "not_read", "read", "?"),
    # Of an earlier version, or none at all.
    ("100 EUR", "found", "changed", "?"),
    ("100 EUR", "found", "failed", "?"),
    (None, "not_found", "waiting", "?"),
]

# The same for "start-date <= 2026-03-31".
STARTS: list[tuple[str | None, str, RowState, str]] = [
    ("1 March 2026", "found", "read", "yes"),
    ("2026-03-31", "found", "read", "yes"),
    ("March 31st, 2026", "found", "read", "yes"),
    ("31.3.2026", "found", "read", "yes"),
    ("31 mars 2026", "found", "read", "yes"),
    ("March 2026", "found", "read", "yes"),
    ("2025", "found", "read", "yes"),
    ("Monday, 2 March 2026", "found", "read", "yes"),
    ("1 April 2026", "found", "read", "no"),
    ("13/04/2026", "found", "read", "no"),
    ("2027", "found", "read", "no"),
    ("03/04/2026", "found", "read", "?"),  # the 3rd of April or the 4th of March
    ("2026", "found", "read", "?"),
    ("1 May", "found", "read", "?"),
    ("30 days after 1 May 2026", "found", "read", "?"),
    ("on signature", "found", "read", "?"),
    ("1 May 2026", "unsupported", "read", "?"),
    ("1 May 2026", "found", "changed", "?"),
    (None, "not_found", "read", "?"),
]


@pytest.mark.parametrize(
    ("field", "wanted", "cases"),
    [
        ("rent", "rent >= 30,000 EUR", RENTS),
        ("rent", "RENT>=30.000 €", RENTS),
        ("start-date", "start-date <= 2026-03-31", STARTS),
        ("start-date", "start date <= 31 March 2026", STARTS),
        ("start-date", "start-date < 1 April 2026", STARTS),
    ],
)
def test_no_document_that_fits_or_may_fit_is_left_out(
    field: str, wanted: str, cases: list[tuple[str | None, str, RowState, str]]
) -> None:
    rows = [
        _row(f"d{index}.pdf", value, status, state, field)
        for index, (value, status, state, _) in enumerate(cases)
    ]
    shown = {
        each.row.filename: each.uncertain
        for each in shown_rows(rows, [parse_filter(wanted, FIELDS)])
    }
    said = {
        case: "no" if row.filename not in shown else "?" if shown[row.filename] else "yes"
        for case, row in zip(cases, rows, strict=True)
    }
    assert {case: answer for case, answer in said.items() if answer != case[3]} == {}
    # The count that matters: documents wrongly hidden.
    missed = [case for case, answer in said.items() if answer == "no" and case[3] != "no"]
    assert missed == []


def _written(amount: int, style: int) -> str:
    """``amount`` of euros as one of the ways a document writes it."""

    english, german = f"{amount:,}", f"{amount:,}".replace(",", ".")
    return (
        f"{english}.00 EUR",
        f"EUR {german},00",
        f"€{amount}",
        f"{amount} €",
        f"{english.replace(',', ' ')}.50 EUR",
        f"{german} EUR",
        f"{english} EUR",
    )[style]


def test_random_registers_never_lose_a_document() -> None:
    """The expected answer comes from the number written, not from the code that reads it."""

    rng = random.Random(54)
    checked = 0
    for _ in range(300):
        rows, amounts, unsure = [], {}, set()
        for number in range(rng.randint(1, 25)):
            name, amount = f"{number:02}.pdf", rng.randint(1, 2_000_000)
            status = rng.choice(["found"] * 6 + ["unsupported", "not_in_source", "not_found"])
            rows.append(_row(name, _written(amount, rng.randrange(7)), status, field="rent"))
            amounts[name] = amount
            if status != "found":
                unsure.add(name)
        limit = rng.randint(1, 2_000_000)
        operator = rng.choice([">=", "<=", ">", "<"])
        shown = {
            each.row.filename: bool(each.uncertain)
            for each in shown_rows(rows, [parse_filter(f"rent {operator} {limit} EUR", FIELDS)])
        }
        for name, amount in amounts.items():
            fits = amount >= limit if ">" in operator else amount <= limit
            if abs(amount - limit) < 2:
                continue
            checked += 1
            if name in unsure:
                assert shown.get(name) is True
            elif fits:
                assert name in shown, (rows, operator, limit)
            else:
                # Hidden, or kept because "1.234 EUR" could be one euro and a bit.
                assert shown.get(name) is not False
    assert checked > 2000


def test_filters_together_and_text() -> None:
    def row(name: str, party: str | None, rent: str) -> RegisterRow:
        values = (
            {"field": "Party name", "status": "found" if party else "not_found", "value": party},
            {"field": "rent", "status": "found", "value": rent},
        )
        return RegisterRow(name, "read", StoredRow(name, "sha", values), "sha")

    rows = [
        row("a", "Société Générale S.A.", "10 EUR"),
        row("b", "SOCIETE  GENERALE", "99 EUR"),
        row("c", None, "10 EUR"),
        row("d", None, "99 EUR"),
        row("e", "Acme", "10 EUR"),
    ]
    party = parse_filter("party name ~ societe generale", FIELDS)
    assert [(s.row.filename, s.uncertain) for s in shown_rows(rows, [party])] == [
        ("a", ()),
        ("b", ()),
        ("c", ("Party name",)),
        ("d", ("Party name",)),
    ]
    # A document surely over the rent is out, whatever its party.
    both = shown_rows(rows, [party, parse_filter("rent < 50", FIELDS)])
    assert [(s.row.filename, s.uncertain) for s in both] == [("a", ()), ("c", ("Party name",))]
    exact = shown_rows(rows, [parse_filter("party name = ACME", FIELDS)])
    assert [s.row.filename for s in exact] == ["c", "d", "e"]


def test_sorted_by_what_the_values_are_with_the_empty_ones_last_both_ways() -> None:
    values = ["9 EUR", "100 EUR", None, "1.000,50 EUR", "to be agreed", "20 USD", "€45"]
    rows = [_row(str(n), value, field="rent") for n, value in enumerate(values)]

    def order(descending: bool) -> list[str | None]:
        return [
            each.row.stored.values[0]["value"] for each in shown_rows(rows, [], "rent", descending)
        ]

    # Each currency on its own; what is no amount, and what is missing, at the end.
    assert order(False) == ["9 EUR", "€45", "100 EUR", "1.000,50 EUR", "20 USD"] + [
        None,
        "to be agreed",
    ]
    assert order(True)[:5] == ["20 USD", "1.000,50 EUR", "100 EUR", "€45", "9 EUR"]
    assert set(order(True)[5:]) == {None, "to be agreed"}

    dates = ["5 May 2026", "2025-12-31", "March 2026"]
    rows = [_row(str(n), value, field="rent") for n, value in enumerate(dates)]
    assert order(False) == ["2025-12-31", "March 2026", "5 May 2026"]
    names = ["beta", "Alpha", "Émile"]
    rows = [_row(str(n), value, field="rent") for n, value in enumerate(names)]
    assert order(False) == ["Alpha", "beta", "Émile"]


@pytest.mark.parametrize(
    "bad",
    ["rent", "rent >= soon", "deposit = 5", ">= 5", "rent >= ", "rent ~ " + "x" * 400],
)
def test_a_filter_that_cannot_be_used_is_refused(bad: str) -> None:
    with pytest.raises(FilterError):
        parse_filter(bad, FIELDS)


def test_readings() -> None:
    def amounts(text: str, notation: Notation = Notation()) -> list[Decimal]:  # noqa: B008
        return [reading.low for reading in amount_readings(text, notation)]

    assert amounts("1.234 kg") == [Decimal(1234), Decimal("1.234")]
    assert amounts("1.234 kg", Notation(comma=True)) == [Decimal(1234)]
    assert amounts("1,234 kg", Notation(comma=True)) == [Decimal(1234), Decimal("1.234")]
    assert amounts("US$ 500") == [Decimal(500)]
    assert amount_readings("A$ 500", Notation())[0].unit == "AUD"
    for no_date in ("31.02.2026", "1 March", "12/2026/03", "2026-13-01", "x" * 5000):
        assert date_readings(no_date) == []


def test_hostile_values_are_read_quickly() -> None:
    import time

    started = time.perf_counter()
    for piece in ("1 ", "1,", "1.", " ", "March ", "1st", "$", "(", "de ", "2026-"):
        text = piece * 3000
        for part in (text, text[:80], text[:300]):
            date_readings(part)
            amount_readings(part, Notation())
            row = _row("a", part, field="rent")
            shown_rows([row], [parse_filter("rent ~ a", FIELDS)], "rent")
            try:
                parse_filter(part, FIELDS)
            except FilterError:
                pass
    assert time.perf_counter() - started < 2

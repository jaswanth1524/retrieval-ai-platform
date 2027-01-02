"""A question's parts of a year, in the filter of a register.

The replies are the ones gpt-4o-mini and llama3.1:8b gave."""

from __future__ import annotations

import datetime
import json
from typing import Any

import pytest

from api.extraction_types import ExtractionField
from api.question_registers import fitting_rows, plan_from_reply
from api.registers import Register, RegisterRow, StoredRow

FIELDS = ("party", "value", "end date", "automatic renewal", "governing law")
CONTRACTS = {
    "acme": ("Acme", "45,000 EUR", "30 June 2026", "yes", "Ireland"),
    "borg": ("Borg", "12,500 EUR", "31 December 2026", "no", "Germany"),
    "cato": ("Cato", "80,000 EUR", "15 March 2027", "yes", "Ireland"),
    "dora": ("Dora", "52,000 EUR", "1 November 2027", "no", "France"),
    "echo": ("Echo", "9,000 EUR", "30 September 2028", "yes", "Germany"),
    "fern": ("Fern", "61,000 EUR", "20 May 2027", "no", "Ireland"),
    "gale": ("Gale", "30,000 EUR", "10 February 2029", "no", "France"),
}
Condition = tuple[str, str, Any]


def _rows() -> list[RegisterRow]:
    rows = []
    for name, held in CONTRACTS.items():
        values: tuple[dict[str, Any], ...] = tuple(
            {"field": field, "status": "found", "value": value, "sources": []}
            for field, value in zip(FIELDS, held, strict=True)
        )
        rows.append(RegisterRow(name, "read", StoredRow(name, "x", values, 0.0), "x"))
    return rows


def _fitting(question: str, *conditions: Condition) -> str | None:
    """The contracts that fit; None when the question gets its normal answer."""

    fields = tuple(ExtractionField(name, "") for name in FIELDS)
    register = Register("contracts1", "", "Contracts", fields, None, (), 0.0, "")
    filters = [{"field": f, "test": t, "value": v} for f, t, v in conditions]
    raw = json.dumps({"table": "Contracts", "filters": filters, "show": [], "missing": []})
    rows = _rows()
    plan = plan_from_reply(
        raw, question, {"Contracts": (register, rows)}, datetime.date(2027, 1, 2)
    )
    if plan is None:
        return None
    return " ".join(row.filename for row in fitting_rows(rows, plan.filters)[0])


END = "end date"


@pytest.mark.parametrize(
    ("question", "conditions", "wanted"),
    [
        (
            "Which contracts end in the first quarter of 2027?",
            [(END, ">=", "2027-01-01"), (END, "<=", "2027-03-31")],
            "cato",
        ),
        ("Which contracts end in the first quarter of 2027?", [(END, "=", "2027-03-15")], "cato"),
        ("Which contracts end in Q2 2027?", [(END, ">=", "2027-04-01")], "fern"),
        (
            "Which contracts end in the first half of 2027?",
            [(END, "<=", "2027-06-30")],
            "cato fern",
        ),
        (
            "Which contracts end in the second half of 2027 or later?",
            [(END, ">=", "2027-07-01")],
            "dora echo gale",
        ),
        (
            "Which contracts end in the second half of 2027 or later?",
            [(END, ">=", "2027-07")],
            None,
        ),
    ],
)
def test_a_quarter_is_its_own_three_months(
    question: str, conditions: list[Condition], wanted: str | None
) -> None:
    assert _fitting(question, *conditions) == wanted

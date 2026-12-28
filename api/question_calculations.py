"""SPREADSHEET_CALCULATIONS: a question that asks for a calculation over a spreadsheet
("What is the total of Q1 for the North region?") gets it from every row of the sheet,
where the answer's passages hold a few.

The model never writes a formula: it is shown the sheets' real columns and fills in one
small request (``TableQuery``), which ``table_query`` checks and works out. An unclear
reply, a column that isn't there or rows that don't exist mean the normal answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, cast, get_args

from api.calculation import (
    MAX_FILTERS,
    NAME_MAX_CHARS,
    FilterTest,
    Operation,
    TableFilter,
    TableQuery,
)
from api.llm import ChatGenerator, ChatMessage
from api.settings import AppSettings
from api.table_query import SheetColumns
from api.whole_text import loads_whole

# Words a question asking for a calculation has: worth reading the file and asking the
# model, which still says whether it is one.
_ASKS_RE = re.compile(
    r"\b(?:totals?|sum(?:med|s)?|add(?:ed|s)?\s+up|together|altogether"
    r"|in\s+all|combined|overall|averages?|mean"
    r"|how\s+(?:many|much|often|frequently)|number\s+of|count|highest|lowest|largest|smallest|biggest|most|least"
    r"|max(?:imum)?|min(?:imum)?|cheapest|top|per|each|by"
    r"|summe|gesamt\w*|insgesamt|durchschnitt\w*|wie\s+viele?|h[öo]chste\w*|niedrigste\w*"
    r"|total\w*|somme|moyenne|combien|promedio|media|cu[áa]nt[oa]s?|suma)\b",
    re.IGNORECASE,
)


def asks_for_calculation(question: str) -> bool:
    return _ASKS_RE.search(question) is not None


SYSTEM_PROMPT = """\
You decide whether a question needs one calculation over the rows of a spreadsheet, and \
if so describe that calculation. You never work it out yourself.

Reply with one JSON object and nothing else.
- When the question needs no calculation over rows (it asks about one row, a rule, a \
definition, or something the columns don't hold): {"calculate": false}
- Otherwise: {"calculate": true, "sheet": ..., "operation": ..., "column": ..., \
"filters": [...], "group_by": ...}

operation: "sum", "average", "min", "max" or "count" (how many rows). "How many" of \
something that has a column of quantities is the "sum" of that column.
column: the column to take it of. null only for "count".
filters: only conditions the question states, each {"column", "test", "value"}. test is \
"equals", "not_equals", "contains", "greater", "greater_or_equal", "less" or \
"less_or_equal". Write a value as the column's examples do; a date as YYYY-MM-DD. A \
month or a year in a column of dates needs two conditions, its start and its end. [] when \
the question asks about all rows.
group_by: a column to give one result for each value of ("per region", "which region has \
the highest total"), else null.
Copy sheet and column names exactly from the list. Never invent one."""

_EXAMPLE_SHEETS = (
    SheetColumns(
        "Orders",
        (
            ("Customer", ("Acme", "Birch")),
            ("Country", ("France", "Spain")),
            ("Item", ("Pump", "Valve")),
            ("Quantity", ("2", "10")),
            ("Shipped", ("2025-03-01", "2025-04-12")),
            ("Amount", ("120.5", "80")),
        ),
        rows=240,
    ),
)
_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "What did customers in Spain order in total?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Amount",
            "filters": [{"column": "Country", "test": "equals", "value": "Spain"}],
            "group_by": None,
        },
    ),
    (
        "How many orders shipped in April 2025?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count",
            "column": None,
            "filters": [
                {"column": "Shipped", "test": "greater_or_equal", "value": "2025-04-01"},
                {"column": "Shipped", "test": "less", "value": "2025-05-01"},
            ],
            "group_by": None,
        },
    ),
    (
        "How many valves were ordered?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Quantity",
            "filters": [{"column": "Item", "test": "equals", "value": "Valve"}],
            "group_by": None,
        },
    ),
    (
        "How many French orders do we have?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count",
            "column": None,
            "filters": [{"column": "Country", "test": "equals", "value": "France"}],
            "group_by": None,
        },
    ),
    ("How much notice must a customer give to cancel an order?", {"calculate": False}),
    (
        "Which customer ordered the most?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Amount",
            "filters": [],
            "group_by": "Customer",
        },
    ),
)
# A sheet with no column of quantities, where "how many" counts rows; a "how many" that is
# no count; and a question that repeats the file's name. Without the three, llama3.1:8b
# called "How many lathes are in the workshop inventory?" no calculation and "How many
# people may use a laser cutter?" one, and both it and qwen2.5 took "the workshop
# machines" for a condition, on a type they made up (the figure was wrong, not missing).
_LIST_SHEETS = (
    SheetColumns(
        "Vans",
        (
            ("Plate", ("KX21", "LB07")),
            ("Body", ("Tipper", "Flatbed", "Minibus")),
            ("Depot", ("Hull", "Leith")),
        ),
        rows=120,
    ),
)
_LIST_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("How many passengers may a minibus carry?", {"calculate": False}),
    (
        "How many tippers are there?",
        {
            "calculate": True,
            "sheet": "Vans",
            "operation": "count",
            "column": None,
            "filters": [{"column": "Body", "test": "equals", "value": "Tipper"}],
            "group_by": None,
        },
    ),
    (
        "How many depot vans do we have?",
        {
            "calculate": True,
            "sheet": "Vans",
            "operation": "count",
            "column": None,
            "filters": [],
            "group_by": None,
        },
    ),
)

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# What the prompt shows of a large workbook.
_MAX_SHEETS = 8
_MAX_COLUMNS = 40
_MAX_COLUMN_CHARS = 6000


def _described(sheets: Sequence[SheetColumns]) -> str:
    lines: list[str] = []
    room = _MAX_COLUMN_CHARS
    for sheet in sheets[:_MAX_SHEETS]:
        lines.append(f"Sheet {json.dumps(sheet.sheet, ensure_ascii=False)} ({sheet.rows} rows):")
        for name, samples in sheet.columns[:_MAX_COLUMNS]:
            shown = ", ".join(json.dumps(sample, ensure_ascii=False) for sample in samples)
            line = f"- {json.dumps(name, ensure_ascii=False)}, for example {shown}"
            room -= len(line)
            if room < 0:
                return "\n".join(lines)
            lines.append(line)
    return "\n".join(lines)


def _asked(filename: str, sheets: Sequence[SheetColumns], question: str) -> str:
    name = json.dumps(filename, ensure_ascii=False)
    return f"File {name}\n{_described(sheets)}\n\nQuestion: {question.strip()}"


def plan_calculation(
    question: str,
    filename: str,
    sheets: Sequence[SheetColumns],
    generator: ChatGenerator,
    settings: AppSettings,
) -> TableQuery | None:
    """The calculation ``question`` asks for, as the model filled it in; None when it
    says there is none, or its reply isn't one."""

    messages: list[ChatMessage] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for name, shown, examples in (
        ("orders-2025.xlsx", _EXAMPLE_SHEETS, _EXAMPLES),
        ("depot-vans.xlsx", _LIST_SHEETS, _LIST_EXAMPLES),
    ):
        for example, reply in examples:
            messages.append({"role": "user", "content": _asked(name, shown, example)})
            messages.append({"role": "assistant", "content": json.dumps(reply)})
    messages.append({"role": "user", "content": _asked(filename, sheets, question)})
    raw = generator.complete(
        messages,
        settings.model_copy(
            update={
                "llm_temperature": 0.0,
                "llm_max_tokens": int(settings.spreadsheet_calculations_max_tokens),
            }
        ),
    )
    query = query_from_reply(raw)
    if query is not None and any(_made_up(each.value, question) for each in query.filters):
        return None
    if query is not None and _largest_total(query, question):
        return replace(query, operation="sum")
    return query


_LARGEST_RE = r"(?:highest|largest|biggest|greatest|most|top|lowest|smallest|least)"
_TOTAL_RE = r"(?:totals?|altogether|combined)"
_LARGEST_TOTAL_RE = re.compile(
    rf"\b{_LARGEST_RE}\b[^,;.?!]*\b{_TOTAL_RE}\b|\b{_TOTAL_RE}\b[^,;.?!]*\b{_LARGEST_RE}\b",
    re.IGNORECASE,
)


def _largest_total(query: TableQuery, question: str) -> bool:
    """Whether a largest (or smallest) value of each group was asked for where the
    question is about their totals. "Which region had the largest Q1 in total?":
    llama3.1:8b took each region's largest row, and answered 800 for a total of 1,300.
    Not where the column is itself a total ("the highest order total per region")."""

    return (
        query.operation in ("max", "min")
        and query.group_by is not None
        and not re.search(rf"\b{_TOTAL_RE}\b", query.column or "", re.IGNORECASE)
        and _LARGEST_TOTAL_RE.search(question) is not None
    )


def _made_up(value: str, question: str) -> bool:
    """Whether a condition names a code ("M-10") the question doesn't. Asked how often a
    band saw is serviced, llama3.1:8b counted the rows of assets like "M-10" and answered
    15; words are left alone, since "French" is rightly looked for as "France"."""

    def bare(text: str) -> str:
        return re.sub(r"[\W_]+", "", text).casefold()

    codes = [
        word
        for word in value.split()
        if re.search(r"[^\W\d_]", word) and re.search(r"\d", word) and not _DATE_RE.match(word)
    ]
    return any(bare(code) not in bare(question) for code in codes)


def query_from_reply(raw: str) -> TableQuery | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = loads_whole(raw[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("calculate") is not True:
        return None
    if data.get("operation") not in get_args(Operation):
        return None
    operation = cast(Operation, data["operation"])
    filters = data.get("filters") or []
    if not isinstance(filters, list) or len(filters) > MAX_FILTERS:
        return None
    read = [_filter(each) for each in filters]
    if any(each is None for each in read):
        # One condition misread would answer another question.
        return None
    column = _name(data.get("column"))
    if column is None and operation != "count":
        return None
    return TableQuery(
        operation=operation,
        column=column,
        sheet=_name(data.get("sheet")),
        filters=tuple(each for each in read if each is not None),
        group_by=_name(data.get("group_by")),
    )


def _filter(data: object) -> TableFilter | None:
    if not isinstance(data, Mapping):
        return None
    column, test, value = _name(data.get("column")), data.get("test"), data.get("value")
    if isinstance(value, int | float) and not isinstance(value, bool):
        value = str(value)
    if column is None or test not in get_args(FilterTest) or not isinstance(value, str):
        return None
    if not value.strip() or max(len(column), len(value)) > NAME_MAX_CHARS:
        return None
    return TableFilter(column, cast(FilterTest, test), value)


def _name(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None

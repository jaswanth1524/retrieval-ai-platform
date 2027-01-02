"""SPREADSHEET_CALCULATIONS: a question that asks for a calculation over a spreadsheet
("What is the total of Q1 for the North region?") gets it from every row of the sheet,
where the answer's passages hold a few.

The model never writes a formula: it is shown the sheets' real columns and fills in one
small request (``TableQuery``), which ``table_query`` checks and works out. An unclear
reply, a column that isn't there or rows that don't exist mean the normal answer.
"""

from __future__ import annotations

import datetime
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
    Period,
    TableFilter,
    TableQuery,
)
from api.calculation_asks import (
    as_asked,
    as_difference,
    asks_for_more,
    for_each_named,
    joined_as_asked,
)
from api.llm import ChatGenerator, ChatMessage
from api.question_ranks import asked_place, asks_for_difference, asks_for_share
from api.settings import AppSettings
from api.sheet_words import samples as samples_of
from api.sheet_words import singular, singulars
from api.table_query import SheetColumns, in_period, looks_like_a_date
from api.whole_text import loads_whole

# Words a question asking for a calculation has: worth reading the file and asking the
# model, which still says whether it is one.
_ASKS_RE = re.compile(
    r"\b(?:totals?|sum(?:med|s)?|add(?:ed|s)?\s+up|together|altogether"
    r"|in\s+all|combined|overall|averages?|mean|median"
    r"|how\s+(?:many|much|often|frequently)|number\s+of|count|highest|lowest|largest|smallest|biggest"
    r"|greatest|busiest|most|least|fewest|heaviest|lightest|longest|shortest"
    r"|max(?:imum)?|min(?:imum)?|cheapest|top|per|each|by"
    r"|summe|gesamt\w*|insgesamt|durchschnitt\w*|wie\s+viele?|h[öo]chste\w*|niedrigste\w*"
    r"|meisten|wenigsten|gr[öo](?:ß|ss)te\w*|kleinste\w*|le\s+(?:plus|moins)\s+d(?=[e'’])e?"
    r"|total\w*|somme|moyenne|m[ée]diane|combien|promedio|media|mediana|cu[áa]nt[oa]s?|suma)\b",
    re.IGNORECASE,
)


# "The monthly storage fee" is what a rule says, not a figure per month.
_RATE_RE = re.compile(
    r"\b(?:monthly|quarterly|yearly|annual)\s+(?:[\w-]+\s+){0,3}?"
    r"(?:fee|charge|price|cost|rent|rate|limit|allowance|subscription|salary|wage|premium)\b",
    re.IGNORECASE,
)


# "The most a project may ask for" is a rule too: a sheet of what was asked for doesn't say
# it, and llama3.1:8b took its largest row. Not the month of May, "can you tell me ...",
# "the highest you can find" or a can of paint.
_EXTREME_RE = re.compile(
    r"\b(?:most|least|highest|lowest|largest|smallest|biggest|greatest|longest|shortest"
    r"|heaviest|lightest|cheapest|max(?:imum)?|min(?:imum)?)\b",
    re.IGNORECASE,
)
_ALLOWED_RE = re.compile(
    r"\b(?:allowed|permitted|must"
    r"|(?<!\bin )(?<!\bof )(?<!\bfor )(?<!\bby )(?<!\band )(?<!\bsince )(?<!\buntil )(?<!\blast )"
    r"may\s+[a-z]"
    r"|can\s+(?!(?:you|of|in|on|at|from|with)\b"
    r"|(?:i\s+|we\s+)?(?:find|see|tell|give|show|get|calculate|work|add)\b)[a-z])"
)


def asks_for_calculation(question: str) -> bool:
    if (found := _EXTREME_RE.search(question)) and _ALLOWED_RE.search(question, found.end()):
        return False
    asked = _RATE_RE.sub(" ", question)
    return (
        bool(_ASKS_RE.search(asked) or _PERIOD_RE.search(asked))
        or _asks_which_date(asked)
        or asks_for_more(asked)
    )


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

# Told only to a question with the word: in the prompt of every question, these few lines
# had llama3.1:8b add "Status is Paid" to two questions it had answered right.
_MEDIAN_RE = re.compile(r"\bm[eé]dian\w*", re.IGNORECASE)
_MEDIAN_RULE = 'operation may also be "median", when the question asks for the median.'
# "How many different customers": not how many rows they have. The word stands before what
# is counted, or after it in French, Spanish and the like; "orders from different
# customers" are orders.
_DIFFERENT_RE = re.compile(
    r"\b(?:how\s+many|number\s+of|count(?:ing)?)\s+(?:the\s+|of\s+the\s+)?"
    r"(?:different|distinct|unique)\s+(?:(?:kinds|types|sorts)\s+of\s+)?(?P<en>[^\W\d_][\w-]*(?:\s+[^\W\d_][\w-]*)?)"
    r"|\bwie\s*viele\s+(?:verschiedene|unterschiedliche)\s+(?P<de>[^\W\d_][\w-]*)"
    r"|\b(?:combien\s+de|cu[áa]nt[oa]s|quant[oaie]s?)\s+(?P<ro>[^\W\d_][\w-]*)\s+"
    r"(?:diff[ée]rent[es]*|distinct[eos]*|diferentes|distint[oa]s|divers[ie]|differenti)\b",
    re.IGNORECASE,
)
_DIFFERENT_RULE = """\
operation may also be "count_distinct": how many different values a column has. Use it, not \
"count", when the question asks how many different (distinct, unique) ones there are; \
column is the column that holds them."""
_DIFFERENT_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "How many different customers ordered a pump?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count_distinct",
            "column": "Customer",
            "filters": [{"column": "Item", "test": "equals", "value": "Pump"}],
            "group_by": None,
        },
    ),
)
# A result per period, not a length of time: with the lines for "How many quarters does the
# programme last?", llama3.1:8b took the highest value of a column for the answer.
_PERIOD_RE = re.compile(
    r"\b(?:(?:which|what|per|each|every|by|all|across|between)\s+(?:the\s+|calendar\s+)?"
    r"(?:month|quarter|year)s?|monthly|quarterly|yearly|annual(?:ly)?"
    r"|(?:pro|je|jede[mnrs]?|welche[mnrs]?|nach)\s+(?:monat|quartal|jahr)\w*"
    r"|(?:monat|quartals|viertelj[äa]hr|j[äa]hr)lich\w*"
    r"|(?:par|chaque|quel(?:le)?)\s+(?:mois|trimestre|an(?:n[ée]e)?)|mensuel\w*|annuel\w*"
    r"|(?:por|cada|qu[ée]|qual|per|ogni|quale)\s+(?:mes|m[êe]s|mese|trimestre|a[ñn]o|anno)"
    r"|mensual\w*|mensal\w*|mensile|mensili)\b",
    re.IGNORECASE,
)
_PERIOD_RULE = """\
When the question asks for one result per month, quarter or year ("per month", "which \
quarter"), group_by is the column of dates and one more field, "group_by_period", is \
"month", "quarter" or "year"; filters stays [] unless the question names a date. A \
question about one month or one year is two conditions, without it."""
_PERIOD_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("What does the yearly service contract for a pump cost?", {"calculate": False}),
    (
        "In which month did we sell the most?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Amount",
            "filters": [],
            "group_by": "Shipped",
            "group_by_period": "month",
        },
    ),
    (
        "How many orders shipped each year?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count",
            "column": None,
            "filters": [],
            "group_by": "Shipped",
            "group_by_period": "year",
        },
    ),
)

# The place itself is read from the question (``calculation_asks``).
_PLACE_RULE = """\
A question about the second or third highest (lowest, largest ...), or about the top or \
bottom few, is a calculation too. Fill it in as for the single highest: "max" or "min" of \
the column for the values of single rows, "sum" or "average" when the question wants them \
together. When people, places or things are ranked by their totals, operation is "sum" and \
group_by is their column. Which place is meant needs no field."""
_PLACE_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "What was the amount of the second largest order from Spain?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "max",
            "column": "Amount",
            "filters": [{"column": "Country", "test": "equals", "value": "Spain"}],
            "group_by": None,
        },
    ),
    (
        "Which customer bought the third most?",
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
_SHARE_RULE = """\
A percentage or a share of the rows, or of a total, is a calculation too: "count" for a \
share of the rows, "sum" of a column for a share of its total. filters describes the part \
whose share is asked for, with every condition the question states. For the share of each \
of several, group_by is their column. A percentage that a rule sets is no calculation."""
_SHARE_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "What percentage of the orders from Spain were for valves?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count",
            "column": None,
            "filters": [
                {"column": "Country", "test": "equals", "value": "Spain"},
                {"column": "Item", "test": "equals", "value": "Valve"},
            ],
            "group_by": None,
        },
    ),
    (
        "What share of the total amount came from Acme?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Amount",
            "filters": [{"column": "Customer", "test": "equals", "value": "Acme"}],
            "group_by": None,
        },
    ),
    ("What percentage is added to an invoice that is paid late?", {"calculate": False}),
)
_DIFFERENCE_RULE = """\
How far two results are apart is a calculation too. Between two values of one column \
(two countries, two months): group_by is that column and one more field, "difference", is \
the two values, as the column's examples write them; filters doesn't name them. With a \
column of dates, "group_by_period" is "month", "quarter" or "year" and the two values are \
like "2025-03", "2025-Q1" or "2025". Between the highest and the lowest value of a column: \
operation is "range" and there is no "difference". Two rules, fees or definitions are no \
calculation."""
_DIFFERENCE_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "How much more did customers in Spain order than those in France?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "sum",
            "column": "Amount",
            "filters": [],
            "group_by": "Country",
            "difference": ["Spain", "France"],
        },
    ),
    (
        "What is the difference in the number of orders between March and April 2025?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "count",
            "column": None,
            "filters": [],
            "group_by": "Shipped",
            "group_by_period": "month",
            "difference": ["2025-03", "2025-04"],
        },
    ),
    (
        "What is the difference between the largest and the smallest amount?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "range",
            "column": "Amount",
            "filters": [],
            "group_by": None,
        },
    ),
    ("What is the difference between a pump and a valve?", {"calculate": False}),
)

# The latest or the earliest date of a column. "How long does the course last?" is a length
# of time, and "the last page" no date.
_WHICH_DATE_RE = re.compile(
    r"\b(?:when|(?:what|which)\s+(?:date|day)|dates?\s+of|how\s+recently|how\s+long\s+ago)\b"
    r"[^?!;]*\b(?:last|latest|first|earliest|(?:most|least)\s+recent(?:ly)?|newest|oldest)\b"
    r"|\b(?:latest|earliest|newest|oldest|(?:most|least)\s+recent(?:ly)?|longest\s+ago)\b"
    r"|\bwann\b[^?!;]*\b(?:zuletzt|zuerst|letzte\w*|erste\w*)\b"
    r"|\bquand\b[^?!;]*\b(?:derni[èe]re?\w*|premi[èe]re?\w*)\b"
    r"|\bcu[áa]ndo\b[^?!;]*\b(?:[úu]ltim\w*|primer\w*)\b",
    re.IGNORECASE,
)
# When something is due or allowed is a rule: the columns hold what happened. "In May" is
# the month, and "the latest due date" can be a column's.
_WHEN_BY_RULE_RE = re.compile(r"\b(?:due(?!\s+dates?\b)|should|must|(?<!in )may|can|allowed)\b")
_WHICH_DATE_RULE = """\
The last (latest, most recent) date is "max" of the column of dates, the first (earliest, \
oldest) is "min". How long something lasts, or when something is due or allowed, is no \
calculation."""
_WHICH_DATE_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "When was the last pump shipped?",
        {
            "calculate": True,
            "sheet": "Orders",
            "operation": "max",
            "column": "Shipped",
            "filters": [{"column": "Item", "test": "equals", "value": "Pump"}],
            "group_by": None,
        },
    ),
    ("When is the first payment for an order due?", {"calculate": False}),
)


def _asks_which_date(question: str) -> bool:
    found = _WHICH_DATE_RE.search(question)
    # From there on: "can you tell me when the last inspection was?" asks for the date.
    return found is not None and not _WHEN_BY_RULE_RE.search(question, found.start())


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

    by_period = _PERIOD_RE.search(question) is not None
    by_date = _asks_which_date(question)
    different = _DIFFERENT_RE.search(question) is not None
    differing = asks_for_difference(question)
    placed = asked_place(question) is not None
    share = asks_for_share(question)
    rules = [SYSTEM_PROMPT]
    if _MEDIAN_RE.search(question):
        rules.append(_MEDIAN_RULE)
    if by_period:
        rules.append(_PERIOD_RULE)
    if by_date:
        rules.append(_WHICH_DATE_RULE)
    if different:
        rules.append(_DIFFERENT_RULE)
    if placed:
        rules.append(_PLACE_RULE)
    if share:
        rules.append(_SHARE_RULE)
    if differing:
        rules.append(_DIFFERENCE_RULE)
    messages: list[ChatMessage] = [{"role": "system", "content": "\n".join(rules)}]
    for name, shown, examples in (
        (
            "orders-2025.xlsx",
            _EXAMPLE_SHEETS,
            _EXAMPLES
            + _PERIOD_EXAMPLES * by_period
            + _WHICH_DATE_EXAMPLES * by_date
            + _DIFFERENT_EXAMPLES * different
            + _PLACE_EXAMPLES * placed
            + _SHARE_EXAMPLES * share
            + _DIFFERENCE_EXAMPLES * differing,
        ),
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
    if query is None or (query.operation == "median" and not _MEDIAN_RE.search(question)):
        return None
    sheet = _sheet_of(query, sheets)
    if differing:
        return as_difference(query, question, sheet)
    planned = _planned(query, question, sheet)
    asked = None if planned is None else as_asked(planned, question, sheet)
    if asked is not None:
        asked = for_each_named(asked, question, sheet)
    return asked if asked is not None and joined_as_asked(asked, question, sheet) else None


def _planned(query: TableQuery, question: str, sheet: SheetColumns | None) -> TableQuery | None:
    """``query`` with what the question says about its groups, months and years."""

    counted = _of_different(query, question, sheet)
    if counted is None:
        return None
    query = counted
    asked = _by_the_asked_period(_of_totals(query, question, sheet), question, sheet)
    if asked is None:
        return None
    query = asked
    if query.group_by_period is not None:
        query = replace(query, group_by_period=_asked_period(question) or query.group_by_period)
    period = query.group_by_period or _asked_period(question)
    samples = samples_of(sheet, query.group_by)
    if period is not None and samples and _written_as(period, samples):
        # The column holds the months already: nothing to put together.
        query = _over_every_group(replace(query, group_by_period=None), question)
        return _of_the_named_year(query, question, samples)
    return _within_the_year(_over_every_group(query, question), question)


def _sheet_of(query: TableQuery, sheets: Sequence[SheetColumns]) -> SheetColumns | None:
    if query.sheet is None:
        return sheets[0] if len(sheets) == 1 else None
    named = [each for each in sheets if each.sheet.casefold() == query.sheet.casefold()]
    return named[0] if len(named) == 1 else None


# "January", "Feb 2025", "2025-03", "03/2025"; "Q1", "2025-Q1", "Quarter 1"; "2025", "FY24/25".
_YEAR = r"(?:19|20)\d{2}"
_MONTH_NAME = (
    r"(?:jan|feb|f[ée]v|m[aä]r|apr|avr|abr|may|mai|mag|jun|jui|giu|jul|lug|aug|ao[uû]|ago|sep|set"
    r"|oct|okt|ott|out|nov|dec|d[ée]c|dez|dic|ene|gen)[^\W\d_]*\.?"
)
_WRITTEN_RES: dict[Period, re.Pattern[str]] = {
    "month": re.compile(
        rf"{_MONTH_NAME}(?:[\s/,'-]*(?:{_YEAR}|\d{{2}}))?|{_YEAR}[\s/-]+{_MONTH_NAME}"
        rf"|{_YEAR}[-/.](?:0[1-9]|1[0-2])|(?:0?[1-9]|1[0-2])[-/.]{_YEAR}",
        re.IGNORECASE,
    ),
    "quarter": re.compile(
        rf"(?:{_YEAR}[\s/-]*)?(?:[qt]\s?[1-4]|quarter\s?[1-4]|[1-4](?:st|nd|rd|th)\s+quarter)"
        rf"(?:[\s/,'-]*(?:{_YEAR}|\d{{2}}))?",
        re.IGNORECASE,
    ),
    "year": re.compile(rf"(?:fy|cy)?\s?{_YEAR}(?:/\d{{2,4}})?", re.IGNORECASE),
}


def _written_as(period: Period, samples: Sequence[str]) -> bool:
    """Whether a column holds months (or quarters, or years) as such, not dates."""

    return bool(samples) and all(_WRITTEN_RES[period].fullmatch(cell) for cell in samples)


def _period_columns(sheet: SheetColumns, period: Period) -> list[tuple[str, Period | None]]:
    """The columns that say a row's ``period``, each with what its cells are put together
    by: None where they hold it already."""

    found: list[tuple[str, Period | None]] = []
    for name, _ in sheet.columns:
        samples = samples_of(sheet, name)
        if _written_as(period, samples):
            found.append((name, None))
        elif samples and all(looks_like_a_date(cell) for cell in samples):
            found.append((name, period))
    return found


_LARGEST_RE = r"(?:highest|largest|biggest|greatest|most|top|lowest|smallest|least)"
_TOTAL_RE = r"(?:totals?|altogether|combined)"
_LARGEST_TOTAL_RE = re.compile(
    rf"\b{_LARGEST_RE}\b[^,;.?!]*\b{_TOTAL_RE}\b|\b{_TOTAL_RE}\b[^,;.?!]*\b{_LARGEST_RE}\b",
    re.IGNORECASE,
)


# "The most parcels" are a depot's together, where "the highest" can be one row's. Not
# "at least", "the most expensive", "costs the most" or "the most in one order".
_MOST_RE = re.compile(
    r"(?<!\bat )\b(?:most|least|fewest|busiest)\b(?!\s+(?:expensive|costly|highly|recent(?:ly)?)\b)"
    r"|\b(?:meisten|wenigsten)\b|\ble\s+(?:plus|moins)\s+d[e'’]",
    re.IGNORECASE,
)
_OF_ONE_ROW_RE = re.compile(
    r"\b(?:single|individual|one|once|einzeln\w*|einzig\w*|seule?)\b"
    r"|\b(?:costs?|weigh(?:s|ed)?|scor(?:es?|ed)|lasts?|lasted)\s+(?:\w+\s+)?the\s+(?:most|least)\b"
    r"|\b(?:kost(?:et|en|eten?)|wiegt|wiegen|wog(?:en)?|dauer(?:t|n|ten?))\b[^,;.?!]*\bam\s+(?:meisten|wenigsten)\b"
    r"|\b(?:co[ûu]t|p[èe]s|dur)(?:e|ent|ait|aient|é)\s+le\s+(?:plus|moins)\b",
    re.IGNORECASE,
)
# What adding up says nothing about.
_MEASURE_RE = re.compile(
    r"%|\b(?:unit|per|prices?|preis\w*|prix|precio|prezzo|rates?|ratings?|scores?|grades?|levels?"
    r"|temperatur\w*|age|height|weight|width|length|depth|speed|distance|percent\w*|ratio"
    r"|average|avg|mean|median|max(?:imum)?|min(?:imum)?)\b",
    re.IGNORECASE,
)
_WHICH_RE = re.compile(
    r"\b(?:which|what|welche[rsnm]?|quel(?:le)?s?)\s+([^\W\d_][\w-]*(?:\s+[^\W\d_][\w-]*)?)",
    re.IGNORECASE,
)


def _of_totals(query: TableQuery, question: str, sheet: SheetColumns | None) -> TableQuery:
    """The sum of each group where the model took its largest (or smallest) row and the
    question is about their totals. "Which region had the largest Q1 in total?":
    llama3.1:8b answered 800 for a total of 1,300. "Which meter used the least energy?":
    it and gpt-4o-mini took the smallest single reading, llama3.1:8b without a group. Not
    where the column is itself a total ("the highest order total per region")."""

    if query.operation not in ("max", "min"):
        return query
    if re.search(rf"\b{_TOTAL_RE}\b", query.column or "", re.IGNORECASE):
        return query
    if _LARGEST_TOTAL_RE.search(question) is None and (
        _MOST_RE.search(question) is None
        or _OF_ONE_ROW_RE.search(question) is not None
        or _MEASURE_RE.search(query.column or "") is not None
        or any("%" in cell or looks_like_a_date(cell) for cell in samples_of(sheet, query.column))
    ):
        return query
    if query.group_by is not None:
        return replace(query, operation="sum")
    grouped = _asked_group(query, question, sheet)
    return query if grouped is None else replace(grouped, operation="sum")


def _asked_group(query: TableQuery, question: str, sheet: SheetColumns | None) -> TableQuery | None:
    """``query`` for each "month" of "which month ...", when one column says it and several
    rows can share it. (With a row for each customer, the largest row is the answer, and
    says more than a total does.)"""

    if sheet is None:
        return None
    for noun in _WHICH_RE.findall(question):
        words = noun.casefold().split()
        for asked in (" ".join(words), words[0]):
            named = [
                name
                for name, _ in sheet.columns
                if singular(name) == singular(asked) and name != query.column
            ]
            if len(named) == 1 and named[0] in sheet.repeated:
                return replace(query, group_by=named[0])
    period = _asked_period(question)
    said = _period_columns(sheet, period) if period is not None else []
    if len(said) != 1:
        return None
    (name, by) = said[0]
    if by is None and name not in sheet.repeated:
        return None
    return replace(query, group_by=name, group_by_period=by)


def _of_different(
    query: TableQuery, question: str, sheet: SheetColumns | None
) -> TableQuery | None:
    """How many different values, when that is what was asked, of the column the question
    names, whatever the model took; None when it names none: in a sheet without customers,
    "how many different customers" was the number of its orders. As with the median, one
    nobody asked for is no calculation."""

    found = _DIFFERENT_RE.search(question)
    if found is None:
        return None if query.operation == "count_distinct" else query
    first, *after = (found["en"] or found["de"] or found["ro"]).split()
    # "Loyal customers", but not "customers order".
    asked = [first, *(word for word in after if singular(word) != word.casefold())]
    names = [name for name, _ in sheet.columns] if sheet is not None else []
    for said in (" ".join([first, *after]), *asked):
        named = [name for name in names if singulars(name) & singulars(said)]
        if len(named) == 1:
            query = replace(query, operation="count_distinct", column=named[0])
            break
    else:
        # "Sales reps" in a column "Rep": the model's own choice, if the two share a word.
        column = query.column if query.operation == "count_distinct" else None
        if column is None or not any(
            singulars(part) & singulars(word)
            for part in re.findall(r"[^\W_]+", column)
            for word in asked
        ):
            return None
    # "How many customers", for each customer, is one each.
    return replace(query, group_by=None) if query.group_by == query.column else query


def _by_the_asked_period(
    query: TableQuery, question: str, sheet: SheetColumns | None
) -> TableQuery | None:
    """With the group a question per month (quarter, year) asks for, where the model left it
    out: "the monthly revenue of the North region" came back from gpt-4o-mini and
    llama3.1:8b as the total of all months. None when the sheet says it in two columns."""

    period = _asked_period(_RATE_RE.sub(" ", question))
    if period is None or sheet is None or query.group_by is not None:
        return query
    if query.operation in ("max", "min") and re.search(
        rf"\b(?:which|what)\s+(?:calendar\s+)?{period}\b", question, re.IGNORECASE
    ):
        return query  # the largest row says its own month
    if re.search(rf"\b(?:{period}|annual)", query.column or "", re.IGNORECASE):
        return query  # "Monthly charge" is a column
    said = _period_columns(sheet, period)
    names = {name for name, _ in said}
    dated = [each for each in query.filters if each.column in names]
    if not said or any(each.test == "equals" for each in dated) or _in_one_period(dated, period):
        return query
    if len(said) > 1 or query.operation in ("average", "median"):
        # An average over the rows is no "average monthly revenue".
        return None
    (name, by) = said[0]
    return replace(query, group_by=name, group_by_period=by)


def _of_the_named_year(
    query: TableQuery, question: str, samples: Sequence[str]
) -> TableQuery | None:
    """A result per month as the column writes them, over the year the question names; None
    when nothing says which rows are of it: every January would be added up."""

    years = set(_YEAR_RE.findall(question))
    if not years or any(_YEAR_RE.search(each.value) for each in query.filters):
        return query
    if len(years) > 1 or _OPEN_RANGE_RE.search(question) or query.group_by is None:
        return None
    if not all(re.search(_YEAR, cell) for cell in samples):
        return None
    return replace(
        query, filters=(*query.filters, TableFilter(query.group_by, "contains", years.pop()))
    )


def _over_every_group(query: TableQuery, question: str) -> TableQuery:
    """Without the groups listed as conditions. "How much did each charity receive?":
    qwen2.5 asked for each charity where the charity is A, and is B, and is C: no row. And
    for "per country" where it is Norway, and is Chile, without a group."""

    asked = question.casefold()
    if query.group_by is None:
        listed: dict[str, set[str]] = {}
        for each in query.filters:
            if each.test == "equals" and each.value.casefold() not in asked:
                listed.setdefault(each.column, set()).add(each.value.casefold())
        # No row is two of them at once.
        columns = [name for name, values in listed.items() if len(values) > 1]
        if len(columns) != 1:
            return query
        query = replace(query, group_by=columns[0])
    return replace(
        query,
        filters=tuple(
            each
            for each in query.filters
            if each.column != query.group_by
            or query.group_by_period is not None
            or each.test != "equals"
            or each.value.casefold() in asked
        ),
    )


_ASKED_PERIOD_RE = re.compile(
    r"\b(?:which|what|per|each|every|by)\s+(?:calendar\s+)?(month|quarter|year)\b"
    r"|\b(month|quarter|year)ly\b",
    re.IGNORECASE,
)


def _asked_period(question: str) -> Period | None:
    """The period a question names, when it names one. "In which month of 2024 were the most
    loans made?" came back from llama3.1:8b as one result per year."""

    named = {(a or b).lower() for a, b in _ASKED_PERIOD_RE.findall(question)}
    return cast(Period, named.pop()) if len(named) == 1 else None


_YEAR_RE = re.compile(r"(?<![\w.,-])(?:19|20)\d{2}(?![\w-]|[.,]\d)")
_OPEN_RANGE_RE = re.compile(
    r"\b(?:since|before|after|until|till|from|between|to|seit|vor|nach|bis|ab"
    r"|depuis|avant|apr[èe]s|desde|hasta|antes)\b",
    re.IGNORECASE,
)


_NAMES_A_DATE_RE = re.compile(
    r"\d|\b(?:jan|feb|mar|m[äa]r|apr|avr|may|mai|jun|jul|jui|aug|ao[uû]|sep|oct|okt|nov|dec|dez|d[ée]c"
    r"|ene|abr|ago|dic|set|out|gen|mag|giu|lug|ott)\w*"
    r"|\b(?:this|last|current|past|previous|recent|today|yesterday|now|so\s+far|spring|summer"
    r"|autumn|fall|winter|first|second|third|fourth|half)\b",
    re.IGNORECASE,
)


def _within_the_year(query: TableQuery, question: str) -> TableQuery | None:
    """A result per month or quarter, over the year the question names. "In which month of
    2024 were the most loans made?": gpt-4o-mini looked at January alone, and llama3.1:8b
    at every year. None when it can't be told what to look at."""

    if query.group_by is None or query.group_by_period is None:
        return query
    dated = [each for each in query.filters if each.column == query.group_by]
    if dated and not _NAMES_A_DATE_RE.search(question):
        # "How many books were borrowed each year?": qwen2.5 looked at 2023 alone.
        return replace(query, filters=tuple(f for f in query.filters if f not in dated))
    if query.group_by_period == "year":
        return query
    years = set(_YEAR_RE.findall(question))
    if not dated:
        if not years:
            return query
        if len(years) > 1 or _OPEN_RANGE_RE.search(question):
            return None
    elif not _in_one_period(dated, query.group_by_period):
        return query
    elif len(years) != 1:
        # One month of its own is no "which month", and no year says what was meant.
        return None
    year = next(iter(years))
    return replace(
        query,
        filters=(
            *(each for each in query.filters if each not in dated),
            TableFilter(query.group_by, "greater_or_equal", f"{year}-01-01"),
            TableFilter(query.group_by, "less", f"{int(year) + 1}-01-01"),
        ),
    )


def _in_one_period(dated: Sequence[TableFilter], period: Period) -> bool:
    """Whether conditions on dates leave a single month or quarter to look at."""

    first: datetime.date | None = None
    last: datetime.date | None = None
    for each in dated:
        try:
            day = datetime.date.fromisoformat(each.value[:10])
        except ValueError:
            return False
        if each.test == "equals":
            return True
        if each.test in ("greater", "greater_or_equal"):
            first = day
        elif each.test == "less":
            last = day - datetime.timedelta(days=1)
        elif each.test == "less_or_equal":
            last = day
    if first is None or last is None:
        return False
    return in_period(first, period) == in_period(last, period)


def _made_up(value: str, question: str) -> bool:
    """Whether a condition names a code ("M-10") the question doesn't. Asked how often a
    band saw is serviced, llama3.1:8b counted the rows of assets like "M-10" and answered
    15; words are left alone, since "French" is rightly looked for as "France"."""

    if looks_like_a_date(value):
        return False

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
    period = data.get("group_by_period") or None
    if period is not None and period not in get_args(Period):
        return None
    column = _name(data.get("column"))
    if column is None and operation != "count":
        return None
    compared = data.get("difference") or None
    if compared is not None:
        named = [_name(each) for each in compared] if isinstance(compared, list) else []
        if len(named) != 2 or None in named:
            return None
        compared = (named[0], named[1])
    return TableQuery(
        operation=operation,
        column=column,
        sheet=_name(data.get("sheet")),
        filters=tuple(each for each in read if each is not None),
        group_by=_name(data.get("group_by")),
        group_by_period=cast("Period | None", period),
        difference=cast("tuple[str, str] | None", compared),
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

"""REGISTER_ANSWERS: a question about several documents ("Which contracts end in 2026?")
answered from a register's rows, where a search finds a passage of some of them.

The model is shown the registers' fields and values and fills in one small request, a
filter; it never picks a row. ``shown_rows`` applies the amounts and dates, and a row that
fits joins the answer's sources with the real passages its values were read from. What the
rows can't say is always said with the answer, by code (``RegisterUse``): how many fit, and
how many couldn't be compared, have changed or aren't read yet.

Anything unclear means the normal answer: a question asking for a total or the highest, a
condition no field holds, a figure in the question that no filter has, a field that isn't
there. Half a filter would answer another question. So would one without the question's
"or" and "not" (``question_conditions``), which both models leave out.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from os.path import commonprefix
from typing import Any, cast

from api.calculation_asks import asks_for_more
from api.figure_dates import MONTH_NAME, month_number
from api.llm import ChatGenerator, ChatMessage
from api.passage_reads import stored_chunk
from api.question_conditions import (
    alternatives_asked,
    denials,
    denies_a_figure,
    is_vague,
    lists_dates,
    names_part_of_year,
    part_of_year,
    says_no,
)
from api.question_ranks import asked_place, asks_for_difference, asks_for_share
from api.register_use import RegisterAnswer, RegisterUse
from api.register_values import (
    FilterError,
    Notation,
    Operator,
    RegisterFilter,
    amount_readings,
    date_readings,
    folded,
    named_field,
    parse_filter,
)
from api.registers import (
    Register,
    RegisterRow,
    RegisterStore,
    ShownRow,
    register_store,
    rows_now,
    shown_rows,
)
from api.repository import DocumentMetadata, VectorRepository
from api.reranking import RegisterRowText, RerankedChunk
from api.settings import AppSettings
from api.whole_text import loads_whole

logger = logging.getLogger(__name__)

# Rows that fit and join an answer's sources; what is past them is counted.
MAX_ROWS = 20
# Passages of one row: its filters' values, its name, what the question asks to see.
_MAX_ROW_PASSAGES = 3
_MAX_VALUE_CHARS = 160
_MAX_QUOTES_CHARS = 400
_MAX_ROW_CHARS = 1500
# What the planning prompt shows of a workspace.
_MAX_REGISTERS = 5
_MAX_FIELDS = 20
_MAX_SAMPLES = 12
_MAX_SAMPLE_CHARS = 60
# Documents named in what goes with an answer.
_NAMED = 5

# --- Which questions -----------------------------------------------------------------------

# Words of a question about several documents. Worth a call to the model, which still says
# whether a register answers it.
_SEVERAL_RE = re.compile(
    r"\b(?:which|list|how\s+many|number\s+of|all|any|every|each|are\s+there|do\s+we\s+have"
    r"|who\s+are|what\s+are|(?:show|give|name|find)\s+(?:me\s+)?(?:the|all|every)"
    r"|welche[rnsm]?|wie\s*viele|gibt\s+es|alle[rn]?|liste|nenne"
    r"|quel(?:le)?s?|combien|y\s+a-t-il|tou(?:s|tes)|lister?"
    r"|qu[ée]|cu[áa]l(?:es)?|cu[áa]nt[oa]s|hay|tod[oa]s|lista"
    r"|quali|quant[ie]|tutt[ie]|elenca|quais|quant[oa]s)\b",
    re.IGNORECASE,
)
# The rows' own figures put together, or one picked by its size: a filter says neither.
_TOGETHER_RE = re.compile(
    r"\b(?:totals?|sum(?:med)?|add(?:ed|s)?\s+up|altogether|combined|averages?|mean|median"
    r"|summe|gesamt\w*|insgesamt|durchschnitt\w*|somme|moyenne|promedio|suma"
    r"|(?<!at )(?:most|least)|highest|lowest|largest|smallest|biggest|greatest|longest|shortest"
    r"|cheapest|earliest|latest|soonest|oldest|newest|next\s+to"
    r"|h[öo]chste\w*|niedrigste\w*|gr[öo](?:ß|ss)te\w*|kleinste\w*|fr[üu]heste\w*|sp[äa]teste\w*"
    r"|(?:ends?|ending|expires?|expiring|starts?|starting|runs?\s+out|comes?)\s+(?:up\s+)?"
    r"(?:first|last|next(?!\s+(?:year|month|quarter|week|\d))))\b",
    re.IGNORECASE,
)


# "How many days must flights be booked ahead?": an amount, not documents to count.
_AN_AMOUNT_RE = re.compile(
    r"\b(?:how\s+many|wie\s*viele|combien\s+de|cu[áa]nt[oa]s|quant[ie]|quant[oa]s)\s+(?:\w+\s+)?"
    r"(?:seconds?|minutes?|hours?|days?|nights?|weeks?|months?|years?|times|percent|%"
    r"|sekunden|minuten|stunden|tage|wochen|monate|jahre|mal"
    r"|secondes?|heures?|jours?|semaines?|mois|an(?:s|n[ée]es)|temps|fois"
    r"|segundos?|minutos?|horas?|d[íi]as?|semanas?|meses|a[ñn]os|anos|veces|vezes"
    r"|secondi|minuti|ore|giorni|settimane|mesi|anni|volte)\b"
    # "How many visitors can I bring?": what is allowed.
    r"|\bhow\s+many\s+(?:\w+\s+){1,3}(?:can|may|must|should|am|are)\s+(?:i|we|you|one)\b",
    re.IGNORECASE,
)


def asks_about_several(question: str) -> bool:
    question = _AN_AMOUNT_RE.sub(" ", question)
    return bool(_SEVERAL_RE.search(question)) and not (
        _TOGETHER_RE.search(question)
        or asked_place(question) is not None
        or asks_for_share(question)
        or asks_for_difference(question)
        or asks_for_more(question)
    )


# --- The filter ------------------------------------------------------------------------------


@dataclass(frozen=True)
class TextFilter:
    """A field that says one of ``values`` ("governing law": "Ireland" or "Irish law")."""

    field: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class RegisterPlan:
    register: Register
    filters: tuple[RegisterFilter | TextFilter, ...]
    # Further fields the question asks to see.
    show: tuple[str, ...] = ()


def in_words(each: RegisterFilter | TextFilter) -> str:
    if isinstance(each, TextFilter):
        return f"{each.field}: {' or '.join(each.values)}"
    return f"{each.field} {each.operator} {each.value}"


def _says(text: str, wanted: str) -> bool | None:
    """Whether a value says ``wanted``; None when it has the word but may mean something
    else: "no" in "no later than June"."""

    value, word = folded(text), folded(wanted)
    if value.strip(" .") == word:
        return True
    if not re.search(rf"(?<!\w){re.escape(word)}(?!\w)", value):
        return False
    return True if len(word) > 3 else None


def _says_one(text: str, values: Sequence[str]) -> bool | None:
    outcomes = {_says(text, each) for each in values}
    return True if True in outcomes else None if None in outcomes else False


def fitting_rows(
    rows: Sequence[RegisterRow], filters: Sequence[RegisterFilter | TextFilter]
) -> tuple[list[RegisterRow], list[RegisterRow]]:
    """The rows sure to fit every filter, and those that can't be told: no value, or one
    that can't be compared."""

    ordered = [each for each in filters if isinstance(each, RegisterFilter)]
    texts = [each for each in filters if isinstance(each, TextFilter)]
    sure: list[RegisterRow] = []
    unsure: list[RegisterRow] = []
    for shown in shown_rows(rows, ordered):
        outcomes = {_text_outcome(shown, each) for each in texts}
        if False in outcomes:
            continue
        (unsure if shown.uncertain or None in outcomes else sure).append(shown.row)
    return sure, unsure


def _text_outcome(shown: ShownRow, wanted: TextFilter) -> bool | None:
    text = _found(shown.row, wanted.field)
    return None if text is None else _says_one(text, wanted.values)


def _value(row: RegisterRow, field: str) -> Mapping[str, Any]:
    return next((each for each in row.stored.values if each["field"] == field), {})


def _found(row: RegisterRow, field: str) -> str | None:
    value = _value(row, field)
    return (value.get("value") or None) if value.get("status") == "found" else None


# --- The request, filled in by the model -------------------------------------------------------

SYSTEM_PROMPT = """\
You decide whether a question is answered by filtering one table of documents, and if so \
fill in the filter. Each row of a table is one document. You never pick rows yourself.

Reply with one JSON object and nothing else.
- When the question isn't about which, or how many, of the documents fit a condition (it \
asks for a rule, a definition, or about one document): {"table": null}
- Otherwise: {"table": ..., "filters": [...], "show": [...], "missing": [...]}

filters: every condition the question states, each {"field", "test", "value"}. test is \
">=", "<=", ">", "<" or "=" for an amount or a date, and "says" for text. Write an amount \
with its currency or unit ("40,000 EUR"), a date as YYYY-MM-DD, a whole month or year as \
"2026-03" or "2026". For "says", value is a list of every value the table has that means \
what the question says, copied as they stand.
show: other fields the question asks to see, else [].
missing: conditions the question states that no field of the table holds, else [].
Copy table and field names exactly. Never add a condition the question doesn't state."""

_EXAMPLE = """\
Table "Policies"
- "holder", for example "Ann Reed", "Tom Park"
- "cover", for example "250,000 GBP", "1,200,000 GBP"
- "start date", for example "1 May 2024", "12 January 2025"
- "type", all its values: "fire", "theft", "fire and theft", "water"
- "renewed by phone", all its values: "yes", "no\""""

_EXAMPLES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "Which policies cover more than 500,000 GBP?",
        {
            "table": "Policies",
            "filters": [{"field": "cover", "test": ">", "value": "500,000 GBP"}],
            "show": [],
            "missing": [],
        },
    ),
    (
        "Who holds the fire policies that started in 2025?",
        {
            "table": "Policies",
            "filters": [
                {"field": "type", "test": "says", "value": ["fire", "fire and theft"]},
                {"field": "start date", "test": "=", "value": "2025"},
            ],
            "show": ["holder"],
            "missing": [],
        },
    ),
    (
        "How many policies were not renewed by phone?",
        {
            "table": "Policies",
            "filters": [{"field": "renewed by phone", "test": "says", "value": ["no"]}],
            "show": [],
            "missing": [],
        },
    ),
    ("Who has to sign off cover above 300,000 GBP?", {"table": None}),
    (
        "Which policies started before June 2024 and had a claim?",
        {
            "table": "Policies",
            "filters": [{"field": "start date", "test": "<", "value": "2024-06"}],
            "show": [],
            "missing": ["had a claim"],
        },
    ),
    ("What does water cover include?", {"table": None}),
)


def _samples(rows: Sequence[RegisterRow], field: str) -> tuple[list[str], bool]:
    """Some of a field's values, and whether they are all of them."""

    values = dict.fromkeys(text for row in rows if (text := _found(row, field)))
    shown = [text for text in values if len(text) <= _MAX_SAMPLE_CHARS][:_MAX_SAMPLES]
    return shown, len(shown) == len(values)


def _described(register: Register, rows: Sequence[RegisterRow]) -> str:
    def quoted(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)

    lines = [f"Table {quoted(register.name)}"]
    for field in register.fields[:_MAX_FIELDS]:
        values, every = _samples(rows, field.name)
        ordered = any(amount_readings(v, Notation()) or date_readings(v) for v in values)
        if ordered:
            values, every = values[:3], False
        lead = "all its values: " if every else "for example "
        shown = ", ".join(map(quoted, values))
        lines.append(f"- {quoted(field.name)}" + (f", {lead}{shown}" if values else ""))
    return "\n".join(lines)


_WORD_RE = re.compile(r"[^\W\d_]{3,}")
# An amount, a year, a day: not the number in a name ("ISO27001").
_FIGURE_RE = re.compile(r"(?<![\w.,-])\d+(?:[.,' \u00a0\u202f]\d{3})*(?:[.,]\d+)?")


def _figures(text: str) -> set[str]:
    return {
        re.sub(r"\D", "", each).lstrip("0") or "0"
        for each in _FIGURE_RE.findall(re.sub(r"(?<=\d)-(?=\d)", "; ", text))
    }


def _stems(text: str) -> set[str]:
    return {word[:4] for word in _WORD_RE.findall(folded(text))}


def _next_to(value: str) -> str:
    """The days before and after a date: "before 2027" is rightly "<= 2026-12-31"."""

    try:
        day = datetime.date.fromisoformat(value) if len(value) == 10 else None
    except ValueError:
        day = None
    if day is None:
        return ""
    one = datetime.timedelta(days=1)
    return f"{day - one}; {day + one}"


def _grounded(question: str, filters: Sequence[RegisterFilter | TextFilter]) -> bool:
    """Whether the filters are the question's: each of its figures is in one, and none is
    about something it doesn't say."""

    said = {
        figure
        for each in filters
        for value in ((each.value,) if isinstance(each, RegisterFilter) else each.values)
        for figure in _figures(f"{value}; {_next_to(value)}")
    }
    asked = _figures(_WINDOW_RE.sub(" ", question))
    if any(not any(have.startswith(figure) for have in said) for figure in asked):
        return False
    stems = _stems(question)
    return all(
        bool(stems & _stems(" ".join((each.field, *each.values))))
        if isinstance(each, TextFilter)
        # A date worked out ("in the next 90 days") has figures of its own.
        else bool(date_readings(each.value) or _figures(each.value) & asked)
        for each in filters
    )


# A date's bound, said right before it ("before 1 April 2027", "by the end of the year") or
# after it ("2027 or later"). "Over 40,000 EUR" bounds the amount.
_ANCHOR = r"(?:(?:19|20)\d\d\b|(?:years?|months?|jahr(?:es)?|monats?|ann[ée]e|mois|a[ñn]o|mes)\b)"
_BOUND_RE = re.compile(
    r"\b(?:before|after|by|until|till|since|from|than|past|between|through|following|beyond"
    r"|up\s+to|vor|nach|bis|ab|seit|zwischen|avant|apr[èe]s|jusqu\w*|depuis|d[èe]s|entre"
    r"|antes|despu[ée]s|desde|hasta|prima|dopo|entro|dal|fino|depois|at[ée])\b\W+"
    r"(?:(?:[^\W\d]+|\d{1,2}(?:st|nd|rd|th)?)[\s.,’']+){0,4}?" + _ANCHOR + r"|"
    r"\b(?:19|20)\d\d\b(?:-\d\d)*\s+(?:(?:or|and|oder|und|ou|et|o|y)\s+)?"
    r"(?:later|after|earlier|before|onwards?|sp[äa]ter|fr[üu]her|plus\s+tard|m[áa]s\s+tarde)\b",
    re.IGNORECASE,
)
_PERIOD_RE = re.compile(
    r"\b(?:this|current|next|last|previous|coming|diese[snm]?|n[äa]chste[snm]?|letzte[snm]?"
    r"|cette|ce|prochaine?|derni[èe]re?|este|pr[óo]ximo|[úu]ltimo)\s+(year|month|quarter|week"
    r"|jahr|monat|quartal|woche|ann[ée]e|mois|trimestre|semaine|a[ñn]o|mes|semana)\b"
    r"|\b(?:ann[ée]e|a[ñn]o|mois|mes)\s+(?:prochaine?|derni[èe]re?|pr[óo]ximo|pasado)\b",
    re.IGNORECASE,
)
# "In the next 90 days": from today on, as much as up to then.
_WINDOW_RE = re.compile(
    r"\b(?:(next|coming|within|n[äa]chsten|innerhalb|prochaine?s|pr[óo]xim[oa]s)"
    r"|(last|past|previous|letzten|derni[èe]re?s|[úu]ltim[oa]s))\s+(?:the\s+next\s+)?"
    r"(?:\d+|an?|one|two|three|four|six|nine|twelve|few|einem|zwei|drei|sechs|deux|trois|tres)\s*"
    r"(?:days?|weeks?|months?|years"
    r"|tagen?|wochen|monaten?|jours|semaines|mois|d[íi]as|semanas|meses)\b",
    re.IGNORECASE,
)
_A_DAY_RE = re.compile(
    rf"\d{{4}}-\d\d?-\d\d?|\d\d?[./]\d\d?[./]\d{{4}}|\d(?:st|nd|rd|th|\.)?\s+(?:of\s+)?{MONTH_NAME}"
    rf"|{MONTH_NAME}\s+\d\d?(?!\d)",
    re.IGNORECASE,
)
_A_MONTH_RE = re.compile(rf"{MONTH_NAME}|\d{{4}}-\d\d|\bmonat|\bmonth|\bmois\b", re.IGNORECASE)
_ITS_END_RE = re.compile(
    r"\b(?:end|start|beginning|middle|mid)[\s-]+of\b|\byear[\s-]end\b"
    r"|\b(?:ende|anfang|mitte|fin|d[ée]but|inicio|final|fine)\b",
    re.IGNORECASE,
)
_ISO_RE = re.compile(r"(\d{4})(?:-\d\d)?(?:-\d\d)?")


def _inclusive(each: RegisterFilter) -> str:
    """The last day "< 2027-01-01" admits, the first ">" does."""

    days = {"<": -1, ">": 1}.get(each.operator, 0)
    if len(each.value) < 10 or not days:
        return each.value
    return (datetime.date.fromisoformat(each.value) + datetime.timedelta(days=days)).isoformat()


def _as_precise(value: str, question: str) -> str:
    """A date as precise as the question's: "after 2027" is after all of it, whichever of
    its days the model wrote."""

    if _A_DAY_RE.search(question) or _ITS_END_RE.search(question):
        return value
    if value[:4] not in question and not _PERIOD_RE.search(question):
        return value
    return value[: 7 if _A_MONTH_RE.search(question) else 4]


def _bounded(each: RegisterFilter, value: str) -> RegisterFilter:
    """``each`` with the month or year ``value`` its day is in: "before 2028", given as
    "<= 2028-01-01", leaves out all of 2028."""

    if value == each.value:
        return each
    day = datetime.date.fromisoformat(each.value) if len(each.value) == 10 else None
    step = {"<=": -1, ">=": 1}.get(each.operator, 0)
    if day is not None and step:
        # Its period's own first day, as a last one; or its last, as a first one.
        if not (day + datetime.timedelta(days=step)).isoformat().startswith(value):
            return replace(each, operator="<" if step < 0 else ">", value=value)
    return replace(each, value=value)


_EXCLUDED_RE = re.compile(
    r"(?<!or )(?<!and )\b(before|vor|avant|antes|prima)\b"
    r"|(?<!or )(?<!and )\b(after|nach|apr[èe]s|despu[ée]s|dopo|depois)\b",
    re.IGNORECASE,
)


def _names(question: str, value: str) -> bool:
    """Whether the question says this date, as precisely."""

    year, _, rest = value.partition("-")
    month, _, day = rest.partition("-")
    months = {month_number(name) for name in re.findall(MONTH_NAME, question, re.IGNORECASE)}
    return value in question or (
        year in question
        and (not month or int(month) in months)
        and (not day or str(int(day)) in _figures(question))
    )


def _without_its_bound(each: RegisterFilter, question: str) -> RegisterFilter:
    """ "Before 2028" given as "<= 2028", or as "<= 2027-12-31": "< 2028", in the words of
    the question."""

    said = _EXCLUDED_RE.search(question)
    if said is None or each.operator != ("<=" if said[1] else ">="):
        return each
    operator: Operator = "<" if said[1] else ">"
    if _names(question, each.value):
        return replace(each, operator=operator)
    if len(each.value) < 10:
        return each
    step = datetime.timedelta(days=1 if said[1] else -1)
    bound = (datetime.date.fromisoformat(each.value) + step).isoformat()
    bound = _as_precise(bound, question)
    return replace(each, operator=operator, value=bound) if _names(question, bound) else each


_NOW_RE = re.compile(
    r"\b(?:expired|lapsed|ended|over|overdue|past|due|still|active|current|currently|running"
    r"|valid|now|today|already|yet|upcoming|future|outstanding"
    r"|abgelaufen\w*|[üu]berf[äa]llig\w*|noch|g[üu]ltig\w*|aktuell\w*|heute|bereits|f[äa]llig\w*"
    r"|expir[ée]\w*|encore|actuel\w*|aujourd|d[ée]j[àa]|[ée]chu\w*|en\s+cours"
    r"|vencid\w*|vigente\w*|actual\w*|hoy|todav[íi]a|ya|caducad\w*"
    r"|scadut\w*|ancora|oggi|gi[àa]|attiv\w*|ativ\w*|hoje|ainda)\b",
    re.IGNORECASE,
)


def _within_its_part(
    each: RegisterFilter,
    bounded: bool,
    part: tuple[datetime.date, datetime.date],
) -> tuple[RegisterFilter, ...] | None:
    """ "In Q2 2027": from its first day to its last, whatever part of that the model gave.
    "Before Q2 2027" keeps the model's day when it is the quarter's own edge."""

    first, last = part
    if not bounded:
        return (
            RegisterFilter(each.field, ">=", first.isoformat()),
            RegisterFilter(each.field, "<=", last.isoformat()),
        )
    one = datetime.timedelta(days=1)
    edges = {day.isoformat() for day in (first - one, first, last, last + one)}
    return (each,) if each.value in edges and each.operator != "=" else None


def _dates_as_asked(
    question: str, filters: Sequence[RegisterFilter | TextFilter], today: datetime.date
) -> list[RegisterFilter | TextFilter] | None:
    """The filters with their dates as the question has them; None when that can't be told.
    Asked what "ends in 2027", both models often gave only its first day, ">= 2027-01-01",
    and a contract ending in 2028 was counted."""

    found: list[RegisterFilter | TextFilter] = []
    part = part_of_year(question)
    for each in filters:
        if isinstance(each, TextFilter) or not date_readings(each.value):
            found.append(each)
            continue
        if part is not None:
            within = _within_its_part(each, _BOUND_RE.search(question) is not None, part)
            if within is None:
                return None
            found += [new for new in within if new not in found]
            continue
        if each.operator == "=":
            # "In February 2027" given as its last day.
            dated = bool(_ISO_RE.fullmatch(each.value))
            value = _as_precise(each.value, question) if dated else each.value
            found.append(replace(each, value=value))
            continue
        if not _ISO_RE.fullmatch(each.value):
            return None
        ranged = any(
            other is not each and other.field == each.field and isinstance(other, RegisterFilter)
            for other in filters
        )
        in_a_year = re.search(r"\b(?:19|20)\d\d\b", question)
        period = _PERIOD_RE.search(question)
        if ranged or _BOUND_RE.search(question):
            found.append(
                _without_its_bound(_bounded(each, _as_precise(each.value, question)), question)
            )
        elif window := _WINDOW_RE.search(question):
            ahead = window[1] is not None
            if each.operator[0] != ("<" if ahead else ">"):
                return None
            bound: Operator = ">=" if ahead else "<="
            found += [each, RegisterFilter(each.field, bound, today.isoformat())]
        elif in_a_year or period:
            if period and re.match(r"quart|trimest|week|woche|sem", period[1] or "", re.I):
                return None
            value = _as_precise(_inclusive(each), question)
            found.append(replace(each, operator="=", value=value))
        elif _NOW_RE.search(question):
            # "Which have expired?": up to today is all there is to say.
            found.append(each)
        else:
            # "Failed their last inspection" came with "next inspection < today" as well.
            return None
    return found


def _leaves_out_the_denied(each: TextFilter, rows: Sequence[RegisterRow], question: str) -> bool:
    """Whether ``each`` is what "not ..." leaves of its field: "no" of yes and no, or every
    value the field has but the one the question names ("not under Irish law")."""

    if all(says_no(value) for value in each.values):
        return True
    known = {folded(text): text for row in rows if (text := _found(row, each.field))}
    left = [text for text in known.values() if not _says_one(text, each.values)]
    if len(left) != 1:
        return False

    def named(value: str) -> int:
        """How much of a value's words the question has: "Irish" is the "Ir" of Ireland."""

        said = folded(question).split()
        return max(
            (len(commonprefix((a, b))) for a in _WORD_RE.findall(folded(value)) for b in said),
            default=0,
        )

    return named(left[0]) >= 2 and all(named(left[0]) > named(value) for value in each.values)


def _joined_as_asked(
    question: str, filters: Sequence[RegisterFilter | TextFilter], rows: Sequence[RegisterRow]
) -> bool:
    """Whether the filters, applied together, can be what the question's "or", "not" and
    parts of a year ask. Asked which contracts "end in 2026 or 2028", both models gave all
    from 2026 to 2028, and for "don't end in 2027" the ones that do."""

    texts = [each for each in filters if isinstance(each, TextFilter)]
    ordered = [each for each in filters if isinstance(each, RegisterFilter)]
    # "Law: Germany or France" is one filter: it holds its own "or".
    if alternatives_asked(question) > sum(len(each.values) - 1 for each in texts):
        return False
    if len({each.field for each in texts}) < len(texts):
        return False  # "German and French law" as both at once
    for each in ordered:
        alike = [other for other in ordered if other.field == each.field]
        if len(alike) > 2 or (len(alike) == 2 and not _is_a_range(*alike)):
            return False
    dated = any(date_readings(each.value) for each in ordered)
    told = sum(_leaves_out_the_denied(each, rows, question) for each in texts)
    if dated and not re.search(r"\b(?:19|20)\d\d\b", question) and _NOW_RE.search(question):
        # "Which have not expired yet?": from today on.
        told += sum(
            each.operator[0] == ("<" if _NOT_NOW_RE.search(question) else ">") for each in ordered
        )
    if denials(question) > told or denies_a_figure(question):
        return False
    if not dated:
        return True
    plain = _WINDOW_RE.sub(" ", question)
    return not (
        is_vague(plain)
        or lists_dates(plain)
        or (names_part_of_year(plain) and part_of_year(question) is None)
    )


# "No longer valid", "not active": over, where "not expired" is still running.
_NOT_NOW_RE = re.compile(
    r"\b(?:active|current|valid|running|g[üu]ltig\w*|aktuell\w*|actuel\w*|vigente\w*|attiv\w*"
    r"|ativ\w*)\b",
    re.IGNORECASE,
)


def _is_a_range(one: RegisterFilter, other: RegisterFilter) -> bool:
    """Whether two filters on a field leave something between them: not "< 10,000" and
    "> 60,000", nor "= 2026" and "= 2028"."""

    if {one.operator[0], other.operator[0]} != {"<", ">"}:
        return False
    low, high = (one, other) if one.operator[0] == ">" else (other, one)
    for readings in (date_readings, lambda text: amount_readings(text, Notation())):
        lows, highs = readings(low.value), readings(high.value)
        if lows and highs:
            return lows[0].low <= highs[0].high
    return False


def _filter(
    data: Any, register: Register, rows: Sequence[RegisterRow]
) -> RegisterFilter | TextFilter | None:
    if not isinstance(data, dict):
        return None
    names = [each.name for each in register.fields]
    field = named_field(str(data.get("field") or ""), names)
    if field is None:
        return None
    test, value = data.get("test"), data.get("value")
    values = [str(each).strip() for each in (value if isinstance(value, list) else [value]) if each]
    if not values:
        return None
    if test == "says" or (
        test == "=" and not (date_readings(values[0]) or amount_readings(values[0], Notation()))
    ):
        # Only what the field really says: another word for it would hide the rows it is
        # another word for.
        known = [text for row in rows if (text := _found(row, field))]
        said = tuple(each for each in values if any(_says(text, each) for text in known))
        return TextFilter(field, said) if said else None
    if test not in (">=", "<=", ">", "<", "=") or len(values) != 1:
        return None
    try:
        parsed = parse_filter(f"{field} {test} {values[0]}", names)
    except FilterError:
        return None
    return replace(parsed, operator=cast(Operator, test))


def plan_from_reply(
    raw: str,
    question: str,
    tables: Mapping[str, tuple[Register, Sequence[RegisterRow]]],
    today: datetime.date,
) -> RegisterPlan | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = loads_whole(raw[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("missing"):
        return None
    named = tables.get(str(data.get("table") or ""))
    wanted = data.get("filters")
    if named is None or not isinstance(wanted, list) or not 0 < len(wanted) <= 5:
        return None
    register, rows = named
    filters = [_filter(each, register, rows) for each in wanted]
    sure = [each for each in filters if each is not None]
    if len(sure) < len(filters) or not _grounded(question, sure):
        return None
    if not _joined_as_asked(question, sure, rows):
        return None
    dated = _dates_as_asked(question, sure, today)
    if dated is None:
        return None
    read = [row for row in rows if row.state == "read"]
    for each in dated:
        # "Over 400 kg" of a field in EUR: the register has nothing to say on it.
        if isinstance(each, RegisterFilter) and len(fitting_rows(read, [each])[1]) == len(read):
            return None
    names = [each.name for each in register.fields]
    asked = data.get("show")
    show = [named_field(str(each), names) for each in asked] if isinstance(asked, list) else []
    return RegisterPlan(register, tuple(dated), tuple(each for each in show if each))


def plan_register(
    question: str,
    tables: Sequence[tuple[Register, Sequence[RegisterRow]]],
    generator: ChatGenerator,
    settings: AppSettings,
    today: datetime.date,
) -> RegisterPlan | None:
    """The filter ``question`` asks for, as the model filled it in; None when it says no
    table answers it, or its reply can't be used."""

    messages: list[ChatMessage] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for example, reply in _EXAMPLES:
        messages.append({"role": "user", "content": f"{_EXAMPLE}\n\nQuestion: {example}"})
        messages.append({"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)})
    described = "\n\n".join(_described(*each) for each in tables)
    messages.append(
        {
            "role": "user",
            "content": f"{described}\n\nToday is {today.isoformat()}.\n"
            f"Question: {question.strip()}",
        }
    )
    raw = generator.complete(
        messages,
        settings.model_copy(
            update={
                "llm_temperature": 0.0,
                "llm_max_tokens": int(settings.spreadsheet_calculations_max_tokens),
            }
        ),
    )
    return plan_from_reply(raw, question, {each[0].name: each for each in tables}, today)


# --- The rows as sources -----------------------------------------------------------------------


def tables_in_scope(
    store: RegisterStore,
    workspace: str,
    listing: Mapping[str, DocumentMetadata],
    filenames: Collection[str] | None,
    tags: Collection[str] | None,
) -> list[tuple[Register, list[RegisterRow]]]:
    """The workspace's registers that have rows read, over the documents the question is
    scoped to (one of the files, and one of the tags, as the search has it)."""

    wanted = {" ".join(tag.split()).casefold() for tag in tags or ()}
    scope = {
        name: metadata
        for name, metadata in listing.items()
        if (not filenames or name in filenames)
        and (not wanted or wanted & {tag.casefold() for tag in metadata.tags})
    }
    tables = (
        (register, rows_now(register, store.rows(register.id), scope))
        for register in store.of_workspace(workspace)
    )
    with_rows = [(r, rows) for r, rows in tables if any(row.state == "read" for row in rows)]
    return with_rows[:_MAX_REGISTERS]


def answer_from(
    plan: RegisterPlan,
    rows: Sequence[RegisterRow],
    passages: Callable[[Sequence[tuple[str, str, Sequence[str]]]], Mapping[tuple[str, str], Any]],
) -> RegisterAnswer:
    """The rows of ``plan``'s register that fit, with the passages they were read from.
    ``passages`` finds them: by (document, chunk id), given those and their quotes."""

    read = [row for row in rows if row.state == "read"]
    fitting, unsure = fitting_rows(read, plan.filters)
    use = RegisterUse(
        plan.register.id,
        plan.register.name,
        tuple(in_words(each) for each in plan.filters),
        documents=len(rows),
        matched=len(fitting),
        fitting=tuple(row.filename for row in fitting[:MAX_ROWS]),
        uncompared=len(unsure),
        uncompared_documents=tuple(row.filename for row in unsure[:_NAMED]),
        changed=sum(row.state == "changed" for row in rows),
        unread=sum(row.state in ("waiting", "failed") for row in rows),
    )
    first = [field.name for field in plan.register.fields[:1]]
    wanted = list(dict.fromkeys([*(each.field for each in plan.filters), *first, *plan.show]))
    # By passage: the filters' own first, so a row that is there shows why it fits. Each
    # says the whole row: a name in one passage and a date in another are one answer.
    # Every row's first passage comes before any row's second: with both numbers beside
    # each row, both models skipped rows when they listed them.
    ranked: list[tuple[int, tuple[RegisterRow, str, str, list[str]]]] = []
    for row in fitting[:MAX_ROWS]:
        by_passage: dict[str, list[str]] = {}
        said: list[str] = []
        for field in wanted:
            text, sources = _found(row, field), _value(row, field).get("sources") or []
            if text is None or not sources:
                continue
            said.append(f"{field}: {_shortened(text, _MAX_VALUE_CHARS)}")
            quotes = by_passage.setdefault(sources[0]["chunk_id"], [])
            quotes.extend(q for q in sources[0].get("quotes") or [] if q not in quotes)
        ranked.extend(
            (rank, (row, chunk_id, _shortened("; ".join(said), _MAX_ROW_CHARS), quotes))
            for rank, (chunk_id, quotes) in enumerate(by_passage.items())
            if rank < _MAX_ROW_PASSAGES
        )
    places = [place for _, place in sorted(ranked, key=lambda each: each[0])]
    found = passages([(row.filename, chunk_id, quotes) for row, chunk_id, _, quotes in places])
    lead = f"One of {len(fitting)} documents" if len(fitting) > 1 else "The only document"
    fits = f"{lead} (of {len(rows)}) with {' and '.join(use.filters)}"
    chunks: list[RerankedChunk] = []
    for row, chunk_id, values, quotes in places:
        payload = found.get((row.filename, chunk_id))
        chunk = stored_chunk(payload, row.filename) if payload is not None else None
        if chunk is None:
            continue
        chunks.append(
            replace(
                chunk,
                point_id=f"register:{row.filename}:{chunk.chunk_id}",
                page=chunk.page or 1,
                register_row=RegisterRowText(
                    values,
                    _shortened(fits, _MAX_ROW_CHARS),
                    _shortened(" … ".join(quotes) or chunk.text, _MAX_QUOTES_CHARS),
                    _shortened(_found(row, first[0]) or row.filename, _MAX_SAMPLE_CHARS),
                ),
            )
        )
    return RegisterAnswer(use, tuple(chunks), frozenset(row.filename for row in fitting))


def _shortened(text: str, limit: int) -> str:
    plain = " ".join(text.split())
    return plain if len(plain) <= limit else f"{plain[: limit - 1].rstrip()}…"


def find_passages(
    repository: VectorRepository,
    settings: AppSettings,
    places: Sequence[tuple[str, str, Sequence[str]]],
) -> dict[tuple[str, str], Any]:
    """The passages with these chunk ids. An id goes when a document's text is cut another
    way (a re-index), its bytes the same and so its row: then the one with its quotes."""

    by_id = repository.passages_by_chunk_id(settings, [chunk_id for _, chunk_id, _ in places])
    found: dict[tuple[str, str], Any] = {}
    texts: dict[str, list[Mapping[str, Any]]] = {}
    for filename, chunk_id, quotes in places:
        if (payload := by_id.get((filename, chunk_id))) is not None:
            found[filename, chunk_id] = payload
            continue
        wanted = [folded(quote) for quote in quotes if quote.strip()]
        if not wanted:
            continue
        if filename not in texts:
            texts[filename] = list(repository.chunks_for_filename(settings, filename))
        for candidate in texts[filename]:
            text = folded(str(candidate.get("text") or ""))
            if all(quote in text for quote in wanted):
                found[filename, chunk_id] = candidate
                break
    return found


# --- For the pipeline --------------------------------------------------------------------------


def register_state(settings: AppSettings, question: str) -> object:
    """What of the registers an answer to ``question`` may rest on, for the answer cache:
    their rows change without a document changing, and "in the next 90 days" with the day."""

    if not settings.register_answers or not asks_about_several(question):
        return None
    store = register_store(settings.register_store_path)
    return None if store is None else (store.changes, datetime.date.today())

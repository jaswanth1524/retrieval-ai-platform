"""How a question joins its conditions: "in 2026 or 2028", "not paid", "all except North",
"in the second quarter of 2027".

A model asked to fill in a filter leaves these out more often than not: both a register's
filters and a calculation's are applied together, so "the North and South regions" became
rows that are both, of which there are none, and "which don't end in 2027" the ones that do.
What is read here from the question's own words says when a filter can't be what was asked.
"""

from __future__ import annotations

import datetime
import re

from api.figure_dates import MONTH_NAME
from api.figure_units import parts_of_year

_YEAR = r"(?:19|20)\d\d"

# "2027 or later", "10 or more": a bound, not a second condition. "Or more than 60,000" is one.
_OR_BOUND_RE = re.compile(
    r"\b(?:or|oder|ou|o)\s+(?:more|less|fewer|later|earlier|after(?:wards)?|before|above|below|over"
    r"|under|higher|lower|greater|longer|shorter|older|newer|onwards?|so|not"
    r"|mehr|weniger|sp[äa]ter|fr[üu]her|dar[üu]ber|darunter|l[äa]nger|nicht"
    r"|plus(?:\s+tard)?|moins|apr[èe]s|avant|m[áa]s(?:\s+tarde)?|menos|despu[ée]s|antes"
    r"|pi[ùu](?:\s+tardi)?|meno|dopo|prima|mais(?:\s+tarde)?|depois)\b"
    rf"(?!\s+(?:than|als|que|de|di|{MONTH_NAME}|[$€£]?\d|(?:eur|usd|gbp)\b))"
    r"|\b(?:on|at|am|le)\s+(?:or|oder|ou)\s+\w+|\bor\s+equal\b|\b(?:more\s+or\s+less|one\s+or\s+more)\b",
    re.IGNORECASE,
)
# "Noch" alone is "still"; "né" alone is "born".
_OR_RE = re.compile(
    r"\b(?:or|oder|ou|nor|ni)\b|\bweder\b.*?\bnoch\b|\bné\b.*?\bné\b", re.IGNORECASE
)
# "o" is "or" in Spanish and Italian, and "the" in Portuguese.
_SPOKEN_O_RE = re.compile(
    r"¿|\b(?:qu[ée]|cu[áa]l\w*|cu[áa]nt\w*|los|las|del|el|quali|gli|dei|della|nel|sono|che)\b",
    re.IGNORECASE,
)
_O_RE = re.compile(r"(?<=\s)[ou](?=\s)", re.IGNORECASE)


def alternatives_asked(question: str) -> int:
    """How many times the question says "or" between two conditions or values."""

    plain = _OR_BOUND_RE.sub(" ", question)
    found = len(_OR_RE.findall(plain))
    return found + (len(_O_RE.findall(plain)) if _SPOKEN_O_RE.search(plain) else 0)


_NOT = (
    r"(?:\b(?:not|never|cannot|without|lack(?:s|ing)?|no(?!\.?\s*\d)|nicht|kein\w*|ohne|pas|aucune?"
    r"|sans|sin|non|senza|n[ãa]o|sem|nessun\w*|ning[úu]n\w*|nunca)\b|n['’]t\b)"
)
# "No later than", "not exceeding", "no longer": what follows is a bound, or a state of now.
_NOT_BOUND_RE = re.compile(
    rf"{_NOT}\s+(?:later|earlier|more|less|fewer|greater|higher|lower|longer|before|after|over|under"
    r"|above|below|exceed\w*|beyond|past|only|sp[äa]ter|fr[üu]her|mehr|weniger|l[äa]nger|vor|nach"
    r"|[üu]ber|unter|nur|plus|moins|avant|apr[èe]s|m[áa]s|menos|antes|despu[ée]s|pi[ùu]|meno|oltre"
    r"|prima|dopo|mais|depois)\b",
    re.IGNORECASE,
)
_NOT_RE = re.compile(_NOT, re.IGNORECASE)
_EXCEPT_RE = re.compile(
    r"\b(?:except(?:ing)?|exclud\w+|other\s+than|apart\s+from|aside\s+from|besides|outside|neither"
    r"|instead\s+of|rather\s+than|au(?:ß|ss)er(?:halb)?|weder|sauf|hormis|except[ée]s?|hors|excepto"
    r"|salvo|tranne|eccetto|exceto|fuera)\b",
    re.IGNORECASE,
)
# What ends the words a "not" is about.
_ON_RE = r"(?!(?:and|but|that|which|who|und|aber|die|et|mais|qui|y|pero|que|e|ma|che)\b)"
_NOT_A_FIGURE_RE = re.compile(
    rf"{_NOT}(?:\s+{_ON_RE}[^\W\d]+){{0,3}}?\s+[$€£]?\d|{_NOT}(?:\s+{_ON_RE}[^\W\d]+){{0,3}}?\s+"
    rf"(?:{MONTH_NAME}|(?:this|next|last)\s+(?:year|month))\b",
    re.IGNORECASE,
)


# "No" is "in the" in Portuguese.
_PORTUGUESE_RE = re.compile(
    r"\b(?:qual|quais|quant[oa]s|foi|foram|s[ãa]o|em|nas?|dos|das|terminam?|contratos\s+que)\b",
    re.IGNORECASE,
)
_SPANISH_RE = re.compile(
    r"¿|\b(?:qu[ée]|cu[áa]l\w*|cu[áa]nt\w*|los|las|del|el|en)\b", re.IGNORECASE
)


def _without_bounds(question: str) -> str:
    if _PORTUGUESE_RE.search(question) and not _SPANISH_RE.search(question):
        question = re.sub(r"\bno\b", " ", question, flags=re.IGNORECASE)
    return _NOT_BOUND_RE.sub(" ", question)


def denials(question: str) -> int:
    """How many conditions the question denies: "not paid", "except North"."""

    plain = _without_bounds(question)
    return len(_NOT_RE.findall(plain)) + len(_EXCEPT_RE.findall(plain))


def denies_a_figure(question: str) -> bool:
    """ "Don't end in 2027", "not worth 9,000 EUR": what is denied is a date or an amount."""

    return _NOT_A_FIGURE_RE.search(_without_bounds(question)) is not None


_NO_RE = re.compile(
    r"(?:no|not|none|never|without|false|nein|nicht|kein\w*|non|pas|aucune?|n[ãa]o|nessun\w*"
    r"|ning[úu]n\w*|n)\b.*",
    re.IGNORECASE | re.DOTALL,
)


def says_no(value: str) -> bool:
    return _NO_RE.fullmatch(value.strip()) is not None


# --- Parts of a year ---------------------------------------------------------------------------

_SEASON = (
    r"(?:spring|summer|autumn|fall|winter|fr[üu]hjahr|fr[üu]hling|sommer|herbst|printemps|automne"
    r"|hiver|primavera|verano|oto[ñn]o|invierno|autunno|inverno|ver[ãa]o|outono)"
)
_WHEN = (
    rf"(?:{_YEAR}|{MONTH_NAME}|(?:this|next|last|the)\s+(?:year|month)|(?:the\s+)?(?:year|month))"
)
# No first and last day that everybody agrees on.
_VAGUE_RE = re.compile(
    rf"\b(?:early|late|mid(?:dle)?|beginning|anfang|mitte|sp[äa]t|fr[üu]h|d[ée]but|mi|principios"
    rf"|mediados|finales|inizio|met[àa]|meados|in[íi]cio)(?:[\s-]+(?:of|in|de|del|di|do))?[\s-]+{_WHEN}"
    rf"|\b{_SEASON}\s+(?:of\s+|de\s+|del\s+)?{_YEAR}\b"
    rf"|\b(?:in|im|this|next|last|during|en|au|in\s+the|during\s+the)\s+{_SEASON}\b(?!\s+(?:due|in|on))"
    rf"|\bhalf\s+of\s+(?:the\s+month|{MONTH_NAME})",
    re.IGNORECASE,
)
_FINER_RE = re.compile(
    # "Four weeks' notice" is a length of time.
    r"(?<!\d )\b(?:week(?:s|ends?)?|quarters?|half|halves|wochen?|quartal\w*|halbjahr\w*"
    r"|trimestres?|semestres?|semaines?|semanas?|settiman[ae]|trimestr[ei]|semestr[ei])\b|\b[qh][1-4]\b",
    re.IGNORECASE,
)
_FISCAL_RE = re.compile(r"\bfy\s?\d|\b(?:fiscal|financial|tax|academic|school)\b", re.IGNORECASE)


def is_vague(question: str) -> bool:
    """ "In early 2027", "in the summer", "the second half of January"."""

    return _VAGUE_RE.search(question) is not None


def names_part_of_year(question: str) -> bool:
    return _FINER_RE.search(question) is not None


def part_of_year(question: str) -> tuple[datetime.date, datetime.date] | None:
    """The first and last day of the one quarter or half of a year the question names; None
    when it names none, several, no year with it, or one of a financial year."""

    parts = parts_of_year(question)
    if len(parts) != 1 or _FISCAL_RE.search(question):
        return None
    name, _, year = parts.pop().partition(" ")
    if not year or len(set(re.findall(rf"(?<!\d){_YEAR}(?!\d)", question))) > 1:
        return None
    months = 3 if name[0] == "Q" else 6
    last = int(name[1]) * months
    after = datetime.date(int(year) + last // 12, last % 12 + 1, 1)
    first = datetime.date(int(year), last - months + 1, 1)
    return first, after - datetime.timedelta(days=1)


_SPANNED_RE = re.compile(
    r"\b(?:between|from|since|until|till|through|zwischen|von|vom|bis|seit|entre|depuis|jusqu\w*|desde"
    r"|hasta|dal?|fino|at[ée])\b",
    re.IGNORECASE,
)


def lists_dates(question: str) -> bool:
    """ "In January and March", "in 2026 and 2028": not the time from one to the other."""

    if _SPANNED_RE.search(question):
        return False
    joined = r"(?:\s*,\s*|,?\s+(?:and|und|et|y|e|or|oder|ou|o)\s+)(?:in\s+|im\s+|en\s+|em\s+)?"
    month = rf"{MONTH_NAME}(?:\s+{_YEAR})?"
    # "March, 2026" is one month.
    listed = rf"\b(?:{month}{joined}{MONTH_NAME}|{_YEAR}{joined}(?:{MONTH_NAME}|{_YEAR}))\b"
    return re.search(listed, question, re.IGNORECASE) is not None

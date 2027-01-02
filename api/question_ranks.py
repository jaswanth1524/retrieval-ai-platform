"""What a question asks of a sheet beyond one plain figure: the second highest, the top
three, a share of the whole or a difference. Read from its own words: a model asked to fill
in a calculation leaves these out, and the largest row came back for "the third largest",
the total of everything for "the top three", both called exact."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from api.calculation import PLACES_MAX


@dataclass(frozen=True)
class Place:
    """The ``count`` rows (or groups) from one end, or with ``nth`` the last of them alone:
    "the third largest" is the last of the top three."""

    count: int
    end: Literal["top", "bottom"]
    nth: bool = False
    # What ranks them, where the word says so: "latest" a date, "oldest" an age or a date.
    of: Literal["", "date", "age"] = ""
    # Where in the question what is ranked starts, right after these words.
    at: int = field(default=0, compare=False)


_COUNTS = {
    word: number
    for number, words in enumerate(
        (
            "two zwei deux dos dois due",
            "three drei trois tres três tre",
            "four vier quatre cuatro quatro quattro",
            "five fünf cinq cinco cinque",
            "six sechs seis sei",
            "seven sieben sept siete sete sette",
            "eight acht huit ocho oito otto",
            "nine neun neuf nueve nove",
            "ten zehn dix diez dez dieci",
        ),
        start=2,
    )
    for word in words.split()
}
_ORDINALS = {
    word: number
    for number, words in enumerate(
        (
            "second 2nd deuxième segundo segunda secondo seconda zweit zweite zweiten next",
            "third 3rd troisième tercer tercera terceiro terceira terzo terza dritt dritte dritten",
            "fourth 4th quatrième cuarto cuarta viert vierte vierten",
            "fifth 5th cinquième quinto quinta fünft fünfte fünften",
            "sixth 6th",
            "seventh 7th",
            "eighth 8th",
            "ninth 9th",
            "tenth 10th",
        ),
        start=2,
    )
    for word in words.split()
}
_TOP = (
    r"(?:top|highest|largest|biggest|greatest|most|best|longest|heaviest|busiest|oldest|dearest"
    r"|costliest|priciest|latest|newest|strongest|h[öo]chste[nrms]?|gr[öo](?:ß|ss)te[nrms]?"
    r"|teuerste[nrms]?|beste[nrms]?|l[äa]ngste[nrms]?|schwerste[nrms]?"
    r"|plus|m[áa]s|mais|pi[ùu]|mayor(?:es)?|maior(?:es)?|mejor(?:es)?|melhor(?:es)?|maggior[ei]?)"
)
_BOTTOM = (
    r"(?:bottom|lowest|smallest|least|fewest|worst|shortest|lightest|cheapest|youngest|earliest"
    r"|weakest|quietest|niedrigste[nrms]?|kleinste[nrms]?|billigste[nrms]?|k[üu]rzeste[nrms]?"
    r"|leichteste[nrms]?|moins|menos|menor(?:es)?|meno|minor[ei]?)"
)
_END = rf"(?:(?P<top>{_TOP})|(?P<bottom>{_BOTTOM}))"


def _any_of(words: dict[str, int]) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


# "The second highest", "third-largest", "the next biggest", "zweithöchste", "la segunda venta
# más alta". A day or a part of a year isn't a rank ("the second quarter's highest").
_NTH_RE = re.compile(
    rf"\b(?P<ordinal>{_any_of(_ORDINALS)})[\s-]*(?:(?:plus|la|le)\s+)?{_END}(?!\w)"
    rf"|\b(?P<ordinal2>{_any_of(_ORDINALS)})\s+(?!quarter|half|month|week|day|year)"
    rf"[^\W\d_]+\s+(?P<after>m[áa]s|mais|pi[ùu]|plus|menos|meno|moins)\b",
    re.IGNORECASE,
)
# "Came second in total revenue", "in second place", "the runner-up".
_CAME_RE = re.compile(
    rf"\b(?:c[ao]mes?|ranks?|ranked|placed|finished|is|was|are|were)\s+(?P<ordinal>{_any_of(_ORDINALS)})\s+(?:in|by|for|on)\b"
    rf"|\bin\s+(?P<ordinal2>{_any_of(_ORDINALS)})\s+place\b|\b(?P<runner>runners?-up)\b",
    re.IGNORECASE,
)
_NUMBER = rf"(?P<count>\d{{1,4}}|{_any_of(_COUNTS)})"
# "The top 3", "the three largest", "the highest two", "die drei größten", "las tres ventas
# más altas", "which two suppliers delivered the least".
_FIRST_FEW_RES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"\b{_END}\s+{_NUMBER}\b(?!\s*(?:%|per\s?cent|percent|quartile))",
        rf"(?<![\w.,]){_NUMBER}\s+(?:single\s+|individual\s+)?(?:les\s+)?{_END}(?!\w)",
        rf"(?<![\w.,]){_NUMBER}\s+[^\W\d_]+\s+(?:les\s+|las\s+|los\s+|le\s+|i\s+|as\s+|os\s+)?"
        r"(?:(?P<top>m[áa]s|mais|pi[ùu]|plus)|(?P<bottom>menos|meno|moins))(?!\w)",
        rf"(?<![\w.,]){_NUMBER}\s+(?:[^\W\d_]+\s+){{1,3}}(?:with|having|that\s+ha(?:ve|d)|mit|avec|con|com)"
        rf"\s+(?:the\s+|de[nrm]\s+|les?\s+|la\s+|las\s+|los\s+|el\s+)?{_END}(?!\w)",
        rf"\b(?:which|what|who|welche|quel(?:le)?s|qu[ée]|quais|quali)\s+(?:(?:are|were)\s+)?(?:the\s+)?{_NUMBER}"
        rf"\s+[^\W\d_][^?!.;:]*?\b{_END}(?!\w)",
    )
)
# Two places at once, a share of the rows or one place in each group: not worked out.
_NOT_ONE_PLACE_RE = re.compile(
    rf"\b(?:{_any_of(_ORDINALS)})\s+(?:and|or|to|und|et|y|e)\s+(?:the\s+)?(?:{_any_of(_ORDINALS)})\b"
    rf"|\b{_TOP}\s+\d+(?:\.\d+)?\s*(?:%|per\s?cent)|\b(?:quartile|percentile)\b"
    rf"|\b(?:second|next|third)[\s-]+(?:to|from)\s+(?:the\s+)?(?:last|bottom)\b|\bpenultimate\b"
    r"|\bsecond[\s-]+last\b",
    re.IGNORECASE,
)


def asked_place(question: str) -> Place | None:
    """The rank or the first few a question names, None when it names none."""

    found = _NTH_RE.search(question)
    if found is not None:
        ordinal = found["ordinal"] or found["ordinal2"]
        low = found["bottom"] or (found["after"] or "").lower() in ("menos", "meno", "moins")
        end: Literal["top", "bottom"] = "bottom" if low else "top"
        return Place(_ORDINALS[ordinal.lower()], end, True, _ranked_by(found), found.end())
    for pattern in _FIRST_FEW_RES:
        found = pattern.search(question)
        if found is not None:
            said = found["count"].lower()
            count = int(said) if said.isdecimal() else _COUNTS[said]
            if 1 <= count <= PLACES_MAX:
                end = "bottom" if found["bottom"] else "top"
                # "Which two suppliers delivered the least": the noun follows the number.
                return Place(count, end, False, _ranked_by(found), found.start("count"))
    found = _CAME_RE.search(question)
    if found is not None:
        ordinal = found["ordinal"] or found["ordinal2"]
        place = 2 if found["runner"] else _ORDINALS[ordinal.lower()]
        return Place(place, "top", nth=True, at=found.end())
    return None


def _ranked_by(found: re.Match[str]) -> Literal["", "date", "age"]:
    word = (found["top"] or found["bottom"] or "").lower()
    if word in ("latest", "newest", "earliest"):
        return "date"
    return "age" if word in ("oldest", "youngest") else ""


def asks_for_several_places(question: str) -> bool:
    """A place that can't be worked out as one: "the second and third", "the top 10%"."""

    return _NOT_ONE_PLACE_RE.search(question) is not None


# "What percentage of the orders were returned?", "the share of each region". Not "a
# percentage" that a column holds: see ``question_calculations``.
_SHARE_RE = re.compile(
    r"\b(?:what|which)\s+(?:%|per\s?cent(?:age)?|share|proportion|fraction|part)\s+of\b"
    r"|\b(?:per\s?cent(?:age)?|share|proportion|fraction)s?\s+of\b"
    r"|\b(?:per\s?cent(?:age)?|share|proportion|fraction)\s+(?:does|do|did|has|have|is|are|was|were)\b"
    r"|%\s+of\b|\b(?:as|in)\s+(?:a\s+)?(?:%|per\s?cent(?:age)?s?)\b|\bhow\s+large\s+a\s+(?:share|part)\b"
    r"|\b(?:prozent(?:satz|ualer?)?|anteil)\b|\b(?:pourcentage|porcentaje|porcentagem|percentuale)\b"
    r"|\b(?:quelle\s+part|qu[ée]\s+parte|que\s+parte|quale\s+quota)\b",
    re.IGNORECASE,
)
_COMPARED = (
    r"(?:more|less|fewer|higher|lower|larger|smaller|bigger|greater|longer|shorter|heavier"
    r"|lighter|older|newer|cheaper|dearer|better|worse)"
)
# "How much more did East sell than West?", "the difference between January and February", "the
# growth from 2024 to 2025". "More than 400 kg" is a condition.
_DIFFERENCE_RE = re.compile(
    rf"\bdifferences?\b|\bgap\s+between\b|\bhow\s+(?:much|many)\s+{_COMPARED}\b"
    r"|\b(?:by\s+how\s+(?:much|many)|how\s+much)\b[^?!.;]*\b(?:exceed|outs[eo]l|grow|grew|increas"
    r"|decreas|declin|drop|fall|fell|r[io]se|changed|change\s+(?:from|between|since)|differ)\w*"
    r"|\b(?:growth|increase|decrease|change|drop|rise|decline)\s+(?:in\s+[^?!.;]*?\s)?"
    r"(?:from|between|since|over)\b"
    r"|\b(?:unterschied|differenz|diff[ée]rence|diferencia|diferença|differenza)\b",
    re.IGNORECASE,
)
_OF_THE_EXTREMES_RE = re.compile(rf"{_TOP}\b.*\b{_BOTTOM}|{_BOTTOM}\b.*\b{_TOP}", re.IGNORECASE)


def asks_for_share(question: str) -> bool:
    return _SHARE_RE.search(question) is not None


def asks_for_difference(question: str) -> bool:
    return _DIFFERENCE_RE.search(question) is not None


def of_the_extremes(question: str) -> bool:
    """A difference "between the highest and the lowest"."""

    return asks_for_difference(question) and _OF_THE_EXTREMES_RE.search(question) is not None

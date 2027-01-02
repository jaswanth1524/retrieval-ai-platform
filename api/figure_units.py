"""The units beside a text's figures, so "30 days" isn't taken for "30 hours", "$500" for
"€500", "9:30 pm" for "9:30 am" or "Q1 2026" for "Q3 2026", and "90 minutes" is known to
be what "1.5 hours" says.

A unit counts against a claim only when the passage gives that very number with another
unit of the same kind, and nowhere with the claimed one, an equal amount, or no unit that
is known here: a unit this module can't read never makes an answer look wrong."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Set
from dataclasses import dataclass
from decimal import Decimal

from api.figure_dates import MONTHS
from api.number_scales import SCALE_NAMES, SCALES, digits_of, shifted


@dataclass(frozen=True)
class _Unit:
    """``name`` is how the unit is shown. Amounts in units that share a ``base`` can be
    told equal: ``factor`` of them make one."""

    name: str
    kind: str
    base: str = ""
    factor: Decimal = Decimal(1)


def _units() -> dict[str, _Unit]:
    table: dict[str, _Unit] = {}
    for name, kind, base, factor, spellings in (
        # In the languages answers come in, as far as a word is clear: "min" is, a lone
        # "m", "d" or "pounds" isn't. Written as in running text: a table's "25 Hours per
        # week" is the next column's heading.
        ("seconds", "time", "s", 1, "seconds secs sec Sekunden secondes segundos secondi"),
        ("minutes", "time", "s", 60, "minutes minute mins min Minuten Minute minutos minuti"),
        ("hours", "time", "s", 3600, "hours hour hrs hr h Stunden Stunde heures horas ore uur"),
        ("days", "time", "s", 86400, "days day Tage Tagen Tag jours jour días dias giorni dagen"),
        ("weeks", "time", "s", 604800, "weeks week Wochen Woche semaines semanas settimane weken"),
        ("months", "time", "mo", 1, "months month Monate Monaten Monat mois meses mesi maanden"),
        ("years", "time", "mo", 12, "years year yrs yr Jahre Jahren Jahr ans años anos anni jaar"),
        ("KB", "data", "B", 10**3, "KB kB kilobytes"),
        ("MB", "data", "B", 10**6, "MB megabytes"),
        ("GB", "data", "B", 10**9, "GB gigabytes"),
        ("TB", "data", "B", 10**12, "TB terabytes"),
        ("mg", "weight", "mg", 1, "mg milligrams"),
        ("g", "weight", "mg", 10**3, "g grams gram"),
        ("kg", "weight", "mg", 10**6, "kg kilograms kilos"),
        ("tonnes", "weight", "mg", 10**9, "tonnes tonne tons"),
        ("lb", "weight", "", 1, "lb lbs"),
        ("mm", "length", "mm", 1, "mm millimetres millimeters"),
        ("cm", "length", "mm", 10, "cm centimetres centimeters"),
        ("metres", "length", "mm", 10**3, "metres metre meters meter"),
        ("km", "length", "mm", 10**6, "km kilometres kilometers"),
        ("inches", "length", "", 1, "inches inch"),
        ("feet", "length", "", 1, "feet foot ft"),
        ("miles", "length", "", 1, "miles mile"),
    ):
        unit = _Unit(name, kind, base, Decimal(factor))
        table.update(dict.fromkeys(spellings.split(), unit))
    return table


_WORDS = _units()
# Every dollar is "dollars", as a document rarely says whose. Not "¥" (yen or yuan), "kr" or
# "pounds" (a weight too): what stands with those has no unit here.
_MONEY = {
    spelling: _Unit(name, "money")
    for name, spellings in (
        ("dollars", "$ us$ usd dollars dollar"),
        ("euros", "€ eur euros euro"),
        ("pounds sterling", "£ gbp"),
        ("rupees", "₹ inr rupees"),
        ("francs", "chf francs"),
        ("yen", "jpy yen"),
    )
    for spelling in spellings.split()
}
_BY_NAME = {unit.name: unit for unit in (*_WORDS.values(), *_MONEY.values())}


def _any_of(words: Iterator[str] | Set[str] | dict[str, _Unit]) -> str:
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


_NUMBER = r"\d{1,15}(?:[.,]\d{1,9})?(?![.,:/]?\d)"
_SCALE = rf"(?:\s*(?P<scale>(?i:{_any_of(set(SCALES))}|(?<=\d)[mb]))(?!\w))?"
_MEASURE_RE = re.compile(
    rf"(?:(?<!\w)(?P<before>(?i:{_any_of(_MONEY)}))[ ]?|(?<![\w.,:/]))(?P<number>{_NUMBER}){_SCALE}"
    # "a 30-day period", "10 working days".
    r"(?:[ ]?-?[ ]?(?:(?:(?P<working>working|business)|calendar|consecutive|full|paid|unpaid)[ ])?"
    rf"(?:(?P<after>(?i:{_any_of(_MONEY)}))(?!\w)|(?P<unit>{_any_of(_WORDS)}|(?<=-)second)(?![\w/²³])))?"
)
# "1 hour 30 minutes", "2 hours and 15 minutes": one amount.
_JOINED_RE = re.compile(r"\s*(?:,?\s*and\s+|,\s*)?")
# A German, French or Spanish thousand, or an English decimal: read as neither.
_EITHER_RE = re.compile(r"\d{1,3}\.\d{3}")

_PERIODS = {
    "hour": "hour", "hourly": "hour", "day": "day", "daily": "day", "week": "week",
    "weekly": "week", "month": "month", "monthly": "month", "year": "year", "yearly": "year",
    "annum": "year", "annually": "year",
}  # fmt: skip
_PERIOD_NAMES = tuple(dict.fromkeys(_PERIODS.values()))
_RATE_RE = re.compile(
    r"(?P<written>(?<![\w.,:/])(?:(?i:us)?[$€£₹]|(?i:eur|usd|gbp|inr|chf)[ ]?)?"
    rf"(?P<number>{_NUMBER}){_SCALE}[ ]?(?P<percent>%|(?i:per ?cent)\b)?)"
    r"(?:[ ]?[€£$₹]|(?:[ ][a-z]+){0,3}?)"
    r"(?:[ ]?/[ ]?|[ ](?:(?:per|an?|each|every)[ ]"
    r"(?:calendar|financial|fiscal|leave|working|business|full|tax|school|academic)?[ ]?)?)"
    rf"(?P<period>{_any_of(set(_PERIODS))})(?!\w)"
)

_CLOCK_RE = re.compile(
    r"(?<![\d.,:])(1[0-2]|0?[1-9])(?:[:.]([0-5]\d))?\s*([ap])\.?m\b\.?", re.IGNORECASE
)
_CLOCK_24_RE = re.compile(r"(?<![\d.,:])([01]?\d|2[0-4]):([0-5]\d)(?!\d)")
_CLOCK_WORDS = {"noon": 720, "midday": 720, "midnight": 0}

_ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "last": 4,
}  # fmt: skip
_PART_YEAR = r"(?:[ ,/'-]{0,3}(?:of[ ])?(?:fy[ ]?)?(?P<year>(?:20)?\d\d)(?![\d,.]\d|\w|[ ]?%))?"
_PART_RE = re.compile(
    r"(?:(?<![\w.])(?P<first>20\d\d)[ /-]{0,3})?(?<![\w])"
    r"(?:(?P<short>[qh][1-4])(?:\s*(?:[-–—]|to|through|and|&)\s*(?P<last>[qh][1-4]))?"
    rf"|(?P<nth>{_any_of(set(_ORDINALS))})[ -](?P<part>quarter|half))(?!\w){_PART_YEAR}",
    re.IGNORECASE,
)
_EVERY_PART_RE = re.compile(
    r"\b(?:quarterly|(?:each|every|all|per|four)(?: four)? quarters?)\b", re.IGNORECASE
)

# A sign: not a range ("10 -20"), a code ("A-5") or a list item's dash.
_MINUS_RE = re.compile(r"(?<=[\s(:=])(?<![\d%°)][\s])[-−–](?=[$€£₹]?(\d{1,15}(?:\.\d{1,9})?))")
_ANY_MINUS_RE = re.compile(r"[-−–(]\s?[$€£₹]?(\d{1,15}(?:\.\d{1,9})?)")
# What an answer may write with a minus: in the languages answers come in, and broadly, as
# one of these anywhere in the passage is enough.
_BELOW_RE = re.compile(
    r"\b(?:minus|negativ|below|sub-?zero|loss|lost|los[ei]|decreas|declin|drop|fell|fall|down|"
    r"low|less|reduc|deficit|shr[aiu]nk|under|deduct|subtract|debit|credit|refund|cut|short|"
    r"behind|discount|sav[ei]|slip|shed|contract|off\b|unter|verl|sank|sink|gesunk|rückg|wenig|"
    r"baiss|perte|moins|dimin|menos|bajo|caíd|cay|pérd|perd|meno|cal[oi])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Measure:
    start: int
    end: int
    number: str  # As written: "2.5" of "2.5 million dollars".
    scale: str
    unit: _Unit
    working: bool

    @property
    def digits(self) -> str:
        return _in_digits(self.number, self.scale)

    @property
    def shown(self) -> str:
        parts = (self.number, self.scale, "working" if self.working else "", self.unit.name)
        return " ".join(part for part in parts if part)


def _in_digits(number: str, scale: str) -> str:
    power = next((power for power, name in SCALE_NAMES.items() if name == scale), 0)
    return shifted(number, power)


def _scale_name(written: str | None, money: bool) -> str | None:
    """ "million" for "m" beside money, "" for no scale; None when it can't be told."""

    if not written:
        return ""
    if written.lower() in ("m", "b"):
        return {"m": "million", "b": "billion"}[written.lower()] if money else None
    return SCALE_NAMES[SCALES[written.lower()]]


def _measures(text: str) -> list[_Measure]:
    found: list[_Measure] = []
    for match in _MEASURE_RE.finditer(text):
        money = match["before"] or match["after"]
        unit = _MONEY[money.lower()] if money else _WORDS.get(match["unit"] or "")
        if match["unit"] == "second":
            unit = _WORDS["seconds"]
        scale = _scale_name(match["scale"], bool(money))
        if unit is None or scale is None or _EITHER_RE.fullmatch(match["number"]):
            continue
        number = digits_of(match["number"])
        found.append(
            _Measure(match.start(), match.end(), number, scale, unit, bool(match["working"]))
        )
    return found


def _amount(measure: _Measure) -> Decimal | None:
    """The measure in its base unit, where it can be told equal to others."""

    if not measure.unit.base or measure.working:
        return None
    return Decimal(measure.digits) * measure.unit.factor


def _equal(base: str, amount: Decimal) -> str:
    return f"= {amount.normalize():f} {base}"


def _joined(text: str, measures: list[_Measure]) -> Iterator[list[_Measure]]:
    """Runs of measures that make one amount: "1 hour 30 minutes"."""

    run: list[_Measure] = []
    for measure in [each for each in measures if _amount(each) is not None]:
        last = run[-1] if run else None
        if (
            last is not None
            and last.unit.base == measure.unit.base
            and last.unit.factor > measure.unit.factor
            and _JOINED_RE.fullmatch(text, last.end, measure.start)
        ):
            run.append(measure)
            continue
        if len(run) > 1:
            yield run
        run = [measure]
    if len(run) > 1:
        yield run


def _rates(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Where each rate's number stands, its digits ("5%" keeps its sign), and its period."""

    for match in _RATE_RE.finditer(text):
        written = match["written"]
        scale = _scale_name(match["scale"], not written[0].isdigit())
        if scale is None or _EITHER_RE.fullmatch(match["number"]):
            continue
        number = _in_digits(digits_of(match["number"]), scale) + ("%" if match["percent"] else "")
        yield *match.span("written"), number, _PERIODS[match["period"]]


def _clock(match: re.Match[str]) -> tuple[str, int]:
    """ "9:30 pm", and its minute of the day."""

    half = match[3].lower()
    minutes = match[2] or "00"
    minute = (int(match[1]) % 12 + (12 if half == "p" else 0)) * 60 + int(minutes)
    return f"{int(match[1])}:{minutes} {half}m", minute


def parts_of_year(text: str) -> set[str]:
    """The quarters and halves of a year ``text`` names: "Q1 2026", or "Q1" with no year."""

    found: set[str] = set()
    for match in _PART_RE.finditer(text):
        year = match["first"] or match["year"] or ""
        year = f" 20{year}" if len(year) == 2 else f" {year}" if year else ""
        if match["nth"]:
            number = _ORDINALS[match["nth"].lower()]
            letter = "Q" if match["part"].lower() == "quarter" else "H"
            last = number = min(number, 4 if letter == "Q" else 2)
        else:
            letter, number = match["short"][0].upper(), int(match["short"][1])
            last = int(match["last"][1]) if match["last"] else number
        found.update(f"{letter}{each}{year}" for each in range(number, last + 1))
    return found


def units_claimed(text: str) -> set[str]:
    """What a claim's figures say with their units: "30 days", "1 hours 30 minutes",
    "2.5 million dollars", "50 per month", "9:30 pm", "Q1 2026", "-5"."""

    measures = _measures(text)
    found = {measure.shown for measure in measures}
    found.update(" ".join(each.shown for each in run) for run in _joined(text, measures))
    found.update(f"{number} per {period}" for _, _, number, period in _rates(text))
    found.update(_clock(match)[0] for match in _CLOCK_RE.finditer(text))
    found.update(f"-{digits_of(match[1])}" for match in _MINUS_RE.finditer(text))
    return found | parts_of_year(text)


def units_stated(text: str, figures: Callable[[str], Set[str]]) -> set[str]:
    """What ``text`` may be cited for. ``figures`` reads every figure of a text, in every
    way: what it finds besides the ones with a unit has none that is known ("bare 30"),
    and besides those with a period, none either ("flat 50")."""

    measures = _measures(text)
    found = {f"{measure.digits} {measure.unit.name}" for measure in measures}
    for run in ([measure] for measure in measures):
        amount = _amount(run[0])
        if amount is not None:
            found.add(_equal(run[0].unit.base, amount))
    for run in _joined(text, measures):
        total = sum((_amount(each) or Decimal(0) for each in run), Decimal(0))
        found.add(_equal(run[0].unit.base, total))
    clocks = list(_CLOCK_RE.finditer(text))
    for match in clocks:
        shown, minute = _clock(match)
        found |= {shown, _equal("clock", Decimal(minute))}
    for match in _CLOCK_24_RE.finditer(text):
        found.add(_equal("clock", Decimal(int(match[1]) % 24 * 60 + int(match[2]))))
    lowered = text.lower()
    found.update(
        _equal("clock", Decimal(minute)) for word, minute in _CLOCK_WORDS.items() if word in lowered
    )
    with_unit = [(each.start, each.end) for each in measures] + [each.span() for each in clocks]
    if with_unit:
        found |= {f"bare {figure}" for figure in figures(_without(text, with_unit))}
    rates = list(_rates(text))
    found.update(f"{number} per {period}" for _, _, number, period in rates)
    if rates:
        spans = [(start, end) for start, end, _, _ in rates]
        found |= {f"flat {figure}" for figure in figures(_without(text, spans))}
    found |= parts_of_year(text)
    if _EVERY_PART_RE.search(text):
        found |= {f"Q{number}" for number in range(1, 5)}
    found.update(f"-{digits_of(match[1])}" for match in _ANY_MINUS_RE.finditer(text))
    if _BELOW_RE.search(text):
        found.add("below")
    return found


def _without(text: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        text = f"{text[:start]}; {text[end:]}"
    return text


_SHOWN_RE = re.compile(
    rf"(\d[\d.]*)(?: ({'|'.join(SCALE_NAMES.values())}))?( working)? ({_any_of(_BY_NAME)})(?!\w)"
)
_SHOWN_RATE_RE = re.compile(rf"(\d[\d.]*%?) per ({'|'.join(_PERIOD_NAMES)})")
_SHOWN_CLOCK_RE = re.compile(r"(\d{1,2}):(\d\d) ([ap])m")
_SHOWN_PART_RE = re.compile(r"([QH])([1-4])(?: (\d{4}))?")


def _shown_measures(figure: str) -> list[_Measure]:
    return [
        _Measure(0, 0, match[1], match[2] or "", _BY_NAME[match[4]], bool(match[3]))
        for match in _SHOWN_RE.finditer(figure)
    ]


def figures_said_otherwise(claimed: Set[str], available: Set[str]) -> set[str]:
    """The numbers of ``claimed`` whose amount ``available`` gives in another unit: the 90
    of "90 minutes" where the passage says "1.5 hours"."""

    found: set[str] = set()
    for figure in claimed:
        measures = _shown_measures(figure)
        amounts = [amount for each in measures if (amount := _amount(each)) is not None]
        if amounts and len(amounts) == len(measures):
            if _equal(measures[0].unit.base, sum(amounts, Decimal(0))) in available:
                found.update(each.number for each in measures)
    return found


def unit_differs(figure: str, available: Set[str]) -> bool | None:
    """Whether ``available`` gives ``figure`` (one of ``units_claimed``) with another unit
    only. None for a figure of another sort."""

    if figure.startswith("-"):
        number = figure[1:]
        return number in available and figure not in available and "below" not in available
    part = _SHOWN_PART_RE.fullmatch(figure)
    if part is not None:
        return _part_differs(part[1], int(part[2]), part[3], available)
    clock = _SHOWN_CLOCK_RE.fullmatch(figure)
    if clock is not None:
        minute = _clock_minute(clock)
        number = shifted(f"{clock[1]}.{clock[2]}", 0)
        other = f"{clock[1]}:{clock[2]} {'p' if clock[3] == 'a' else 'a'}m"
        return (
            other in available
            and _equal("clock", Decimal(minute)) not in available
            and f"bare {number}" not in available
        )
    rate = _SHOWN_RATE_RE.fullmatch(figure)
    if rate is not None:
        number = rate[1]
        return (
            figure not in available
            and f"flat {number}" not in available
            and any(f"{number} per {period}" in available for period in _PERIOD_NAMES)
        )
    measures = _shown_measures(figure)
    if not measures:
        return None
    if len(measures) > 1:
        return False  # Each of its parts is a figure of its own.
    (measure,) = measures
    number, unit = measure.digits, measure.unit
    if f"{number} {unit.name}" in available or f"bare {number}" in available:
        return False
    amount = _amount(measure)
    if amount is not None and _equal(unit.base, amount) in available:
        return False
    return any(
        f"{number} {other.name}" in available
        for other in _BY_NAME.values()
        if other.kind == unit.kind
    )


def _clock_minute(shown: re.Match[str]) -> int:
    return (int(shown[1]) % 12 + (12 if shown[3] == "p" else 0)) * 60 + int(shown[2])


def _part_differs(letter: str, number: int, year: str | None, available: Set[str]) -> bool:
    """Another quarter (or half) of that year is named, and nothing of the claimed one:
    not itself, a month of it, nor the half it is in."""

    def named(letter: str, number: int) -> bool:
        years = [year] if year else []
        stated = {f"{letter}{number}", *(f"{letter}{number} {each}" for each in years)}
        if stated & available:
            return True
        return not year and any(each.startswith(f"{letter}{number} ") for each in available)

    size = 3 if letter == "Q" else 6
    others = [each for each in range(1, 12 // size + 1) if each != number]
    if named(letter, number) or not any(named(letter, each) for each in others):
        return False
    if letter == "Q" and named("H", (number + 1) // 2):
        return False
    if letter == "H" and any(named("Q", each) for each in (number * 2 - 1, number * 2)):
        return False
    months = set(MONTHS[(number - 1) * size : number * size])
    return not any(months & set(each.split()) for each in available)

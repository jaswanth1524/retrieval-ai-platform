"""Checks of an answer against the passages it cites: exact spans (the quote each claim
rests on), unsupported claims and unsupported numbers. No model involved."""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from api.chunking import sentence_spans
from api.citation_markers import (
    _ANSWER_SENTENCE_RE,
    _CITATION_RE,
    CitationSpan,
    SourceCitation,
    cited_numbers,
)
from api.citation_refusals import (
    opens_with_a_refusal,
)
from api.reranking import RerankedChunk
from api.text_language import in_another_language

# Exact spans. No model involved: each answer sentence's content words are matched
# against the cited chunk's sentences (and pairs of them, for a claim that spans two),
# and the best-covering one is quoted. Below these bars nothing is claimed, rather than
# highlighting a passage that merely shares a word or two with the answer.
SPAN_MIN_SHARED_WORDS = 2
SPAN_MIN_COVERAGE = 0.3
MAX_SPANS_PER_SOURCE = 3
_WORD_RE = re.compile(r"\w+")
_STOPWORDS = frozenset(
    "a an and are as at be been but by can could do does for from had has have how if in "
    "into is it its may might must no not of on or our shall should so such than that the "
    "their them then there these they this those to was we were what when where which "
    "who whom why will with would you your".split()
)
# The same for the other languages answers come in (es, de, fr, pt, it): their
# articles, prepositions, conjunctions, pronouns and auxiliaries. Without them a
# Spanish sentence and an unrelated source sentence shared "el", "de", "que" — enough
# for a backfilled citation. Less the ones that are also everyday English words ("son",
# "plus", "par", "no"…), so English answers match as before.
_STOPWORDS_OTHER = frozenset(
    word
    for words in (
        # Spanish
        (
            "el la los las un una unos unas lo le les de del al en con por para sin sobre "
            "entre hasta desde y o u pero que qué como cómo es son está están ser fue ha "
            "han hay se su sus este esta estos estas ese esa más muy también cuando donde "
            "cada todo todos toda todas puede pueden debe"
        ).split(),
        # German
        (
            "der das den dem des ein eine einen einem einer eines und oder aber von zu zum "
            "zur mit auf für im ins bei aus nach über unter ist sind war wird werden wurde "
            "hat haben kann können muss müssen sie es er ihr ihre sich nicht kein keine "
            "auch noch dass wenn wie jede jeder jedes alle"
        ).split(),
        # French
        (
            "le les une des du au aux et ou mais dans pour avec sans sur sous par entre est "
            "sont été être avoir ont il elle ils elles se ce cette ces qui que dont ne pas "
            "plus aussi chaque tout tous toute toutes peut doit leur leurs sa ses son"
        ).split(),
        # Portuguese
        (
            "o os um uma uns umas do da dos das no na nos nas ao aos em com por pela pelo "
            "para sem sobre entre e ou mas que é são foi ser estar tem têm se seu sua seus "
            "suas este esta esse essa mais muito também cada todo todos pode deve"
        ).split(),
        # Italian
        (
            "il lo gli i uno di da dei degli delle della dello nel nella nei sul sulla con "
            "per tra fra ed ma che è sono essere ha hanno si suo sua suoi sue questo questa "
            "quello quella più anche ogni tutto tutti può deve non"
        ).split(),
    )
    for word in words
) - {"son", "come", "also", "plus", "hay", "sin", "par", "todo", "war", "no", "on", "in"}
_LEADING_MARKERS_RE = re.compile(
    r"\s*" + _CITATION_RE.pattern + r"(?:[\s,;]*" + _CITATION_RE.pattern + r")*"
)


_NUMBER_UNITS = {
    word: value
    for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen "
        "fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_NUMBER_TENS = {
    word: value * 10
    for value, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2
    )
}
_NUMBER_SCALES = {"hundred": 100, "thousand": 1000}


def _words(text: str) -> list[str]:
    """Lower-cased words, with spelled-out numbers as digits: a document saying
    "forty-five euros" and an answer saying "45 euros" share the word "45"."""

    words: list[str] = []
    total = current = 0
    in_number = False
    last_unit = False
    last_scale = False
    previous_end = 0

    def flush() -> None:
        nonlocal total, current, in_number, last_unit, last_scale
        if in_number:
            words.append(str(total + current))
        total = current = 0
        in_number = last_unit = last_scale = False

    for match in _WORD_RE.finditer(text):
        word = match.group(0).lower()
        # A number runs across spaces and hyphens only: "five, six" is two numbers.
        # Typographic hyphens too: gpt-5-mini wrote "forty\u2011five".
        if in_number and text[previous_end : match.start()].strip(" -\u2010\u2011\u2012"):
            flush()
        previous_end = match.end()
        if word in _NUMBER_UNITS or word in _NUMBER_TENS:
            value = _NUMBER_UNITS.get(word, 0) + _NUMBER_TENS.get(word, 0)
            tens = current % 100
            # "one two", "twenty thirty": two numbers. Only one to nine join a ten.
            if last_unit or (tens and not (value < 10 and tens >= 20)):
                flush()
            current += value
            in_number = True
            last_unit = word in _NUMBER_UNITS
            last_scale = False
        elif word in _NUMBER_SCALES and in_number:
            if _NUMBER_SCALES[word] == 1000:
                if total:  # "one thousand and two thousand"
                    words.append(str(total))
                total, current = current * 1000, 0
            else:
                if current >= 100:  # "one hundred and two hundred"
                    words.append(str(total + current // 100 * 100))
                    total, current = 0, current % 100
                current = max(current, 1) * 100
            last_unit = False
            last_scale = True
        elif word == "and" and last_scale:
            continue  # "one hundred and five", not "twenty and thirty"
        else:
            flush()
            words.append(word)
    flush()
    return words


def _content_words(text: str) -> set[str]:
    return {
        word
        for word in _words(text)
        if word not in _STOPWORDS
        and word not in _STOPWORDS_OTHER
        and (len(word) > 1 or word.isdigit())
    }


# Chinese and Japanese write no spaces between words, so ``\w+`` reads a whole run of
# characters as one: nothing matched. Their words here are the pairs of adjacent
# characters. All of this leaves text without such characters exactly as it was.
CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
# Their sentences end with no space after: the end mark, then the citation markers and
# closing quotes that belong to the sentence ("…28天假期。[1]」"); the split goes after
# them, or "[1]" was a sentence of its own.
_CJK_SENTENCE_END_RE = re.compile(r"[。！？]+(?:[」』）)”’]|\s*" + _CITATION_RE.pattern + r")*")


def cjk_bigrams(text: str) -> set[str]:
    """Each pair of adjacent Chinese/Japanese characters (empty for any other text)."""

    return {run[i : i + 2] for run in CJK_RUN_RE.findall(text) for i in range(len(run) - 1)}


def apart(text: str) -> str:
    r"""``text`` with its runs of characters blanked, leaving what is written between
    them as words of its own: ``\w+`` reads "使用Kubernetes部署" and "28天" as one."""

    return CJK_RUN_RE.sub(" ", text)


def claim_words(text: str) -> set[str]:
    """What a sentence, a claim's or a source's, is matched by: its content words, and
    in Chinese or Japanese its character pairs."""

    bigrams = cjk_bigrams(text)
    return _content_words(apart(text)) | bigrams if bigrams else _content_words(text)


def cjk_split(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for end in _CJK_SENTENCE_END_RE.finditer(text):
        # Before a space too: "。[1] …" has none the other splitter splits at.
        if end.end() < len(text):
            parts.append(text[start : end.end()])
            start = end.end()
    parts.append(text[start:])
    return parts


def _answer_pieces(answer: str) -> list[str]:
    return [part for piece in _ANSWER_SENTENCE_RE.split(answer) for part in cjk_split(piece)]


def _marker_of_previous(piece: str) -> re.Match[str] | None:
    """The markers opening ``piece`` that belong to the sentence before it: "...twenty
    days. [2] Next..." splits after the period. Not in "[2] states that ...", which goes
    on in lower case: that sentence is about its source."""

    leading = _LEADING_MARKERS_RE.match(piece)
    if leading is None or piece[leading.end() :].lstrip()[:1].islower():
        return None
    return leading


def _cited_sentences(answer: str, max_number: int) -> list[tuple[str, set[int]]]:
    """``answer``'s sentences, each with the source numbers it cites."""

    sentences: list[tuple[str, set[int]]] = []
    for piece in _answer_pieces(answer):
        if not piece.strip():
            continue
        leading = _marker_of_previous(piece) if sentences else None
        if leading is not None:
            sentences[-1][1].update(cited_numbers(leading.group(0), max_number))
            piece = piece[leading.end() :]
        sentences.append((piece, cited_numbers(piece, max_number)))
    return sentences


def _claims_by_source(answer: str, max_number: int) -> dict[int, list[set[str]]]:
    """For each cited source number, the content words of every sentence citing it."""

    claims: dict[int, list[set[str]]] = {}
    for sentence, numbers in _cited_sentences(answer, max_number):
        for number in numbers:
            claims.setdefault(number, []).append(claim_words(_CITATION_RE.sub(" ", sentence)))
    return claims


def _claim_texts(chunk: RerankedChunk) -> tuple[str, ...]:
    """What a claim citing ``chunk`` may rest on: its text, and the calculation over its
    sheet, which stands in none of its rows."""

    if chunk.calculation is None:
        return (chunk.text,)
    return (chunk.text, chunk.calculation.text)


def unsupported_claims(answer: str, chunks: Sequence[RerankedChunk]) -> int:
    """How many of ``answer``'s citing sentences rest on no passage of the sources they
    cite: no span (``_best_span``) in any of them. Out-of-range numbers are ignored; a
    sentence with too few content words to match counts as supported (it claims
    nothing a span could show), and so does one in another language than the passages it
    cites: its words can't be theirs, whatever it says."""

    prose = _CITATION_RE.sub(" ", answer)

    unsupported = 0
    for sentence, numbers in _cited_sentences(answer, len(chunks)):
        words = claim_words(_CITATION_RE.sub(" ", sentence))
        if not numbers or len(words) < SPAN_MIN_SHARED_WORDS:
            continue
        if not any(
            _best_span(words, _span_index(text)) is not None
            for number in numbers
            for text in _claim_texts(chunks[number - 1])
        ) and not in_another_language(prose, [chunks[number - 1].text for number in numbers]):
            unsupported += 1
    return unsupported


_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-"})
_THOUSANDS_RE = re.compile(r"(?<=\d)[,\u202f\u00a0'](?=\d{3}\b)")
_LIST_MARKER_RE = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*\u2022])\s+")


# "09:00" is 9:00 and "2026-03-01" the 1st: not after a decimal point ("0.05").
_LEADING_ZEROS_RE = re.compile(r"(?<![\d.,])0+(?=\d)")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
# A month beside its day or year: "31st of March", "March 31st", "March 2026".
_DATE_RE = re.compile(
    rf"\b(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<after>{_MONTH})"
    rf"|(?P<before>{_MONTH})\.?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?|\d{{4}}))\b",
    re.IGNORECASE,
)
_ORDINAL_RE = re.compile(r"(?<=\d)(?:st|nd|rd|th)\b", re.IGNORECASE)


# "2026-03-01", or its "03-01": with no year only a padded month, as "10-12" is a range.
_ISO_DATE_RE = re.compile(r"\b(?:(\d{4})-(0[1-9]|1[0-2])|(0[1-9]))-(\d{2})\b")


def _months_named(text: str) -> set[str]:
    """The months ``text`` names in a date ("March 1st"), marked as months: a plain "3" in
    a claim isn't backed by one, only the month of a "2026-03-01"."""

    names = [found["after"] or found["before"] for found in _DATE_RE.finditer(text)]
    return {f"month {_MONTHS.index(name[:3].lower()) + 1}" for name in names}


def _numbers(text: str) -> set[str]:
    """The numbers ``text`` states, as digits: "forty-five" and "45" alike,
    "1,000" as "1000", "09" as "9" and the day of "March 31st" as "31"."""

    text = _DATE_RE.sub(lambda found: _ORDINAL_RE.sub("", found.group(0)), text)
    text = _LEADING_ZEROS_RE.sub("", text)
    # Typographic hyphens join number words too: gpt-5-mini wrote "forty\u2011five".
    plain = _THOUSANDS_RE.sub("", text).translate(_HYPHENS)
    return {word for word in _words(plain) if word.isdigit()}


# A count of the sources themselves ("all three policies", "the two documents", "both"),
# as summaries and comparisons write: no figure from a passage (gpt-5-mini's brief of
# three policies was flagged three times for "All three …").
_SOURCE_COUNT_RE = re.compile(
    r"\b(?:all|the|these|those|each of the)\s+"
    r"(?:two|three|four|five|six|seven|eight|nine|ten|[2-9]|10)\b"
    r"(?=\s+(?:documents?|polic(?:y|ies)|files?|sources?|passages?|texts?|versions?|say|"
    r"agree|share|cover|state|describe)\b)",
    re.IGNORECASE,
)
# An amount in cents is the same figure as a fraction of the unit: "thirty cents" is
# what "€0.30" says (gpt-5-mini wrote that, flagged for its 0).
_SUBUNIT_RE = re.compile(r"\b(?:cents?|pence|paise|centimes?)\b", re.IGNORECASE)


# "No one", "one of the managers": no figure.
_ONE_WORD_RE = re.compile(r"\b(?:no one|one of|one another)\b", re.IGNORECASE)
# "9 am" is what "09:00" says: its minutes.
_BARE_HOUR_RE = re.compile(r"\b\d{1,2}\s*(?:[ap]\.?m\b|o['\u2019]clock\b|uhr\b)", re.IGNORECASE)


# "5%" as a figure of its own beside the "5": the "5" alone is also in "0.5%".
_PERCENT_RE = re.compile(r"(?<![\d.,])(\d{1,3})\s*(?:%|per ?cent\b)", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"(?<![\d.,])(\d+)(?:\.(\d+)|,(\d{1,2}))(?![\d]|[.,]\d)(\s*%)?")


def _claim_numbers(claim: str) -> set[str]:
    percentages = {f"{int(number)}%" for number in _PERCENT_RE.findall(claim)}
    return _numbers(_ONE_WORD_RE.sub(" ", _SOURCE_COUNT_RE.sub(" ", claim))) | percentages


def _percentages(text: str, found: set[str]) -> set[str]:
    """What ``text`` may be cited for as whole percentages: each number that isn't only
    the decimals of another (``found`` has those too), and a decimal without its own."""

    decimals: set[str] = set()

    def whole(match: re.Match[str]) -> str:
        decimals.update(_numbers(match[2] or match[3]))
        return f"{match[1]} "

    kept = _numbers(_DECIMAL_RE.sub(whole, text))
    return {f"{number}%" for number in (found - decimals) | kept}


# "9am", "10GB": a figure written against its unit, which an answer writes apart ("9 am").
# In a source only (it adds figures an answer may state); not "1st" or "2nd".
_UNIT_NUMBER_RE = re.compile(r"\b(\d+)(?!(?:st|nd|rd|th)\b)[^\W\d_]{1,3}\b", re.IGNORECASE)
_THOUSANDS_BEFORE_UNIT_RE = re.compile(r"(?<=\d)[,\u202f\u00a0'](?=\d{3}[^\W\d_])")


# "2.5 million", "10k", "1,5 Mio.": what the digits written out say.
_SCALES = {
    "k": 10**3,
    "thousand": 10**3,
    "tsd": 10**3,
    "m": 10**6,
    "mn": 10**6,
    "mio": 10**6,
    "million": 10**6,
    "millions": 10**6,
    "bn": 10**9,
    "billion": 10**9,
}
# At most so many digits: Python refuses to write out a number of 4,300.
_SCALED_RE = re.compile(
    rf"(?<![\w.,])(\d[\d,]{{0,20}}(?:\.\d{{1,9}})?|{'|'.join([*_NUMBER_UNITS, *_NUMBER_TENS])})\s*"
    rf"({'|'.join(sorted(_SCALES, key=len, reverse=True))})\b",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(
    r"(?<![\d.,:])(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m\b\.?", re.IGNORECASE
)


def _written_out(text: str) -> str:
    """``text`` with "2.5 million" as 2500000 and "2:30 pm" as 14:30."""

    def amount(found: re.Match[str]) -> str:
        said = found[1].lower()
        spelled = _NUMBER_UNITS.get(said, _NUMBER_TENS.get(said))
        if spelled is None:
            decimal_comma = re.fullmatch(r"\d+,\d{1,2}", said) is not None
            value = Decimal(said.replace(",", "." if decimal_comma else ""))
        else:
            value = Decimal(spelled)
        value *= _SCALES[found[2].lower()]
        return str(int(value)) if value == int(value) else found[0]

    def time(found: re.Match[str]) -> str:
        hour = int(found[1]) % 12 + (12 if found[3].lower() == "p" else 0)
        return f"{hour}:{found[2] or '00'}"

    return _SCALED_RE.sub(amount, _CLOCK_RE.sub(time, text))


_AND_A_HALF_RE = re.compile(r"\band a half\b", re.IGNORECASE)
# A source's words for a figure an answer may give in digits.
_FIGURES_IN_WORDS = tuple(
    (re.compile(pattern, re.IGNORECASE), figures)
    for pattern, figures in (
        (r"\btwice\b", ("2",)),
        (r"\ba dozen\b", ("12",)),
        (r"\bhalf (?:an|the) hour\b|\bhalf-hour\b", ("30",)),
        # Not "the first half of the year".
        (r"(?<!first )(?<!second )(?<!other )\bhalf (?:of|the|a|an)\b", ("50",)),
        (r"\b(?:a|one) quarter of\b", ("25",)),
        (r"\bthree[- ]quarters of\b", ("75",)),
    )
)


def _source_numbers(text: str) -> set[str]:
    found = _numbers(text)
    written_out = _written_out(text)
    if written_out != text:
        found |= _numbers(written_out)
    ungrouped = _ungrouped(text)
    if ungrouped != text:
        found |= _numbers(ungrouped)
    found.update(_UNIT_NUMBER_RE.findall(_THOUSANDS_BEFORE_UNIT_RE.sub("", text)))
    if _SUBUNIT_RE.search(text) or _BARE_HOUR_RE.search(text):
        found.add("0")
    for words, figures in _FIGURES_IN_WORDS:
        if words.search(text):
            found.update(figures)
    # "0.05" is 5%, whose "5" isn't in "05".
    shares = {
        str(int(value))
        for match in _DECIMAL_RE.finditer(text)
        if match[1] == "0"
        and not match[4]
        and (value := Decimal(f"0.{match[2] or match[3]}") * 100) == int(value)
    }
    found |= shares
    found |= _percentages(text, found) | {f"{share}%" for share in shares}
    if _AND_A_HALF_RE.search(text):
        found.add("5")  # The "5" of 2.5, never 5%.
    return found | _months_named(text)


# "1.200" and "48 000": thousands as German, Spanish and French write them. Never the only
# reading: "1.200" is one and a fifth in English, and a table's "12 249" two figures.
_GROUPED_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:(?:\.\d{3})+|(?: \d{3})+)(?!\.?\d)")


def _ungrouped(text: str) -> str:
    return _GROUPED_RE.sub(lambda found: re.sub(r"[. ]", "", found.group(0)), text)


def claim_figures(claim: str) -> tuple[set[str], ...]:
    """The numbers a claim states, once for each way of reading them."""

    texts = [claim]
    ungrouped = _ungrouped(claim)
    if ungrouped != claim:
        texts.append(ungrouped)
    written_out = _written_out(claim)
    if written_out != claim:
        texts.append(written_out)
    readings = [_claim_numbers(text) for text in texts]
    # "2026-03-01" is also the "1 March 2026" a passage may write.
    months = {f"month {int(found[2] or found[3])}" for found in _ISO_DATE_RE.finditer(claim)}
    if months:
        readings += [_claim_numbers(_ISO_DATE_RE.sub(r"\1 \4", text)) | months for text in texts]
    return tuple(readings)


def figures_missing(figures: Sequence[set[str]], available: set[str]) -> set[str]:
    """What the claim's likeliest reading states and ``available`` doesn't."""

    missing = min((reading - available for reading in figures), key=len, default=set())
    # "7" says it for "7%" too.
    return {each for each in missing if each.removesuffix("%") not in missing - {each}}


# A figure up to twelve is often written as a word, which only English ones are read from.
_SPELLED_OUT_MAX = 12


def figures_missing_across_languages(missing: set[str]) -> set[str]:
    """Of the figures missing from a passage in another language, those it would have
    written as digits: "5 days" is what "f\u00fcnf Tage" says."""

    # Not int() of a long one: Python refuses to read past 4,300 digits.
    return {
        number
        for number in missing
        if not (plain := number.removesuffix("%")).isdecimal()
        or len(plain) > 2
        or int(plain) > _SPELLED_OUT_MAX
    }


def _header_numbers(chunk: RerankedChunk) -> set[str]:
    """The numbers in what the prompt's source line shows the model besides the text:
    the file name and section ("the 2019 file … [7]" names the document, as gpt-5-mini
    wrote of travel_policy_2019_archived.md, and was flagged). Not the page: page 1
    would let a figure wrongly changed to 1 through."""

    header = f"{chunk.filename} {chunk.section or ''}"
    # Underscores and dots join words: "policy_2019_archived" has no number on its own.
    found = _numbers(re.sub(r"[_\W]+", " ", header))
    return found | _percentages(header, found)


# A year: "Under the 2021 remote work policy, …" names which document, as the question did.
_YEAR_RE = re.compile(r"(?:19|20)\d\d")


def _question_years(question: str) -> set[str]:
    """The years ``question`` names. An answer repeating one names the document it was
    asked about, not a figure from a passage: "Under the 2021 remote work policy,
    employees may work remotely up to two days a week [1]" was flagged (pass 41), the
    year being only in the document's upload date. Only years: "Do we get 30 days?"
    answered with "30 days [1]" must still be checked against the passage."""

    return {number for number in _numbers(apart(question)) if _YEAR_RE.fullmatch(number)}


def unsupported_numbers(answer: str, chunks: Sequence[RerankedChunk], question: str = "") -> int:
    """How many of ``answer``'s citing sentences state a number that none of the
    passages they cite contains — a figure the model got wrong, or took from another
    passage. A cited passage counts with the neighbour text the prompt gave it (what the
    model read), and a year the question names counts too (``_question_years``). A list
    item's own number ("2. Submit…") isn't a claim, nor is a sentence declining to
    answer (it repeats the question's numbers); out-of-range citations are ignored."""

    asked = _question_years(question)
    prose = _CITATION_RE.sub(" ", answer)
    found = 0
    for sentence, cited in _cited_sentences(answer, len(chunks)):
        claim = _LIST_MARKER_RE.sub("", _CITATION_RE.sub(" ", sentence))
        numbers = () if opens_with_a_refusal(claim) else claim_figures(apart(claim))
        if not cited or not any(numbers):
            continue
        available: set[str] = set(asked)
        for number in cited:
            chunk = chunks[number - 1]
            read = apart(chunk.prompt_text)
            available |= _source_numbers(read) | _header_numbers(chunk)
        missing = figures_missing(numbers, available)
        if missing and in_another_language(prose, [chunks[n - 1].text for n in cited]):
            missing = figures_missing_across_languages(missing)
        if missing:
            found += 1
    return found


class _SpanIndex:
    """A source text's sentences, with the content words of each sentence (or pair of
    sentences) worked out once: every claim of an answer is matched against every
    source, and recomputing them per claim cost ~90 ms of CPU per backfill."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.sentences = sentence_spans(text)
        self._words: dict[tuple[int, int], set[str]] = {}

    def words(self, start: int, end: int) -> set[str]:
        found = self._words.get((start, end))
        if found is None:
            found = self._words[(start, end)] = claim_words(self.text[start:end])
        return found


# A Markdown heading flattened into a chunk's text ("## Receipts Submit receipts…"),
# and a setext underline left after its title ("Receipts ===== Submit…").
_HEADING_MARKER_RE = re.compile(r"#{1,6}\s+")
_SETEXT_UNDERLINE_RE = re.compile(r"\s*[=-]{3,}\s+")


def _past_heading(text: str, start: int, end: int, section: str) -> int:
    """Where a quote should start: past a heading's ``#`` marker, and past the heading's
    title when it is the chunk's section label (a heading met mid-chunk keeps its
    title: nothing says where that title ends). The quote is still ``text[start:end]``,
    so only ``start`` moves, and never past the claim itself."""

    moved = start
    marker = _HEADING_MARKER_RE.match(text, moved)
    if marker is not None:
        moved = marker.end()
    label = section.strip()
    if label and text.startswith(label, moved):
        after = moved + len(label)
        underline = _SETEXT_UNDERLINE_RE.match(text, after)
        if underline is not None:
            after = underline.end()
        elif marker is not None and after < end and text[after].isspace():
            after += 1
            while after < end and text[after].isspace():
                after += 1
        else:
            after = moved
        moved = after
    # A span that was nothing but the heading keeps it rather than becoming empty.
    return moved if moved < end and text[moved:end].strip() else start


@functools.lru_cache(maxsize=64)
def _span_index(text: str) -> _SpanIndex:
    return _SpanIndex(text)


def _best_span(
    claim: set[str], index: _SpanIndex
) -> tuple[tuple[float, int, int], int, int] | None:
    sentences = index.sentences
    # A pair only when each of its sentences carries part of the claim by itself:
    # otherwise one shared word ("staff") pulled an unrelated sentence into the quote.
    relevant = [
        len(claim & index.words(start, end)) >= SPAN_MIN_SHARED_WORDS for start, end in sentences
    ]
    candidates = [*sentences]
    candidates += [
        (sentences[i][0], sentences[i + 1][1])
        for i in range(len(sentences) - 1)
        # Never across a heading: the sentence before it belongs to another section.
        if relevant[i]
        and relevant[i + 1]
        and not _HEADING_MARKER_RE.match(index.text, sentences[i + 1][0])
    ]
    best: tuple[tuple[float, int, int], int, int] | None = None
    for start, end in candidates:
        words = index.words(start, end)
        shared = len(claim & words)
        if shared < SPAN_MIN_SHARED_WORDS:
            continue
        coverage = shared / len(claim)
        if coverage < SPAN_MIN_COVERAGE:
            continue
        # Most of the claim covered, then the tightest passage, then the earliest.
        key = (coverage, -len(words), -start)
        if best is None or key > best[0]:
            best = (key, start, end)
    return best


def attach_spans(
    answer: str, cited: Sequence[SourceCitation], chunks: Sequence[RerankedChunk]
) -> list[SourceCitation]:
    """``cited`` with the passage of each source its citing sentences rest on.

    ``chunks`` are the prompt's sources in order (source ``n`` is ``chunks[n - 1]``).
    The 200-character excerpt a citation carries is the chunk's start, which often
    isn't the sentence the answer used; the span is.
    """

    claims = _claims_by_source(answer, len(chunks))
    result: list[SourceCitation] = []
    for source in cited:
        index = source.source_number - 1
        if not 0 <= index < len(chunks) or source.source_number not in claims:
            result.append(source)
            continue
        text = chunks[index].text
        spans_index = _span_index(text)
        found: dict[tuple[int, int], tuple[float, int, int]] = {}
        for claim in claims[source.source_number]:
            if not claim:
                continue
            best = _best_span(claim, spans_index)
            if best is not None:
                key, start, end = best
                found[(start, end)] = max(key, found.get((start, end), key))
        kept: list[tuple[int, int]] = []
        for start, end in sorted(found, key=lambda span: found[span], reverse=True):
            # A pair that already contains a kept sentence (or the reverse) is one passage.
            if any(start < other_end and other_start < end for other_start, other_end in kept):
                continue
            kept.append((start, end))
            if len(kept) == MAX_SPANS_PER_SOURCE:
                break
        section = chunks[index].section
        trimmed = [(_past_heading(text, start, end, section), end) for start, end in sorted(kept)]
        spans = tuple(CitationSpan(start, end, text[start:end]) for start, end in trimmed)
        result.append(replace(source, spans=spans) if spans else source)
    return result


# A search result marks at most this many of its sentences.
MAX_QUERY_SPANS = 2


def query_spans(query: str, text: str, section: str = "") -> tuple[CitationSpan, ...]:
    """The sentences of ``text`` that share the most content words with a search query,
    to highlight in its result: at least two shared words (one for a query of fewer
    than three), best first, at most ``MAX_QUERY_SPANS``, returned in text order.
    Unlike an answer's spans there is no coverage floor: a query is a few keywords,
    not a claim to support."""

    claim = claim_words(query)
    if not claim:
        return ()
    needed = 1 if len(claim) < 3 else SPAN_MIN_SHARED_WORDS
    index = _span_index(text)
    scored = []
    for start, end in index.sentences:
        shared = len(claim & index.words(start, end))
        if shared >= needed:
            scored.append((shared, -(end - start), start, end))
    chosen = sorted(scored, reverse=True)[:MAX_QUERY_SPANS]
    spans = []
    for _, _, start, end in sorted(chosen, key=lambda item: item[2]):
        start = _past_heading(text, start, end, section)
        spans.append(CitationSpan(start, end, text[start:end]))
    return tuple(spans)

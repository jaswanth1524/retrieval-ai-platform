"""Whether an answer declines: the insufficiency hints in every supported language, the
answer status sent with each answer, and whether an uncited answer needs a retry."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from itertools import takewhile

from api.chunking import sentence_spans
from api.citation_markers import (
    _ANSWER_SENTENCE_RE,
    cited_numbers,
    strip_citation_markers,
)

# Phrases that signal the model already declared the context insufficient — a valid
# no-citation answer that must not trigger a citation retry. Matched against
# _normalize_negation'd text, so only spelled-out forms need to be listed here;
# contractions ("don't", "can't") are expanded to match before comparison.
_INSUFFICIENCY_HINTS: tuple[str, ...] = (
    "enough information",
    "insufficient",
    "do not contain",
    "does not contain",
    "cannot answer",
    # The same for the multilingual profile's languages (es, de, fr, pt, it), written
    # without accents: both sides are compared accent-stripped (_fold), so "información"
    # and "informacion" both match.
    "suficiente informacion",
    "informacion suficiente",
    "no contienen",
    "no contiene",
    "no puedo responder",
    "nicht genugend informationen",
    "nicht genug informationen",
    "keine ausreichenden informationen",
    "enthalten nicht",
    "enthalt nicht",
    "nicht beantworten",
    "pas suffisamment d'informations",
    "pas assez d'informations",
    "informations insuffisantes",
    "ne contiennent pas",
    "ne contient pas",
    "ne peux pas repondre",
    "informacoes suficientes",
    "informacao suficiente",
    "nao contem",
    "nao posso responder",
    "informazioni sufficienti",
    "non contengono",
    "non contiene",
    "non posso rispondere",
)


def _fold(text: str) -> str:
    """Lower-cased and accent-stripped ("Información" -> "informacion")."""

    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


# The same for the canned answer's other languages (nl, pl, sv, ja, zh, ko, hi):
# phrases that say the information isn't there, not a bare "does not contain".
# Written as a model writes them and folded like the answer (NFKD drops Hindi vowel
# signs and Japanese voicing marks on both sides alike).
_OTHER_LANGUAGE_HINTS = (
    "niet genoeg informatie",
    "onvoldoende informatie",
    "kan deze vraag niet beantwoorden",
    "wystarczających informacji",
    "wystarczająco informacji",
    "nie mogę odpowiedzieć",
    "tillräckligt med information",
    "inte tillräcklig information",
    "kan inte besvara",
    "十分な情報がありません",
    "情報が不足",
    "お答えできません",
    "没有足够的信息",
    "信息不足",
    "无法回答",
    "沒有足夠的資訊",
    "충분한 정보가 없",
    "정보가 부족",
    "답할 수 없",
    "पर्याप्त जानकारी नहीं",
    "उत्तर नहीं दे सकता",
)
_INSUFFICIENCY_HINTS = _INSUFFICIENCY_HINTS + tuple(_fold(h) for h in _OTHER_LANGUAGE_HINTS)


def _normalize_negation(text: str) -> str:
    """Expand contractions so hint matching doesn't require every surface form.

    Order matters: ``can't`` is irregular (the generic rule alone would produce
    "ca not"), so it's special-cased before the generic ``n't`` -> " not" rule runs.
    The generic rule also mangles irregular contractions outside our hint vocabulary
    (``won't`` -> "wo not", ``shan't`` -> "sha not") but none of _INSUFFICIENCY_HINTS
    is reachable through a mangled stem, so those false expansions are harmless.
    """

    text = text.replace("’", "'")  # curly apostrophe, common in LLM output
    text = re.sub(r"\bcan't\b", "cannot", text)
    text = re.sub(r"n't\b", " not", text)
    return _HEDGED_RE.sub(r"\1 not ", text)


# "The documents do not explicitly state …": the hints are written without the hedge.
_HEDGED_RE = re.compile(
    r"\b(do|does|is|are) not (?:explicitly|directly|specifically|clearly|actually) "
)
# "I'm sorry, but the documents do not …", "Leider …": manners before a refusal, whose
# "but" read as a turn after something given. Matched against folded text.
_APOLOGY_RE = re.compile(
    r"^\s*(?:(?:i'm|i am|we're|we are) (?:very |so |truly )?(?:sorry|afraid)|sorry|"
    r"(?:my )?apologies|i apologi[sz]e|unfortunately|regrettably|"
    r"(?:es )?tut mir leid|leider|lo siento(?: mucho)?|lamentablemente|desafortunadamente|"
    r"(?:je suis )?desolee?|malheureusement|mi dispiace|purtroppo|desculpe|lamento|"
    r"sinto muito|infelizmente|het spijt me|helaas)\b"
    r"(?: (?:for|about) [^,.;]{1,60})?[\s,.:;!]*(?:(?:but|aber|pero|mais|ma|mas|maar)\b\s*)?"
)


def _judged(sentence: str) -> str:
    """``sentence`` as the hints are matched against it."""

    return _APOLOGY_RE.sub("", _normalize_negation(_fold(sentence)))


def _statements(answer: str) -> list[str]:
    """The answer's sentences that say something: not a trailing run of bare markers
    ("… ticker. [1] [3] [4]"), nor an apology alone ("I'm sorry.")."""

    sentences = [answer[start:end] for start, end in sentence_spans(answer)]
    return [s for s in sentences if _LETTER_RE.search(strip_citation_markers(_judged(s)))]


def needs_citation_retry(answer: str, source_count: int) -> bool:
    """True when an answer should be retried for missing citations.

    Only when sources were available, the answer contains no ``[n]`` marker, and the
    answer did not already declare the context insufficient (a valid uncited answer).
    """

    # A marker naming only sources past the last one ("[7]" with four sources, or a
    # document's own "[12]" quoted) cites nothing: such an answer is still uncited. The
    # text itself is left as written.
    if source_count <= 0 or cited_numbers(answer, source_count):
        return False
    return not states_insufficiency(answer)


# How well an answer is grounded, sent with every answer. A string, not an enum, so a
# new value can be added without breaking a client: an unknown one reads as "answered".
# ``empty_scope``: the question's documents or tags match no indexed document (set by
# the pipeline, which knows the scope; ``answer_status`` never returns it).
ANSWER_STATUSES = ("answered", "insufficient_context", "no_context", "uncited", "empty_scope")


def answer_status(
    answer: str, cited_count: int, source_count: int, passages: Sequence[str] = ()
) -> str:
    """``no_context`` when nothing cleared the rerank bar, ``insufficient_context`` when
    the model said the sources don't cover it — citing none of them, or citing them
    only for that (``declines_to_answer``) — ``uncited`` when it answered without citing
    any source (even after the citation retry, or citing only numbers that aren't
    sources), else ``answered``.

    A hint word alone doesn't decide it, as for the citation retry: "the documents
    don't cover X, but Y [1]" is a partial answer. An uncited answer used to read as
    ``answered``, so nothing told the reader it had no sources.

    ``passages``: what the prompt gave of each source, in order. "The policy does not
    provide parking [1]" is an answer when source 1 says so itself.
    """

    if source_count <= 0:
        return "no_context"
    if cited_count == 0:
        if states_insufficiency(answer) or only_declines(answer):
            return "insufficient_context"
        return "uncited"
    if not declines_to_answer(answer) or _says_no_as_its_source(answer, passages):
        return "answered"
    return "insufficient_context"


# "Does not provide parking", "none of the documents require a permit": what a source
# rules out, unless it goes on about what the source tells ("… information on parking").
_RULES_OUT_RE = re.compile(
    r"\b(?:(?:do|does) not (?:provide|include)|none of (?:the|these)\b(?:\s+[\w-]+){0,3}?\s+"
    r"(?:documents?|sources?|passages?|polic(?:y|ies)|texts?|files?|excerpts?))\b(?P<what>.*)"
)
_WHAT_IS_TOLD_RE = re.compile(
    r"\b(?:mention|specif|stat(?:e|es|ed|ing)\b|sa(?:y|id)|discuss|address|contain|cover|describ|"
    r"indicat|explain|refer|talk|list|give|about|inform|detail|guid|instruct|answer|explicit|"
    r"specific|enough|sufficient|anything|whether|how\b|what\b|which\b|why\b)"
)
# What a passage's "not" has to deny: another one ("not limited to weekdays") is about
# something else.
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
_GIVES = frozenset(
    "provide provides offer offers include includes cover covers get receive".split()
)
_IS_GIVEN = frozenset("provided offered included covered available".split())
_REQUIRES = frozenset("require requires need needs".split())
_IS_REQUIRED = frozenset("required needed".split())
_ARTICLES = frozenset("a an any the".split())
_CLAUSE_RE = re.compile(r"[;:|]|\b(?:but|except|however|although|though|while|whereas)\b")
_ENDING_RE = re.compile(r"(?:ments?|ings?|ed|es|s|d|e)$")


def _stems(text: str) -> set[str]:
    # Imported here: citation_checks imports this module.
    from api.citation_checks import claim_words

    return {_ENDING_RE.sub("", word) if len(word) > 4 else word for word in claim_words(text)}


def _says_no_as_its_source(answer: str, passages: Sequence[str]) -> bool:
    """A sentence of ``answer`` rules something out, and so does a clause of a passage it
    cites, naming every part of it. Nothing less: "does not provide parking rates" beside
    "no parking for contractors" is a refusal."""

    if not passages:
        return False
    everywhere = cited_numbers(answer, len(passages))
    for sentence in _statements(answer):
        found = _RULES_OUT_RE.search(strip_citation_markers(_judged(sentence)))
        if found is None or _WHAT_IS_TOLD_RE.search(found["what"]):
            continue
        ruled_out = _stems(_SOURCES_SUBJECT_RE.sub(" ", found["what"])) - {"provid", "includ"}
        for number in cited_numbers(sentence, len(passages)) or everywhere:
            if ruled_out and _rules_out(passages[number - 1], ruled_out):
                return True
    return False


def _rules_out(passage: str, wanted: set[str]) -> bool:
    for start, end in sentence_spans(passage):
        for clause in _CLAUSE_RE.split(_normalize_negation(_fold(passage[start:end]))):
            if wanted <= _stems(clause) and _denies(_WORD_RE.findall(clause), wanted):
                return True
    return False


def _denies(words: list[str], wanted: set[str]) -> bool:
    """A "no" or a "not" among ``words`` is about what is ``wanted``: "no parking", "does
    not provide parking", "parking is not available", not "parking at no extra cost"."""

    required = bool(wanted & {"requir", "need"})
    gives, given = (_REQUIRES, _IS_REQUIRED) if required else (_GIVES, _IS_GIVEN)
    for at, word in enumerate(words):
        after = [each for each in words[at + 1 :] if each not in _ARTICLES]
        if word == "no":
            # The whole noun phrase: "no parking fee" and "no free parking" say less.
            phrase = list(takewhile(_stems, after))
        elif word in ("not", "never") and after and after[0] in gives:
            phrase = after[1:2]
        elif word in ("not", "never") and after and after[0] in given:
            phrase = [each for each in words[:at] if _stems(each)]
        else:
            continue
        if phrase and all(_stems(each) and _stems(each) <= wanted for each in phrase):
            return True
    return False


# How a model says the sources don't answer it, beyond _INSUFFICIENCY_HINTS (which
# also decide whether an uncited answer is retried, so they stay narrow).
_DECLINE_HINTS = (
    *_INSUFFICIENCY_HINTS,
    "not specified",
    "does not specify",
    "do not specify",
    "not mentioned",
    "does not mention",
    "do not mention",
    "does not say",
    "do not say",
    "does not state",
    "do not state",
    "does not provide",
    "do not provide",
    "does not address",
    "do not address",
    "does not discuss",
    "do not discuss",
    "does not include",
    "do not include",
    "unrelated",
    "not related",
    "no information",
    "none of these",
    "none of the",
    # "Contains no rules on dogs", as German and Dutch put "does not contain" (qwen2.5
    # wrote it), and the usual "isn't mentioned". Folded like the answer.
    *(
        _fold(hint)
        for hint in (
            *("enthalten keine", "enthält keine", "keine Informationen", "keine Angaben"),
            *("nicht erwähnt", "erwähnen nicht", "nicht angegeben"),
            *("bevatten geen", "bevat geen", "geen informatie", "niet vermeld"),
            *("没有提到", "没有提及", "未提及", "未提到", "没有关于", "没有相关"),
            *("記載がありません", "記載されていません", "情報がありません", "情報はありません"),
        )
    ),
)
# A sentence about what the sources are, not what they say: "[1] and [2] discuss
# inference engineering, while [3] covers an expense policy", "The context focuses on
# travel". After an opening refusal it explains the refusal; it answers nothing.
_ABOUT_THE_SOURCES_RE = re.compile(
    r"^\s*(?:\[\d[^\]]*\][\s,]*(?:(?:and|,)\s*\[\d[^\]]*\][\s,]*)*|(?:the |these |other )?"
    r"(?:provided |given |retrieved |available )?"
    r"(?:context|documents?|sources?|passages?|excerpts?|texts?|sections?)\b)"
    r"[^.]*?\b(?:discuss(?:es)?|cover(?:s)?|focus(?:es)?|describe(?:s)?|"
    r"(?:is|are)(?: only| mainly| mostly| primarily| entirely| all)? about|"
    r"pertain(?:s)?|relate(?:s)?|(?:is|are) related to|deal(?:s)? with|concern(?:s)?|"
    r"talk(?:s)? about)\b"
    # "They discuss travel and leave [1][2]" (pass 41, qwen2.5): the sources as a
    # pronoun. Not "they cover" or "they describe": "They cover economy flights only
    # [1]" is the policy giving something.
    r"|^\s*(?:they|both|each)\b(?: only| mainly| mostly| primarily| all)?"
    r" (?:discuss(?:es)?|focus(?:es)? on|are about|relate to|deal with|concern|talk about)\b"
)
# "contains no sick leave information", "gives no further details", "no mention of".
_NO_INFORMATION_RE = re.compile(r"\bno\b(?:\s+[\w-]+){0,4}?\s+(?:information|details|mention)\b")
# "…, while [3] is an Excel document about procurement, none of which mention the 1998
# World Cup winner" (pass 41, qwen2.5): sources listed, then that none of them says it.
# Only verbs of saying: "three options, none of which require approval [1]" answers.
_NONE_OF_THEM_SAY_RE = re.compile(
    r"\b(?:none|neither) of (?:which|them|these|those)\b(?:\s+[\w-]+){0,2}?\s+"
    r"(?:mentions?|discuss(?:es)?|address(?:es)?|says?|specif(?:y|ies)|states?|talks? about)\b"
)
# Where a sentence turns ("…, but …", "However, …"): what follows is what it ends up
# saying — something the sources do give, or (again) that they don't.
# The other languages' words are matched against folded text ("jedoch", "porem"; the
# Japanese "\u304c" loses its mark). "mais" and "mas" are also "more": not before "de", "que".
_BUT_WORDS = (
    r"aber|jedoch|allerdings|pero|sin embargo|cependant|toutefois|ma|tuttavia|porem|contudo|"
    r"maar|echter|(?:mais|mas)(?!\s+(?:de|do|que|alla)\b)"
)
_CONTRAST_RE = re.compile(
    r"(?:,|;)\s*(?:but|however|although|though|except)\b|^\s*(?:but|however|although|though|"
    r"that said|still|nevertheless|nonetheless|instead)\b"
    rf"|(?:,|;)\s*(?:{_BUT_WORDS})\b|^\s*(?:{_BUT_WORDS})\b"
    rf"|(?:^|[,、。])\s*(?:但|不过|然而|{_fold('ただし')}|しかし)|{_fold('が、')}"
)
_LETTER_RE = re.compile(r"[^\W\d_]")
# What an opening refusal is about: the sources. "None of the contractors are eligible
# [1]" and "If not specified otherwise, notice is 30 days [1]" use the same words as a
# refusal and are answers.
_SOURCES_SUBJECT_RE = re.compile(
    r"\b(?:documents?|context|sources?|passages?|excerpts?|texts?|information|provided|"
    r"policy|policies|handbook|manual|guide|file|pdf)\b"
    # The same in the languages _INSUFFICIENCY_HINTS knows, folded: documents, sources,
    # information. Kept in step with _CONTRAST_RE, or a partial answer reads as a refusal.
    r"|\b(?:dokument(?:e|en|et|y|ach|ow)?|quellen?|informationen|documentos?|documenti|"
    r"documenten|fuentes?|fontes?|fonti|informacion(?:es)?|informac(?:ao|oes)|"
    r"informazioni|informatie|informacji)\b|"
    + "|".join(
        _fold(word)
        for word in (
            *("文書", "資料", "情報", "文档", "文件", "信息", "資訊"),
            *("문서", "정보", "दस्तावेज", "जानकारी"),
        )
    )
)
# A figure ("180 euros", "3.5"), not a digit inside a name ("B2B", "GPT4").
_FIGURE_RE = re.compile(r"(?<![^\W\d_])\d")


def _finds_nothing(clause: str) -> bool:
    return (
        any(hint in clause for hint in _DECLINE_HINTS)
        or bool(_NO_INFORMATION_RE.search(clause))
        or bool(_NONE_OF_THEM_SAY_RE.search(clause))
    )


# Hints that also state a fact when the sources are only who says it: "The policy states
# that the allowance does not include alcohol", "Under the policy, none of the …".
_FACT_HINTS = ("does not include", "do not include", "none of the", "none of these")


def _reports_a_fact(text: str) -> bool:
    """``text`` (as ``_judged``) gives what a source says, and the words that read as a
    refusal are part of that. Not when what is told is about the sources again ("states
    that the document does not include …"), or the source doesn't say it."""

    source = _ATTRIBUTED_RE.search(text)
    if source is None or re.search(r"\b(?:not|no|none)\b", text[: source.end()]):
        return False
    told = text[source.end() :]
    for hint in _FACT_HINTS:
        told = told.replace(hint, " ")
    return not _finds_nothing(told) and not _SOURCES_SUBJECT_RE.search(told)


def _declines(sentence: str, *, about_the_sources: bool = False) -> bool:
    """The sentence ends by saying the sources don't have it: "The documents don't give
    the rate" or "The context covers travel, but does not mention dividends" — not "…,
    but days carry over until March". ``about_the_sources``: a sentence that only says
    what the sources are about counts too (one with a figure in it gives something)."""

    folded = _judged(sentence)
    text = strip_citation_markers(folded)
    if about_the_sources and _ABOUT_THE_SOURCES_RE.search(folded) and not _FIGURE_RE.search(text):
        return True
    return _finds_nothing(_CONTRAST_RE.split(text)[-1]) and not _reports_a_fact(text)


def declines_to_answer(answer: str) -> bool:
    """True for an answer that cites sources only to say they don't answer it.

    "The provided documents do not contain enough information to determine how many
    sick days contractors get [1][2]." read as ``answered``: the badge said nothing, and
    the refusal went back as history, where it primed the next question to be refused
    too. A refusal opens with it; an answer that gives something after it — a cited
    sentence that doesn't decline too, or a "but"/"however" — is a partial answer.
    """

    sentences = _statements(answer)
    if not sentences or not opens_with_a_refusal(sentences[0]):
        return False
    return all(
        _declines(sentence, about_the_sources=True) and not _gives_before_a_contrast(sentence)
        for sentence in sentences[1:]
        if cited_numbers(sentence, _DECLINE_CITATION_CHECK_MAX)
        or _CONTRAST_RE.search(_judged(sentence))
    )


def _gives_before_a_contrast(sentence: str) -> bool:
    """A cited statement before the sentence turns: "The documents mention that a
    steward who covers four shifts pays no fee [1], but they do not give other ways" is
    a partial answer (qwen2.5 wrote it after an opening refusal, and the cited fact was
    dropped as a decline). "The context covers travel [1], but does not mention
    dividends" still declines: its first part only says what the sources are about."""

    folded = _APOLOGY_RE.sub("", _fold(sentence.strip()))
    parts = _CONTRAST_RE.split(folded, maxsplit=1)
    if len(parts) < 2:
        return False
    first = parts[0]
    # Only "…mention that <a statement> [n]": what the sources say, not what they are
    # about. "[1] mentions the location of the first aid kit, but does not say where
    # the plasters are" names a topic and gives nothing, so it still declines (and the
    # statement may itself hold "covers" or "relates", which would read as a topic).
    return (
        bool(cited_numbers(first, _DECLINE_CITATION_CHECK_MAX))
        and bool(_REPORTS_THAT_RE.search(first))
        and not _finds_nothing(strip_citation_markers(_normalize_negation(first)))
    )


_REPORTS_THAT_RE = re.compile(
    r"\b(?:mention(?:s|ed)?|state(?:s|d)?|say(?:s)?|said|note(?:s|d)?|indicate(?:s|d)?|"
    r"specif(?:y|ies|ied)|explain(?:s|ed)?) that\b"
)
_ATTRIBUTED_RE = re.compile(
    _REPORTS_THAT_RE.pattern + r"|^\s*(?:according to|under|as per|per)\b[^,]{1,80},"
)


# "[1] and [2] don't mention parking": the markers stand for the sources.
_MARKERS_SAY_NOTHING_RE = re.compile(
    r"^\s*\[\d[^\]]*\](?:[\s,]*(?:and\s*)?\[\d[^\]]*\])*\s+(?:do|does) not "
    r"(?:mention|specify|say|state|address|discuss)\b"
)
# An aside: "The document gives sixteen weeks of leave — it does not specify days".
_ASIDE_RE = re.compile(r"\s[-–—]\s|\s*[–—]\s*|;")


def opens_with_a_refusal(sentence: str) -> bool:
    """``sentence`` says the sources don't hold the answer: it declines, and about the
    documents ("The provided documents do not contain enough information …", "The
    policy does not specify …") — not after first giving something ("The document
    states parents get sixteen weeks of leave — it does not specify the days [1]",
    "Mileage is thirty cents per kilometre, but the policy does not give the currency"
    are answers with a caveat)."""

    if not (
        _declines(sentence)
        and (
            _SOURCES_SUBJECT_RE.search(_fold(strip_citation_markers(sentence)))
            or _MARKERS_SAY_NOTHING_RE.search(_judged(sentence))
        )
    ):
        return False
    # Where the sentence first turns: an aside, or a contrast ("…, but the document does
    # not specify the currency"). What it says before that decides it.
    text = _judged(sentence)
    first = _CONTRAST_RE.split(_ASIDE_RE.split(text, maxsplit=1)[0], maxsplit=1)[0]
    if first == text or not _LETTER_RE.search(strip_citation_markers(first)):
        return True
    return _declines(first, about_the_sources=True)


def only_declines(answer: str) -> bool:
    """Every sentence of ``answer`` says the sources don't have it ("The documents do not
    mention fuel cards."), so an uncited answer is a refusal — unlike "The documents do
    not mention fuel cards. Mileage is 30 cents.", which answers part of it."""

    sentences = _statements(answer)
    return (
        bool(sentences)
        and opens_with_a_refusal(sentences[0])
        and all(_declines(s, about_the_sources=True) for s in sentences[1:])
    )


# Only whether a sentence cites anything matters, so ranges are clamped small.
_DECLINE_CITATION_CHECK_MAX = 1000


# English hints that also turn up in ordinary answers ("employees with insufficient
# leave", "the form does not contain a signature field"): they count only in a
# sentence that names the sources or the information (_SOURCES_SUBJECT_RE).
_SUBJECT_BOUND_HINTS = frozenset({"insufficient", "do not contain", "does not contain"})
_INSUFFICIENCY_SUBJECT_RE = re.compile(_SOURCES_SUBJECT_RE.pattern + r"|\b(?:docs?|data|details)\b")


def states_insufficiency(answer: str) -> bool:
    lowered = _normalize_negation(_fold(answer))
    if any(hint in lowered for hint in _INSUFFICIENCY_HINTS if hint not in _SUBJECT_BOUND_HINTS):
        return True
    for sentence in _ANSWER_SENTENCE_RE.split(lowered):
        if any(
            hint in sentence for hint in _SUBJECT_BOUND_HINTS
        ) and _INSUFFICIENCY_SUBJECT_RE.search(sentence):
            return True
    return False

"""Whether a question asked again got another answer, or the same one in other words
(scheduled questions, ``api/scheduled_questions.py``).

A model words an answer differently from one run to the next, and other passages around
it move its wording further, so two texts say nothing on their own. Three things do:

- a change has a cause: a document cited by the answer before or by the one now was
  added, edited or deleted in between, and either the answer now rests on a sentence the
  question wasn't shown before, or a sentence the answer before rested on is gone
  (``KeptAnswer.shown``). Without one, any difference is the model's own;
- a figure of the answer before that its passages no longer state, with another in its
  place, is a change;
- any other difference (another name, a "not", one figure more) is put to the model: is
  the answer before still right by the documents now, or the answer now by the documents
  before? Only when neither is, it is a change. (Asked to compare the two answers instead,
  a small model took every detail one of them left out for a difference. A comparison of
  their words in the place of the model missed "must" that became "no longer has to", for
  an answer that said "do not need to".)
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass, field
from typing import Any, Literal

from api.citation_checks import (
    apart,
    claim_figures,
    claim_words,
    figures_missing,
)
from api.citations import _CITATION_RE, _source_numbers
from api.llm import ChatGenerator, ChatMessage
from api.prompting import effective_prompt_budget, estimate_prompt_tokens, estimate_text_tokens
from api.settings import AppSettings

logger = logging.getLogger(__name__)

# What a reader is told of a change (an extensible string in the API).
ChangeReason = Literal["answered_now", "no_longer_answered", "other_figures", "other_facts"]

_REFUSED = frozenset({"insufficient_context", "no_context", "empty_scope"})

STILL_RIGHT_PROMPT = """\
You are given a question, an earlier answer to it, and the text as it reads today. Decide \
whether the earlier answer is still right according to the text.

First write in a few words what the answer says in reply to the question, and what the \
text says about the same thing. Then end with "VERDICT: RIGHT" or "VERDICT: WRONG".

- WRONG when the text names another person, place, thing, amount, date, condition or \
consequence, adds a condition or a second possibility the answer doesn't have, or says no \
where the answer says yes.
- RIGHT when the text says it in other words. Details of the text that the question didn't \
ask for don't matter.

Example
Question: Who opens the gate?
Earlier answer: The gate is opened by the caretaker.
Text: The night guard opens the gate. The caretaker sweeps the yard.
Answer: the caretaker
Text: the night guard
VERDICT: WRONG

Example
Question: What should I bring to the course?
Earlier answer: Bring a pen and your ticket.
Text: A pen and the ticket are needed. Tickets are checked at the door, and lunch costs 5 EUR.
Answer: pen, ticket
Text: pen, ticket
VERDICT: RIGHT

Example
Question: May I leave my bike in the yard?
Earlier answer: Yes, bikes may be left in the yard.
Text: Bikes may be left in the yard overnight only with a permit.
Answer: bikes may be left
Text: overnight only with a permit
VERDICT: WRONG"""


@dataclass(frozen=True)
class KeptAnswer:
    """An answer, and what it rested on when it was given."""

    answer: str
    answer_status: str
    # As the API's citations, for a reader to open.
    sources: list[dict[str, Any]] = field(default_factory=list)
    # The text its prompt had from each document it cites.
    passages: dict[str, str] = field(default_factory=dict)
    # Every sentence its prompt had, cited or not (``marks``).
    shown: list[str] = field(default_factory=list)
    # That text whole, of a refusal: it cites nothing.
    declined: str = ""

    @property
    def refused(self) -> bool:
        return self.answer_status in _REFUSED

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KeptAnswer:
        return cls(
            str(data["answer"]),
            str(data["answer_status"]),
            list(data.get("sources") or []),
            dict(data.get("passages") or {}),
            list(data.get("shown") or []),
            str(data.get("declined") or ""),
        )


def _plain(answer: str) -> str:
    return " ".join(_CITATION_RE.sub(" ", answer).split())


def compare(
    before: KeptAnswer,
    now: KeptAnswer,
    changed: Set[str],
    *,
    still_holds: Callable[[], bool],
    reread: Callable[[], Mapping[str, str]],
    still_right: Callable[[str, str, Set[str]], bool],
) -> ChangeReason | None:
    """Why ``now`` is another answer than ``before``; None when it isn't. ``changed``:
    the documents added, edited or deleted since ``before``. ``still_holds``: whether
    its passages, as they are now, still say what ``before`` said. ``reread``: those
    passages, by document: the answer now may cite others of a long document, and what
    ``before`` rested on would look gone. ``still_right``: the model's word on an answer
    and a text, given the sentences only that text has (``ask_whether_right``)."""

    if before.refused and now.refused:
        return None
    if not (before.passages.keys() | now.passages.keys()) & changed:
        return None
    fresh = marks(now.passages.values()) - set(before.shown)
    said, says = _plain(before.answer), _plain(now.answer)
    if before.refused:
        # A small model refuses by chance, too, what it was shown and answers now, be it
        # in other words by then.
        if not fresh or (before.declined and still_right(says, before.declined, frozenset())):
            return None
        return "answered_now"
    if said == says:
        return None
    again = reread()
    lost = marks(before.passages.values()) - marks(again.values()) - set(now.shown)
    if now.refused:
        return "no_longer_answered" if lost and not still_holds() else None
    if not fresh and not lost:
        return None
    then = "\n".join(before.passages.values())
    edited = "\n".join(text for name, text in now.passages.items() if name in changed)
    # Each line once: the passages of the two answers overlap.
    texts = [*now.passages.values(), *again.values()]
    today = "\n".join(dict.fromkeys(line for text in texts for line in text.splitlines()))

    known = _source_numbers(apart(said)) | _source_numbers(apart(then))
    news = figures_missing(claim_figures(apart(says)), known)
    news -= figures_missing([news], _source_numbers(apart(edited)))
    # Certain once a figure the answer before took from its passages is gone from them.
    # A new one alone may have stood there all along, uncited, or only be written another
    # way ("the fourth day", "day 4"): the model is asked.
    if news and _figures(said) & _figures(then) - _figures(today):
        return "other_figures"
    new, old = marks([today]), marks([then])
    if still_right(said, today, new - old) or still_right(says, then, old - new):
        return None
    return "other_figures" if news else "other_facts"


_FIGURE_RE = re.compile(r"\d+(?:[.,:/-]\d+)*")


def _figures(text: str) -> set[str]:
    return set(_FIGURE_RE.findall(text))


_SENTENCE_END_RE = re.compile(r"\n+|(?<=[.!?;])\s+|(?<=[。！？])")


def marks(texts: Iterable[str]) -> set[str]:
    """A short fingerprint of each sentence of ``texts``."""

    sentences = {_mark(part) for text in texts for part in _SENTENCE_END_RE.split(text)}
    return sentences - {_mark("")}


def _mark(sentence: str) -> str:
    plain = " ".join(sentence.casefold().split())
    return hashlib.blake2b(plain.encode("utf-8", "replace"), digest_size=6).hexdigest()


_VERDICT_RE = re.compile(r"\bverdict\W*(right|wrong)\b", re.IGNORECASE)
# What the answer and the text say, in a few words each, and the verdict.
_VERDICT_MAX_TOKENS = 300
# The most text one verdict is asked over, by the estimate a prompt is fitted with. Past
# the model's window every answer was "wrong" (the prompt lost its end), and well inside
# it, at 13,000 tokens, llama3.1:8b called an answer right that named somebody else.
_TEXT_MAX_TOKENS = 4000


def ask_whether_right(
    question: str,
    answer: str,
    text: str,
    generator: ChatGenerator,
    settings: AppSettings,
    altered: Set[str] = frozenset(),
) -> bool:
    """The model's word on whether ``answer`` is right by ``text``, of which a long one is
    cut to the sentences that matter (``altered``: the ``marks`` of those an edit made).
    A reply without a verdict is a no: a document behind the answers did change, and
    their reader can judge."""

    settings = settings.model_copy(
        update={"llm_temperature": 0.0, "llm_max_tokens": _VERDICT_MAX_TOKENS}
    )

    def prompt(shown: str) -> list[ChatMessage]:
        asked = f"Question: {question}\n\nEarlier answer: {answer}\n\nText: {shown}"
        return [
            {"role": "system", "content": STILL_RIGHT_PROMPT},
            {"role": "user", "content": asked},
        ]

    budget = effective_prompt_budget(settings)
    room = _TEXT_MAX_TOKENS
    if budget is not None:
        room = min(room, budget - estimate_prompt_tokens(prompt("")))
    shown = _telling(text, f"{question} {answer}", altered, room)
    verdicts = _VERDICT_RE.findall(generator.complete(prompt(shown), settings))
    return bool(verdicts) and verdicts[-1].lower() == "right"


def _telling(text: str, about: str, altered: Set[str], room: int) -> str:
    """``text``, or when it takes more than ``room`` tokens the sentences of it that share
    the rarest words with ``about``, those an edit made before others, each with the ones
    beside it, in their order."""

    if estimate_text_tokens(text) <= room:
        return text
    sentences = [part.strip() for part in _SENTENCE_END_RE.split(text) if part.strip()]
    wanted = claim_words(about)
    shared = [claim_words(sentence) & wanted for sentence in sentences]
    times = Counter(word for words in shared for word in words)
    ranks = [
        (sum(1 / times[word] for word in words)) * (2 if _mark(sentence) in altered else 1)
        for sentence, words in zip(sentences, shared, strict=True)
    ]
    kept: set[int] = set()
    for best in sorted(range(len(sentences)), key=lambda at: -ranks[at]):
        for at in (best, best - 1, best + 1):
            if at in kept or not 0 <= at < len(sentences):
                continue
            size = estimate_text_tokens(sentences[at]) + 1
            if size > room and kept:
                continue
            kept.add(at)
            room -= size
        if room <= 0:
            break
    return "\n".join(sentences[at] for at in sorted(kept))

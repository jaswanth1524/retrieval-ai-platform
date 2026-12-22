"""Multi-hop retrieval (MULTI_HOP_RETRIEVAL): a second search for what the first
search's best passage points to, before the answer.

"Who leads the team that runs Project Kestrel?" finds the project's passage ("It is run
by the data platform team") but not the team's ("Its lead is Sofia Rinaldi"): nothing in
the question names the data platform team. The bridge query names it, and its passages
are taken in turn with the question's (as a compound question's parts are).

- ``entities``: the words of the best passage's matching sentence, and the one after it
  (where "It is run by …" usually sits), that the question doesn't hold. No model call.
- ``model``: one short LLM call reads the question and the best passages and writes the
  search, or NONE when they already answer it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from api.citation_checks import _STOPWORDS
from api.llm import ChatGenerator, ChatMessage, GenerationError, note_degraded
from api.prompting import format_context_chunk
from api.reranking import RerankedChunk
from api.settings import AppSettings

# Words a bridge query keeps at most, and passages the model reads.
BRIDGE_MAX_WORDS = 12
MODEL_BRIDGE_PASSAGES = 3
_MAX_BRIDGE_CHARS = 300

_HEADING_RE = re.compile(r"(?:^|\s)#{1,6}\s+")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+|\s*\n\s*")
_WORD_RE = re.compile(r"[^\W\d_][\w'-]*|\d[\d.,:/-]*\d|\d")

MULTI_HOP_SYSTEM_PROMPT = (
    "You plan searches in a document collection. You get a question and the passages "
    "found for it so far. When the passages name something the question depends on "
    "but don't give the fact asked for (a team, person, place, product or rule that is "
    "described elsewhere), write one short search query for that thing and the fact. "
    "When the passages already answer the question, or name nothing to look up, write "
    "NONE. Write only the query or NONE."
)


def _stem(word: str) -> str:
    """``word`` without its possessive, plural or -ing ending, nor a final e ("service",
    "services" and "Service's" are one word)."""

    folded = word.casefold().rstrip("'").removesuffix("'s")
    for suffix in ("ing", "es", "s"):
        if folded.endswith(suffix) and len(folded) - len(suffix) >= 3:
            stem = folded[: -len(suffix)]
            # "running" is "run", "planned" isn't handled (rare in questions).
            if suffix == "ing" and len(stem) >= 3 and stem[-1] == stem[-2]:
                stem = stem[:-1]
            return _without_final_e(stem)
    return _without_final_e(folded)


def _without_final_e(stem: str) -> str:
    return stem[:-1] if stem.endswith("e") and len(stem) >= 4 else stem


def _is_filler(word: str, sentence: str) -> bool:
    """A stopword or a one- or two-letter word. Not a two-letter name in capitals (the
    HR team, the IT team), unless the whole sentence is in capitals."""

    if len(word) == 2 and word.isupper() and not sentence.isupper():
        return False
    return (len(word) < 3 and not word.isdigit()) or word.casefold() in _STOPWORDS


def _content_stems(text: str) -> set[str]:
    return {_stem(word) for word in _WORD_RE.findall(text) if word.casefold() not in _STOPWORDS}


def _names(question: str) -> set[str]:
    """The stems of the question's names: its capitalised words past the first."""

    words = _WORD_RE.findall(question)
    return {_stem(word) for word in words[1:] if word[:1].isupper()}


def entity_bridge_query(question: str, passages: Sequence[RerankedChunk]) -> str | None:
    """What the best passage's sentence about the question, and the sentence after it
    (where "It is run by …" sits), add to the question; None when they add nothing.

    The sentence is the one sharing the most of the question's words, its names
    ("Project Kestrel") counting three times (a generic "team" or "run" matched every
    project's line). Of the sentence itself only the words the
    question lacks are kept; of the next one every word but the question's names (its
    "team" is what links the two documents)."""

    if not passages:
        return None
    asked = _content_stems(question)
    names = _names(question)
    # Stored text runs a heading into its section ("## Project Wren Project Wren is"):
    # the markers go, the heading's words stay with the sentence after it.
    text = _HEADING_RE.sub(" ", passages[0].text).strip()
    sentences = [part.strip() for part in _SENTENCE_END_RE.split(text) if part.strip()]
    if not sentences:
        return None

    def weight(sentence: str) -> int:
        shared = _content_stems(sentence) & asked
        return sum(3 if stem in names else 1 for stem in shared)

    weights = [weight(sentence) for sentence in sentences]
    best = max(range(len(sentences)), key=lambda index: (weights[index], -index))
    if weights[best] == 0:
        return None
    words: list[str] = []
    seen: set[str] = set()
    for offset, sentence in enumerate(sentences[best : best + 2]):
        left_out = asked if offset == 0 else names
        for word in _WORD_RE.findall(sentence):
            stem = _stem(word)
            if _is_filler(word, sentence) or stem in left_out or stem in seen:
                continue
            seen.add(stem)
            words.append(word)
    return " ".join(words[:BRIDGE_MAX_WORDS]) or None


def _clean_query(raw: str) -> str | None:
    """The reply's first line of text, without markdown, quotes or a "Query:" label;
    None for NONE (the word, not a query starting with it: "Nonessential travel")."""

    for line in raw.splitlines():
        text = re.sub(r"^\s*[-*\u2022]\s+", "", line).replace("**", "").strip()
        text = re.sub(r"^(?:search\s*)?query\s*:\s*", "", text, flags=re.IGNORECASE)
        text = text.strip("\"'`*_ ")
        if not text:
            continue
        if re.match(r"none(?![\w-])", text, re.IGNORECASE):
            return None
        return text[:_MAX_BRIDGE_CHARS]
    return None


def model_bridge_query(
    question: str,
    passages: Sequence[RerankedChunk],
    generator: ChatGenerator,
    settings: AppSettings,
) -> str | None:
    """The search the model writes for what the best passages point to; None when it
    says NONE or the call fails (the answer then uses the first search alone)."""

    if not passages:
        return None
    context = "\n\n".join(
        format_context_chunk(number, chunk)
        for number, chunk in enumerate(passages[:MODEL_BRIDGE_PASSAGES], start=1)
    )
    messages: list[ChatMessage] = [
        {"role": "system", "content": MULTI_HOP_SYSTEM_PROMPT},
        {"role": "user", "content": f"Question: {question.strip()}\n\nPassages:\n{context}"},
    ]
    hop_settings = settings.model_copy(
        update={"llm_temperature": 0.0, "llm_max_tokens": int(settings.multi_hop_max_tokens)}
    )
    try:
        raw = generator.complete(messages, hop_settings)
    except GenerationError:
        note_degraded()
        return None
    query = _clean_query(raw)
    if query is None or query.casefold() == question.strip().casefold():
        return None
    return query

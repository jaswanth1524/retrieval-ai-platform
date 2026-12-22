"""Structured extraction: named fields read out of each of a set of documents, one row
per document, every value cited (``POST /extractions``).

A document is read whole when it fits one prompt (``batch_char_budget``, the summary's
part size); a longer one is read through its passages that best match each field (one
scoped search per field, ``retrieve``). One LLM call per document asks for one line per
field, ``name: value [n]`` or ``name: NOT FOUND``. A value without a citation of the
document's passages is kept but marked ``unsupported``; a field the model left out is
``not_found``. Rows come back as each document is read (``batch_jobs`` runs them).
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from api.citations import (
    SourceCitation,
    attach_spans,
    cited_numbers,
    source_citations,
    strip_citation_markers,
)
from api.llm import ChatGenerator, ChatMessage, stopped_at_token_limit
from api.prompting import format_context_chunk
from api.reranking import RerankedChunk
from api.settings import AppSettings

# Fields one extraction may ask for, and documents it may read.
EXTRACTION_MAX_FIELDS = 20
EXTRACTION_MAX_DOCUMENTS = 50
# Passages read per field when a document doesn't fit one prompt.
PASSAGES_PER_FIELD = 4

NOT_FOUND = "NOT FOUND"

EXTRACTION_SYSTEM_PROMPT = (
    "You extract facts from documents. Use only the numbered sources given. For each "
    "field asked, write exactly one line: the field's name, a colon, its value as the "
    "sources state it, then the source number(s) it comes from in brackets, e.g. "
    "'start_date: 1 March 2026 [2]'. When the sources don't state a field, write "
    f"'name: {NOT_FOUND}'. Write nothing else."
)


@dataclass(frozen=True)
class ExtractionField:
    name: str
    description: str = ""


@dataclass
class ExtractedValue:
    field: str
    # found: a value citing its sources; unsupported: a value citing none of them;
    # not_found: the document doesn't say (or the model left the field out).
    status: str
    value: str | None = None
    sources: list[SourceCitation] = dataclasses.field(default_factory=list)


@dataclass
class ExtractionRow:
    filename: str
    values: list[ExtractedValue] = dataclasses.field(default_factory=list)
    error: str | None = None
    # The reply stopped at the token limit: fields after the cut are missing.
    truncated: bool = False


def extraction_messages(
    fields: Sequence[ExtractionField], filename: str, passages: Sequence[RerankedChunk]
) -> list[ChatMessage]:
    asked = "\n".join(
        f"- {item.name}" + (f": {item.description}" if item.description else "") for item in fields
    )
    context = "\n\n".join(
        format_context_chunk(number, chunk) for number, chunk in enumerate(passages, start=1)
    )
    return [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Document: {filename}\n\nSources:\n{context}\n\nFields:\n{asked}",
        },
    ]


# "name: value" lines, also as list items ("- name:", "1. name:") and with the name in
# bold or code ("**name**:", "`name`:"), as models write them whatever they're asked.
_LINE_RE = re.compile(
    r"^\s*(?:[-*\u2022]|\d{1,2}[.)])?\s*[`*_]*([^:\n`*]{1,64}?)[`*_]*\s*:\s*(.*?)\s*$"
)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
# The model's "NOT FOUND" (as the prompt asks), with whatever it adds after it ("NOT
# FOUND in the sources [1]"); a value that only contains the words is a value.
_NOT_FOUND_RE = re.compile(r"^not\s+found\b", re.IGNORECASE)
# Output tokens one field's line needs at most (a name, a value of a few words, its
# citation), so a long field list isn't cut off at LLM_MAX_TOKENS.
TOKENS_PER_FIELD = 40


def _fold(name: str) -> str:
    """A field name compared without case, and with "_", "-" and spaces alike
    ("start_date" is "Start date")."""

    return re.sub(r"[\s_-]+", " ", name).strip().casefold()


def _json_value(value: object) -> str | None:
    """A JSON reply's value as the line form's text: None for null; an object's
    ``value`` with its ``source``/``sources`` as markers; a list joined."""

    if value is None:
        return None
    if isinstance(value, dict):
        inner = _json_value(value.get("value"))
        if inner is None:
            return None
        cited = value.get("sources", value.get("source"))
        numbers = cited if isinstance(cited, list) else [cited]
        markers = " ".join(f"[{n}]" for n in numbers if isinstance(n, int))
        return f"{inner} {markers}".strip()
    if isinstance(value, list):
        parts = [part for part in map(_json_value, value) if part]
        return ", ".join(parts) if parts else None
    return str(value)


def _replies(text: str, wanted: frozenset[str] = frozenset()) -> dict[str, str | None]:
    """``name -> value`` (folded names) from the reply's ``name: value`` lines, or from
    a JSON object (some models answer with one whatever they're asked, in a fence or
    after a sentence). None: the JSON said null. With ``wanted`` (folded field names),
    a JSON object naming none of them, or on a wanted field's own line, is part of a
    value ("formula: {"a": 1} [2]"), not the reply."""

    found = _JSON_OBJECT_RE.search(text)
    loaded = None
    if found is not None:
        try:
            loaded = json.loads(found.group(0))
        except ValueError:
            loaded = None
    if found is not None and wanted and isinstance(loaded, dict):
        before = _LINE_RE.match(text[: found.start()].rpartition("\n")[2])
        in_a_value = before is not None and _fold(before.group(1)) in wanted
        if in_a_value or not any(_fold(str(key)) in wanted for key in loaded):
            loaded = None
    if isinstance(loaded, dict):
        return {_fold(str(key)): _json_value(value) for key, value in loaded.items()}
    replies: dict[str, str | None] = {}
    for line in text.splitlines():
        match = _LINE_RE.match(line)
        if match:
            replies.setdefault(_fold(match.group(1)), match.group(2))
    return replies


def _clean_value(raw: str, sources: int) -> str:
    """The value without its citation markers or markdown emphasis. A full stop after
    the citation ("Acme [1].") ends the line, not the value; one before it ("Acme
    Inc. [1]") and a leading one (".5%") are the value's own."""

    value = strip_citation_markers(raw, sources).strip().strip("*").strip()
    if re.search(r"\]\s*\.\s*$", raw):
        value = value.removesuffix(".").rstrip()
    return value


def parse_extraction(
    reply: str, fields: Sequence[ExtractionField], passages: Sequence[RerankedChunk]
) -> list[ExtractedValue]:
    """Each field's value as the reply gives it, with the passages it cites (and the
    sentence of each it rests on)."""

    replies = _replies(reply, frozenset(_fold(item.name) for item in fields))
    offered = source_citations(passages)
    values: list[ExtractedValue] = []
    for item in fields:
        raw = replies.get(_fold(item.name)) or ""
        value = _clean_value(raw, len(passages))
        if not value or _NOT_FOUND_RE.match(value):
            values.append(ExtractedValue(item.name, "not_found"))
            continue
        numbers = cited_numbers(raw, len(passages))
        cited = [source for source in offered if source.source_number in numbers]
        if not cited:
            values.append(ExtractedValue(item.name, "unsupported", value))
            continue
        sentence = f"{value} " + " ".join(f"[{source.source_number}]" for source in cited)
        values.append(
            ExtractedValue(item.name, "found", value, attach_spans(sentence, cited, passages))
        )
    return values


def extract_row(
    filename: str,
    fields: Sequence[ExtractionField],
    passages: Sequence[RerankedChunk],
    generator: ChatGenerator,
    settings: AppSettings,
) -> ExtractionRow:
    """One document's row: one LLM call over ``passages``, with room for a line per
    field; ``truncated`` when the reply still stopped at the token limit (the fields
    after the cut read as not found)."""

    if not passages:
        return ExtractionRow(filename, [ExtractedValue(item.name, "not_found") for item in fields])
    budget = max(int(settings.llm_max_tokens), TOKENS_PER_FIELD * len(fields))
    reply = generator.complete(
        extraction_messages(fields, filename, passages),
        settings.model_copy(update={"llm_max_tokens": budget}),
    )
    return ExtractionRow(
        filename, parse_extraction(reply, fields, passages), truncated=stopped_at_token_limit()
    )


def passages_for(
    whole: Sequence[RerankedChunk],
    budget: int,
    fields: Sequence[ExtractionField],
    search: Callable[[str], Sequence[RerankedChunk]],
) -> list[RerankedChunk]:
    """The passages an extraction reads: the whole document when it fits ``budget``
    characters, else each field's best matches (``search``), in document order, cut to
    the budget."""

    if sum(len(chunk.text) for chunk in whole) <= budget:
        return list(whole)
    picked: dict[str, RerankedChunk] = {}
    for item in fields:
        query = f"{item.name.replace('_', ' ')} {item.description}".strip()
        for chunk in list(search(query))[:PASSAGES_PER_FIELD]:
            picked.setdefault(chunk.chunk_id, chunk)
    order = {chunk.chunk_id: index for index, chunk in enumerate(whole)}
    chosen = sorted(picked.values(), key=lambda chunk: order.get(chunk.chunk_id, len(order)))
    kept: list[RerankedChunk] = []
    room = budget
    for chunk in chosen:
        if len(chunk.text) > room:
            continue
        kept.append(chunk)
        room -= len(chunk.text)
    return kept

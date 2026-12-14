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
from api.llm import ChatGenerator, ChatMessage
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


_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?\**([^:\n*]{1,64}?)\**\s*:\s*(.*?)\s*$")


def _replies(text: str) -> dict[str, str]:
    """``name -> value`` from the reply's ``name: value`` lines, or from a JSON object
    (some models answer with one whatever they're asked); names compared folded."""

    stripped = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        loaded = json.loads(stripped)
    except ValueError:
        loaded = None
    if isinstance(loaded, dict):
        return {str(key).strip().casefold(): str(value) for key, value in loaded.items()}
    replies: dict[str, str] = {}
    for line in text.splitlines():
        match = _LINE_RE.match(line)
        if match:
            replies.setdefault(match.group(1).strip().casefold(), match.group(2))
    return replies


def parse_extraction(
    reply: str, fields: Sequence[ExtractionField], passages: Sequence[RerankedChunk]
) -> list[ExtractedValue]:
    """Each field's value as the reply gives it, with the passages it cites (and the
    sentence of each it rests on)."""

    replies = _replies(reply)
    offered = source_citations(passages)
    values: list[ExtractedValue] = []
    for item in fields:
        raw = replies.get(item.name.strip().casefold())
        value = strip_citation_markers(raw or "", len(passages)).strip().strip("*.").strip()
        # The model's "NOT FOUND" (as the prompt asks), not a value that says "not found".
        if not value or value.casefold() == NOT_FOUND.casefold():
            values.append(ExtractedValue(item.name, "not_found"))
            continue
        raw = raw or ""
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
    """One document's row: one LLM call over ``passages``."""

    if not passages:
        return ExtractionRow(filename, [ExtractedValue(item.name, "not_found") for item in fields])
    reply = generator.complete(extraction_messages(fields, filename, passages), settings)
    return ExtractionRow(filename, parse_extraction(reply, fields, passages))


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

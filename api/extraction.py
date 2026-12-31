"""Structured extraction: named fields read out of each of a set of documents, one row
per document, every value cited (``POST /extractions``).

A document is read whole when it fits one prompt (``batch_char_budget``, the summary's
part size), in one LLM call; a longer one is read through its passages that best match
each field (one scoped search per field, ``retrieve``), its fields asked in as many
groups as it takes for each field's two best passages to fit (``field_groups``), one LLM
call per group. A call asks for one line per field, ``name: value [n]`` or ``name: NOT
FOUND``. A value without a citation of the document's passages is kept but marked
``unsupported``, and one with a figure the passages it cites don't state
``not_in_source``; a field the model left out is ``not_found``, and one whose call failed
twice ``not_read``. Rows come back as each document is read (``batch_jobs`` runs them).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from api.citation_checks import unsupported_numbers
from api.citations import (
    SourceCitation,
    attach_spans,
    cited_numbers,
    normalize_citation_markers,
    source_citations,
    strip_citation_markers,
)
from api.errors import public_error_message
from api.llm import (
    ChatGenerator,
    ChatMessage,
    begin_usage,
    stopped_at_token_limit,
    was_prompt_cut,
)
from api.prompting import format_context_chunk, weighted_length
from api.reranking import RerankedChunk
from api.run_coordination import QuestionAbandoned, drain, wait_for_model
from api.settings import AppSettings
from api.summarize import (
    SUMMARY_MAX_DOCUMENT_CHUNKS,
    _pack,
    _packed_size,
    batch_char_budget,
    payload_chunk,
)
from api.whole_text import loads_whole

if TYPE_CHECKING:
    from api.pipeline import RagPipeline
    from api.repository import VectorRepository

# Fields one extraction may ask for, and documents it may read.
EXTRACTION_MAX_FIELDS = 20
EXTRACTION_MAX_DOCUMENTS = 50
# Best matches each field is sure to have in its prompt when a document is longer than
# one: the passage that states a value isn't always the one ranked first for its name.
SURE_PASSAGES = 2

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
    # not_in_source: a value whose figure isn't in the sources it cites; not_found: the
    # document doesn't say (or the model left the field out); not_read: its call failed.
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
    # The model server read only part of a prompt (OLLAMA_NUM_CTX too small): fields
    # whose passages it never saw read as not found.
    prompt_cut: bool = False
    # Which fields weren't read, and why, when the others were (theirs are ``not_read``).
    incomplete: str | None = None
    # What the document held as it was read (``content_key``); "" when it was being
    # replaced meanwhile, or isn't there.
    content: str = ""


def _asked(fields: Sequence[ExtractionField]) -> str:
    return "\n".join(
        f"- {item.name}" + (f": {item.description}" if item.description else "") for item in fields
    )


def fields_size(fields: Sequence[ExtractionField]) -> int:
    """The room the field list takes in a prompt, in ``batch_char_budget``'s characters
    (its fixed allowance is less than twenty fields with descriptions)."""

    return weighted_length(_asked(fields))


def extraction_messages(
    fields: Sequence[ExtractionField], filename: str, passages: Sequence[RerankedChunk]
) -> list[ChatMessage]:
    context = "\n\n".join(
        format_context_chunk(number, chunk) for number, chunk in enumerate(passages, start=1)
    )
    return [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Document: {filename}\n\nSources:\n{context}\n\nFields:\n{_asked(fields)}",
        },
    ]


# "name: value" lines, also as list items ("- name:", "1. name:") and with the name in
# bold or code ("**name**:", "`name`:"), as models write them whatever they're asked.
# Spaces are taken once and not given back ("*+"): 800 of them, as a model stuck on a
# space writes, took ten seconds.
_LINE_RE = re.compile(
    r"^\s*+(?:(?:[-*\u2022]|\d{1,2}[.)])\s*+)?+[`*_]*+\s*+"
    r"([^\s:`*][^:\n`*]{0,63}?)[`*_]*\s*:\s*(.*?)\s*$"
)
# An item of a list written under its field's name, and a citation marker.
_ITEM_RE = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+(.*\S)")
_CITED_RE = re.compile(r"\[\d[\d\s,\-\u2013]*\]")
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
# The model's "NOT FOUND" (as the prompt asks), with whatever it adds after it ("NOT
# FOUND in the sources [1]"); a value that only contains the words is a value.
_NOT_FOUND_RE = re.compile(r"^not\s+found\b", re.IGNORECASE)
# The same in other words; "none" and "not available" only without a source, as a document may say
# them ("Exceptions: none").
_NOT_SAID_RE = re.compile(
    r"not (?:specified|stated|mentioned)\W*",
    re.IGNORECASE,
)
_NOTHING_RE = re.compile(
    r"(?:n/?a|none|null|unknown|not (?:provided|given|available|applicable|disclosed)|"
    r"[-\u2013\u2014]+)\W*",
    re.IGNORECASE,
)
# Output tokens one field's line needs at most (a name, a value of a few words, its
# citation), so a long field list isn't cut off at LLM_MAX_TOKENS.
TOKENS_PER_FIELD = 40


def fold_name(name: str) -> str:
    """A field name compared without case, and with "_", "-" and spaces alike
    ("start_date" is "Start date")."""

    return re.sub(r"[\s_-]+", " ", name).strip().casefold()


_SOURCE_KEYS = ("sources", "source", "citations", "citation")


def _markers(cited: object) -> str:
    """1, "1", "[1]" and "Source 1" as markers; nothing for "Section 4.2"."""

    said = "" if cited is None else str(cited)
    numbers = re.sub(r"\bsources?\b|[\[\],;]", " ", said, flags=re.IGNORECASE).split()
    return " ".join(f"[{n}]" for n in numbers) if all(map(str.isdecimal, numbers)) else ""


def _json_value(value: object) -> str | None:
    """A JSON reply's value as the line form's text: None for null; an object's
    ``value`` with its ``source``/``sources`` as markers; a list joined."""

    if value is None:
        return None
    if isinstance(value, dict):
        inner = _json_value(value.get("value"))
        if inner is None:
            return None
        cited = next((value[key] for key in _SOURCE_KEYS if value.get(key) is not None), None)
        markers = " ".join(map(_markers, cited if isinstance(cited, list) else [cited]))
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
    value ("formula: {"a": 1} [2]"), not the reply.

    A field whose line gives no value takes the list under it ("parties:", "- Acme
    [1]", "- Beta [1]"), joined with commas, or the cited line right after it."""

    if wanted and (listed := _listed_fields(text, wanted)):
        return listed
    found = _JSON_OBJECT_RE.search(text)
    loaded = None
    if found is not None:
        try:
            loaded = loads_whole(found.group(0))
        except ValueError:
            loaded = None
    if found is not None and wanted and isinstance(loaded, dict):
        before = _LINE_RE.match(text[: found.start()].rpartition("\n")[2])
        in_a_value = before is not None and fold_name(before.group(1)) in wanted
        if in_a_value or not any(fold_name(str(key)) in wanted for key in loaded):
            loaded = None
    if isinstance(loaded, dict):
        return {fold_name(str(key)): _json_value(value) for key, value in loaded.items()}
    return _line_replies(text, wanted)


_TABLE_RULE_RE = re.compile(r":?-+:?")


def _table_fields(text: str, wanted: frozenset[str]) -> dict[str, str | None]:
    """A Markdown table's fields: a row each ("| Supplier | Acme [1] |"), or a column
    each over the document's row."""

    rows = [
        [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        for line in text.splitlines()
        if line.lstrip().startswith("|")
    ]
    rows = [row for row in rows if len(row) > 1]
    names = [[fold_name(cell.strip("*`_")) for cell in row] for row in rows]
    rules = [at for at, row in enumerate(rows) if all(map(_TABLE_RULE_RE.fullmatch, row))]
    under = rules[0] + 1 if rules else len(rows)
    header = names[0] if rules and rules[0] == 1 else []

    def said(row: Sequence[str], at: int) -> str:
        # A source column's "1" is a marker.
        cited = [
            _markers(cell)
            for name, cell in zip(header, row, strict=False)
            if name in _SOURCE_KEYS and name not in wanted
        ]
        return " ".join(filter(None, [row[at], *cited]))

    replies: dict[str, str | None] = {}
    if under < len(rows) and not any(row[0] in wanted for row in names[under:]):
        for at, name in enumerate(header):
            if name in wanted and name not in replies and at < len(rows[under]):
                replies[name] = said(rows[under], at)
        return replies
    for row, folded in zip(rows, names, strict=True):
        if folded[0] in wanted and folded[0] not in replies:
            replies[folded[0]] = said(row, 1)
    return replies


_JSON_LIST_RE = re.compile(r"\[\s*\{.*\}\s*\]", re.DOTALL)


def _listed_fields(text: str, wanted: frozenset[str]) -> dict[str, str | None]:
    """The fields of a Markdown table ("| Supplier | Acme [1] |", its source in the same
    cell or the next) or of a JSON list ({"field": …, "value": …, "source": …}); empty
    when the reply is neither."""

    if replies := _table_fields(text, wanted):
        return replies
    found = _JSON_LIST_RE.search(text)
    try:
        items = loads_whole(found.group(0)) if found is not None else None
    except ValueError:
        return {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and "value" in item:
            name = fold_name(str(item.get("field", item.get("name", ""))))
            if name in wanted and name not in replies:
                replies[name] = _json_value(item)
    return replies


def _line_replies(text: str, wanted: frozenset[str]) -> dict[str, str | None]:
    replies: dict[str, str | None] = {}
    # A field whose value is on the lines below its name, and what they gave so far.
    open_field: str | None = None
    parts: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _LINE_RE.match(line)
        name = fold_name(match.group(1)) if match else ""
        if match and (not wanted or name in wanted):
            # "**Parties:**" leaves only the closing "**" as its value.
            value = match.group(2) if match.group(2).strip("*_` ") else ""
            # The first value given wins; a name with none ("total:" as a heading over
            # "- total: 40 [1]") leaves the field open to a later line.
            unread = not replies.get(name)
            open_field, parts = (name if unread and not value else None), []
            if unread:
                replies[name] = value
            continue
        if open_field is None:
            continue
        item = _ITEM_RE.match(line)
        if item:
            # Its own emphasis and full stop, which joined would stay inside the value.
            parts.append(re.sub(r"\]\s*\.$", "]", item.group(1).replace("**", "")))
        elif not parts and match is None and _CITED_RE.search(line):
            parts.append(line.strip())
        else:
            # Prose, or another "label: value" line: not this field's.
            open_field = None
            continue
        replies[open_field] = ", ".join(parts)
        if not item:
            open_field = None
    return replies


def _clean_value(raw: str, sources: int) -> str:
    """The value without its citation markers or markdown emphasis. A full stop after
    the citation ("Acme [1].") ends the line, not the value; one before it ("Acme
    Inc. [1]") and a leading one (".5%") are the value's own."""

    # "40 euros [1], [2]": the comma is between the markers.
    raw = re.sub(r"\]\s*[,;]\s*(?=\[\d)", "]", raw)
    value = strip_citation_markers(raw, sources).strip().strip("*").strip()
    if re.search(r"\]\s*\.\s*$", raw):
        value = value.removesuffix(".").rstrip()
    return value


def parse_extraction(
    reply: str, fields: Sequence[ExtractionField], passages: Sequence[RerankedChunk]
) -> list[ExtractedValue]:
    """Each field's value as the reply gives it, with the passages it cites (and the
    sentence of each it rests on)."""

    reply = normalize_citation_markers(reply)
    replies = _replies(reply, frozenset(fold_name(item.name) for item in fields))
    offered = source_citations(passages)
    offered_numbers = [source.source_number for source in offered]
    values: list[ExtractedValue] = []
    for item in fields:
        raw = replies.get(fold_name(item.name)) or ""
        value = _clean_value(raw, len(passages))
        if not value or _NOT_FOUND_RE.match(value):
            values.append(ExtractedValue(item.name, "not_found"))
            continue
        numbers = cited_numbers(raw, len(passages))
        if _NOT_SAID_RE.fullmatch(value) or (not numbers and _NOTHING_RE.fullmatch(value)):
            values.append(ExtractedValue(item.name, "not_found"))
            continue
        cited = [source for source in offered if source.source_number in numbers]
        if not cited:
            values.append(ExtractedValue(item.name, "unsupported", value))
            continue
        sentence = f"{value} " + " ".join(f"[{source.source_number}]" for source in cited)
        # "4,200" read where the passage says 4,500 looked as sure as any other value.
        # The passages beside the cited ones count: a line can run over from one to the next.
        beside = sorted({at for n in numbers for at in (n - 1, n, n + 1)} & set(offered_numbers))
        checked = f"{value} " + " ".join(f"[{number}]" for number in beside)
        status = "not_in_source" if unsupported_numbers(checked, passages) else "found"
        values.append(
            ExtractedValue(item.name, status, value, attach_spans(sentence, cited, passages))
        )
    return values


def extract_row(
    filename: str,
    fields: Sequence[ExtractionField],
    passages: Sequence[RerankedChunk],
    generator: ChatGenerator,
    settings: AppSettings,
) -> ExtractionRow:
    """These fields read out of one document: one LLM call over ``passages``, with room
    for a line per field; ``truncated`` when the reply still stopped at the token limit (the fields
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


class _Group:
    """Fields asked together, and the passages kept for them within the prompt's room."""

    def __init__(self, room: int) -> None:
        self.fields: list[ExtractionField] = []
        # Each field's matches, best first.
        self.found: list[list[RerankedChunk]] = []
        self.kept: dict[str, RerankedChunk] = {}
        self._room = room

    def add(self, chunks: Sequence[RerankedChunk]) -> bool:
        """Keep ``chunks`` (those not kept already) if they fit; whether they did."""

        new = [chunk for chunk in chunks if chunk.chunk_id not in self.kept]
        size = sum(_packed_size(chunk) for chunk in new)
        if size > self._room:
            return False
        self.kept.update((chunk.chunk_id, chunk) for chunk in new)
        self._room -= size
        return True


def field_groups(
    whole: Sequence[RerankedChunk],
    budget: int,
    fields: Sequence[ExtractionField],
    search: Callable[[str], Sequence[RerankedChunk]],
) -> list[tuple[list[ExtractionField], list[RerankedChunk]]]:
    """The prompts one document's extraction takes: the fields each asks, and the
    passages (in document order) it reads them from.

    A document within ``budget`` characters is one prompt over all of it. A longer one
    is read through each field's best matches (``search``): fields share a prompt for as
    long as every one's best passages (SURE_PASSAGES) fit it, then its room left goes to
    their next matches in turn, and last to the passages beside those kept (a value is
    often stated next to the passage that ranks best for its name). Before, all fields'
    matches were cut to one prompt in document order, and a field whose passages came
    late in the document lost them all."""

    if sum(_packed_size(chunk) for chunk in whole) <= budget:
        return [(list(fields), list(whole))]
    groups: list[_Group] = []
    for item in fields:
        query = f"{item.name.replace('_', ' ')} {item.description}".strip()
        # A passage longer than the whole budget is cut to it, as a summary's is.
        found = [_pack([chunk], budget)[0][0] for chunk in search(query)]
        best = found[:SURE_PASSAGES]
        if not groups or not groups[-1].add(best):
            groups.append(_Group(budget))
            # Too long together even for a prompt of their own: the best one alone.
            if not groups[-1].add(best):
                groups[-1].add(found[:1])
        groups[-1].fields.append(item)
        groups[-1].found.append(found)
    order = {chunk.chunk_id: index for index, chunk in enumerate(whole)}
    for group in groups:
        for rank in range(1, max(map(len, group.found), default=0)):
            for found in group.found:
                group.add(found[rank : rank + 1])
        for chunk_id in list(group.kept):
            at = order.get(chunk_id)
            if at is not None:
                group.add(whole[max(at - 1, 0) : at])
                group.add(whole[at + 1 : at + 2])
    return [
        (
            group.fields,
            sorted(group.kept.values(), key=lambda chunk: order.get(chunk.chunk_id, len(order))),
        )
        for group in groups
    ]


def _renumbered(value: ExtractedValue, offset: int) -> ExtractedValue:
    if not offset or not value.sources:
        return value
    return dataclasses.replace(
        value,
        sources=[
            dataclasses.replace(source, source_number=source.source_number + offset)
            for source in value.sources
        ],
    )


def read_row(
    filename: str,
    whole: Sequence[RerankedChunk],
    budget: int,
    fields: Sequence[ExtractionField],
    search: Callable[[str], Sequence[RerankedChunk]],
    generator: ChatGenerator,
    settings: AppSettings,
    should_stop: Callable[[], bool],
) -> ExtractionRow:
    """One document's row: ``field_groups``' prompts asked one after the other, each
    waiting its turn at a local model (OLLAMA_MAX_PARALLEL), as a summary's calls do —
    sent straight away, they queued inside Ollama behind people's questions. A call that
    fails is made once more; failing again costs its own fields only (all of them failing
    is the document's error). Raises
    ``QuestionAbandoned`` once ``should_stop`` (the server or its workspace is going)."""

    # Per document: the job reads them all on one thread, and the flag stays set.
    begin_usage()
    row = ExtractionRow(filename)
    offset = 0
    unread: list[str] = []
    failure: Exception | None = None
    for asked, passages in field_groups(whole, budget, fields, search):
        # Checked here too: a hosted provider's wait_for_model never waits, nor looks.
        if should_stop():
            raise QuestionAbandoned
        part = None
        # Once more, unless a call before kept failing: the model is down, and each may
        # take its whole timeout.
        for _ in range(1 if failure is not None else 2):
            slot = drain(wait_for_model(settings, should_stop))
            try:
                part = extract_row(filename, asked, passages, generator, settings)
                break
            except QuestionAbandoned:
                raise
            except Exception as exc:  # noqa: BLE001 - the last one is reported below
                error = exc
            finally:
                slot.release()
            if should_stop():
                raise QuestionAbandoned
        if part is None:
            failure = error
            unread += [item.name for item in asked]
            row.values += [ExtractedValue(item.name, "not_read") for item in asked]
            continue
        # Numbered on across the groups, so a number is one passage within the row.
        row.values += [_renumbered(value, offset) for value in part.values]
        offset += len(passages)
        row.truncated = row.truncated or part.truncated
    if failure is not None:
        if len(unread) == len(fields):
            raise failure
        row.incomplete = f"not read: {', '.join(unread)} ({public_error_message(failure)})"
    row.prompt_cut = was_prompt_cut()
    return row


NO_SUCH_DOCUMENT = "No indexed document by that name."


def content_key(sha256: object, uploaded_at: object) -> str:
    """What says a document holds the same as before: its bytes' hash, or, for one indexed
    before that was kept, when it was uploaded."""

    return sha256 if isinstance(sha256, str) and sha256 else f"uploaded {uploaded_at}"


def read_document(
    filename: str,
    fields: Sequence[ExtractionField],
    repository: VectorRepository,
    pipeline: RagPipeline,
    generator: ChatGenerator,
    settings: AppSettings,
    should_stop: Callable[[], bool],
) -> ExtractionRow:
    """``read_row`` over an indexed document: what an extraction and a register's updates
    both do."""

    payloads = repository.chunks_for_filename(
        settings, filename, None, limit=SUMMARY_MAX_DOCUMENT_CHUNKS
    )
    whole = [chunk for chunk in map(payload_chunk, payloads) if chunk is not None]
    if not whole:
        return ExtractionRow(filename, error=NO_SUCH_DOCUMENT)

    def search(query: str) -> list[RerankedChunk]:
        # Not for_generation: that adds neighbours' text (the budget counts passages)
        # and, with decomposition, expansion or a hop on, model calls per field.
        phase = pipeline.retrieve(query, filenames=[filename], for_generation=False)
        return list(phase.context_chunks)

    budget = batch_char_budget(settings, fields_size(fields))
    row = read_row(filename, whole, budget, fields, search, generator, settings, should_stop)
    # From the passages themselves: the listing may already know of a newer version.
    keys = {content_key(p.get("content_sha256"), p.get("uploaded_at")) for p in payloads}
    row.content = keys.pop() if len(keys) == 1 else ""
    return row

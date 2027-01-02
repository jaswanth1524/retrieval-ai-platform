"""Continuing an answer cut off at the output limit (``POST /questions/continue`` and
``AUTO_CONTINUE_MAX``), moved out of ``api/pipeline.py``; it re-exports these names.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from api.citations import normalize_citation_markers
from api.claude_models import prefill_refused
from api.generation import (
    ChatMessage,
)
from api.llm import ChatGenerator, reset_finish_reason, stopped_at_token_limit
from api.reranking import (
    RerankedChunk,
)
from api.settings import AppSettings
from api.tracing import (
    QueryTrace,
)

CONTINUE_INSTRUCTION = (
    "Your answer above was cut off before it finished. Continue it from exactly where it "
    "stopped: do not repeat anything already written, and keep citing the sources by "
    "their [n] numbers."
)


class ContinueRefused(Exception):
    """A cut-off answer that can't be continued, with the HTTP status that says why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ContinuePlan:
    trace: QueryTrace
    chunks: list[RerankedChunk]


# Providers whose chat API continues a trailing assistant message (prefill) — measured
# on Ollama (qwen2.5); Anthropic documents it for Claude before 4.6 (later ones answer
# 400, see ``claude_models``). Asked in words instead ("continue where
# you stopped"), qwen2.5 started its answer over every time. Hosted OpenAI ignores a
# trailing assistant message, so it is asked in words.
_PREFILL_PROVIDERS = frozenset({"ollama", "anthropic", "openai_compatible"})


def continuation_messages(
    base: Sequence[ChatMessage], answer_so_far: str, settings: AppSettings
) -> list[ChatMessage]:
    """The prompt that asks for the rest of ``answer_so_far``: the answer as a trailing
    assistant message to continue, or, where the provider can't, followed by a request
    to go on."""

    provider = settings.llm_provider.lower().strip()
    model = {
        "anthropic": settings.anthropic_model,
        "openai_compatible": settings.openai_compatible_model,
    }.get(provider)
    if provider in _PREFILL_PROVIDERS and not prefill_refused(model or ""):
        # Anthropic refuses a prefill ending in whitespace; the join puts it back.
        return [*base, {"role": "assistant", "content": answer_so_far.rstrip()}]
    return [
        *base,
        {"role": "assistant", "content": answer_so_far},
        {"role": "user", "content": CONTINUE_INSTRUCTION},
    ]


def base_prompt(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """A trace's prompt without what a Continue added (the answer so far, the request to
    go on), so continuing again starts from the original prompt, not a nested one."""

    trimmed = list(messages)
    if trimmed and trimmed[-1]["role"] == "user" and trimmed[-1]["content"] == CONTINUE_INSTRUCTION:
        trimmed = trimmed[:-1]
    if trimmed and trimmed[-1]["role"] == "assistant":
        trimmed = trimmed[:-1]
    return trimmed


def drop_restart(before: str, after: str) -> str:
    """``after`` without a restart: a model asked to continue that writes the answer
    again from the top has the part it repeats removed (the rest is the new text), and
    one that starts again a few words back has those words removed."""

    return _drop_restart(before, after)[0]


def _drop_restart(before: str, after: str) -> tuple[str, bool]:
    """``drop_restart``, and whether what is left finishes the word ``before`` was cut
    in (so the two are joined with no space between them)."""

    head = after.lstrip()
    probe = before.lstrip()[:40]
    if len(probe) < 20 or not head.startswith(probe):
        return _drop_repeated_tail(before, after)
    original = before.lstrip()
    shared = 0
    while shared < min(len(original), len(head)) and original[shared] == head[shared]:
        shared += 1
    # All of ``before`` repeated: what is left goes on exactly where it was cut ("€1" and
    # "20 per night").
    return head[shared:], shared == len(original)


# Punctuation a Chinese or Japanese clause starts after.
_CLAUSE_ENDS = "。，、；：！？（「『“"

# How far back a continuation is looked at for words it repeats: a whole list item.
_REPEAT_MAX_CHARS = 400


def _drop_repeated_tail(before: str, after: str) -> tuple[str, bool]:
    """``after`` without what it repeats from the end of ``before``. Measured on
    gpt-5-mini continuing by instruction (AUTO_CONTINUE_MAX): "… It also" went on "It
    also states …", "… expense policies (" on "policies (no …", a cut list item was
    written again from its "- ", a lone "- " was followed by "- Review …", and "…
    within" by "within two days". The repeat must start where a word starts and be two
    words or more, a whole line, or one word of four letters or more (its comma, colon
    or semicolon included) — so "… of the" followed by "the policy" keeps its "the".
    The flag is True when the rest finishes the word the cut was in: "… The reimburse"
    went on "reimbursement is paid", whose rest "ment is paid" takes no space (pass 27)."""

    head = after.lstrip()
    end = before.rstrip()
    for size in range(min(len(end), _REPEAT_MAX_CHARS), 0, -1):
        tail = end[-size:]
        if tail[:1].isspace():
            continue
        if size < len(end) and not end[-size - 1].isspace():
            # Chinese and Japanese: a clause repeated from its punctuation on. Four
            # characters or more, as a shorter run is often doubled on purpose.
            if (
                end[-size - 1] in _CLAUSE_ENDS
                and size >= 4
                and _UNSPACED_RE.search(tail)
                and head.startswith(tail)
            ):
                return head[size:], False
            continue  # not where a word starts
        whole_line = size == len(end) or end[-size - 1] == "\n"
        words = tail.split()
        # One word may end in its punctuation: gpt-4o-mini cut at "… Furthermore,"
        # went on "Furthermore, software …" (pass 21).
        word = tail.rstrip(",;:")
        if not (len(words) >= 2 or whole_line or (len(word) >= 4 and word.isalpha())):
            continue
        if head.startswith(tail):
            rest = head[len(tail) :]
            # The cut text keeps its own trailing space ("- "): not a second one.
            if before[-1:].isspace():
                return rest.lstrip(), False
            return rest, tail[-1:].isalnum() and rest[:1].isalnum()
    return after, False


# Markdown emphasis or code markers at a cut. One that closes ("**" then a line break,
# space, punctuation or the end) belongs to the text before it; one that opens (at the
# start or after a space) belongs to the word after it, as a straight quote does. A
# space between either and its text breaks the markup ("**Security Policy: **" shows the asterisks).
_CLOSING_MARKER_RE = re.compile(r"[*_`]+(?:$|[\s.,;:!?)\]}'\"])")
_OPENING_MARKER_RE = re.compile(r"(?:^|\s)[*_`\"']+$")


# A list item's start: "3. ", "3)", "3、" or "- " (not the figure "3.5").
_LIST_ITEM_RE = re.compile(r"[ \t]*(?:(?P<number>\d{1,3})[.)、](?!\d)|(?P<bullet>[-*•])(?=\s))")
# A citation marker the output limit cut part way: "[", "[1", "[1, " or "【1".
_HALF_MARKER_RE = re.compile(r"[ \t]*(?:\[(?:\d[\d\s,，、\-–]*)?|【\d*)\s*$")
# Chinese and Japanese characters, their punctuation and full-width forms: written with
# no space between them, or against a number ("出差结束后30天"). Not Hangul.
_UNSPACED_RE = re.compile(r"[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def _next_item(before: str, after: str) -> str | None:
    """``before`` and ``after`` on lines of their own when ``after`` starts the list
    item that follows the one ``before`` was cut in, else None. A marker cut part way
    is dropped from ``before``: asked in words, gpt-4o-mini cut after "[" went on
    "3. …", and the two read "[3. …"."""

    kept = _HALF_MARKER_RE.sub("", before).rstrip()
    if not kept:
        return None
    cut_in = _LIST_ITEM_RE.match(kept.rsplit("\n", 1)[-1])
    rest = after.lstrip()
    follows = _LIST_ITEM_RE.match(rest)
    if cut_in is None or follows is None:
        return None
    if cut_in["number"] is not None:
        if follows["number"] is None or int(follows["number"]) != int(cut_in["number"]) + 1:
            return None
    elif follows["bullet"] != cut_in["bullet"]:
        return None
    return f"{kept}\n{rest}"


def join_continuation(before: str, after: str, *, prefilled: bool = False) -> str:
    """A cut-off answer and its continuation as one text. Continuing a prefill, the
    model writes its own leading space where a word ends (" can be", or "2]" inside a
    marker): the two are joined as they are. Asked in words, a space goes between them
    unless either side already has one, the continuation starts with punctuation or a
    closing Markdown marker, or the cut came just after an opening bracket, quote or
    Markdown marker, or between Chinese or Japanese text. The next item of a list gets
    its own line (``_next_item``, which may shorten ``before``)."""

    if not after:
        return before
    if prefilled:
        return before.rstrip() + after
    listed = _next_item(before, after)
    if listed is not None:
        return listed
    if _UNSPACED_RE.match(before[-1:]) or _UNSPACED_RE.match(after[:1]):
        return before + after
    if before[-1:].isspace() or after[:1].isspace() or after[:1] in ".,;:!?)]}'\"":
        return before + after
    if before[-1:] in "([{\u201c\u2018":  # cut just after an opening bracket or quote
        return before + after
    if _CLOSING_MARKER_RE.match(after) or _OPENING_MARKER_RE.search(before):
        return before + after
    return f"{before} {after}"


def continue_text(
    before: str, reply: str, *, prefilled: bool, check_restart: bool | None = None
) -> tuple[str, str]:
    """A cut-off answer and the model's reply to "continue" as (the joined answer, the
    text it added). The three ways an answer is continued (a Continue, the stream's and
    the sync route's AUTO_CONTINUE_MAX) all join here. Asked in words, a restart or a
    repeated tail is dropped first (``drop_restart``); ``check_restart`` does that for a
    prefill too (a Continue does: its reply is read whole). Both sides are taken with
    their citation markers normalized by the caller."""

    if check_restart is None:
        check_restart = not prefilled
    added, finishes_word = _drop_restart(before, reply) if check_restart else (reply, False)
    if not added:
        return before, added
    if finishes_word and not prefilled:
        return before + added, added
    return join_continuation(before, added, prefilled=prefilled), added


_MARKER_AT_CUT_RE = re.compile(r"\s*\[\d+\]\s*$")
# What follows a sentence that was whole where the answer was cut: its full stop, a new
# line, or nothing. Not the dot of "sales.csv" or "12.50".
_SENTENCE_OVER_RE = re.compile(r"[ \t]*(?:\n|$|[.!?](?!\w)|[。！？])")


def split_marker_at_cut(answer: str) -> tuple[str, str]:
    """A cut-off answer whose citations were added afterwards (``backfill_citations``)
    as the model's own words and the marker added where it was cut, or ``""``: gone on
    from as it stood, "with up to [1]" read "with up to [1]5 unused days"."""

    found = _MARKER_AT_CUT_RE.search(answer)
    return (answer[: found.start()], found[0].rstrip()) if found else (answer, "")


def put_marker_back(before: str, answer: str, marker: str) -> str:
    """``answer`` (``before`` and its continuation) with ``split_marker_at_cut``'s marker
    where it was, if the sentence ended there; elsewhere it would stand mid-sentence."""

    head = before.rstrip()
    rest = answer[len(head) :]
    if marker and answer.startswith(head) and _SENTENCE_OVER_RE.match(rest):
        return f"{head}{marker}{rest}"
    return answer


class AutoContinuing:
    """A generator whose answers cut off at the output limit are continued, as
    AUTO_CONTINUE_MAX does on the stream, up to that many times — for the sync route,
    which used to return (and the eval to measure) the cut-off answer the stream
    would have finished. ``stream`` is passed through unchanged."""

    def __init__(self, inner: ChatGenerator, limit: int) -> None:
        self._inner = inner
        self._limit = limit

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        text = self._inner.complete(messages, settings)
        for _ in range(self._limit):
            if not text or not stopped_at_token_limit():
                break
            follow = continuation_messages(messages, text, settings)
            prefilled = follow[-1]["role"] == "assistant"
            reset_finish_reason()
            more = self._inner.complete(follow, settings)
            if not prefilled:
                # Marker for marker: a restart writing "【1】" for "[1]" is a restart.
                text = normalize_citation_markers(text)
                more = normalize_citation_markers(more)
            joined, added = continue_text(text, more, prefilled=prefilled)
            if not added.strip():
                # Still cut off where it was: the empty reply's "stop" would have
                # marked it whole (and kept it in the answer cache).
                reset_finish_reason("length")
                break
            text = joined
        return text

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterable[str]:
        return self._inner.stream(messages, settings)

"""``docrag ask --questions FILE --since ANSWERS``: which answers changed since a run
saved with ``--json``."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, NamedTuple

from cli.client import REFUSED_STATUSES, DocragError

_MARKERS_RE = re.compile(r"\s*\[\d+(?:\s*[-–,]\s*\d+)*\]")
_NUMBER_RE = re.compile(r"\d+(?:[.,:/-]\d+)*")


class Change(NamedTuple):
    question: str
    why: str
    before: str
    now: str


def read_answers(text: str, path: str) -> list[dict[str, Any]]:
    """The answers ``ask --questions --json`` printed."""

    try:
        saved = json.loads(text)
    except ValueError as exc:
        raise DocragError(f"{path} is not JSON: {exc}") from exc
    if not isinstance(saved, list) or not all(
        isinstance(item, dict) and isinstance(item.get("question"), str) for item in saved
    ):
        raise DocragError(f"{path} doesn't hold the answers of `docrag ask --questions … --json`.")
    return saved


def _plain(answer: dict[str, Any]) -> str:
    return " ".join(_MARKERS_RE.sub("", str(answer.get("answer", ""))).split())


def _passages(answer: dict[str, Any]) -> set[str]:
    # A passage's id is a hash of its text and place: an edited one has another.
    return {str(source.get("chunk_id")) for source in answer.get("sources") or []}


def why_changed(before: dict[str, Any], now: dict[str, Any]) -> str | None:
    """Why ``now`` isn't the answer ``before`` was; None when it is, or when the model
    only worded it differently: the same figures, from passages it cited before."""

    refused, refuses = (item.get("answer_status") in REFUSED_STATUSES for item in (before, now))
    if refused and refuses:
        return None
    if refused:
        return "answered now"
    if refuses:
        return "no longer answered"
    said, says = _plain(before), _plain(now)
    if said == says:
        return None
    if set(_NUMBER_RE.findall(said)) != set(_NUMBER_RE.findall(says)):
        return "other figures"
    if _passages(now) - _passages(before):
        return "from other or edited passages"
    return None


def changes(
    before: Sequence[dict[str, Any]], now: Sequence[dict[str, Any]]
) -> tuple[list[Change], int]:
    """The answers that changed, and how many questions had none to compare with. One
    that failed now isn't a change; the caller reports it as a failure."""

    earlier = {item["question"]: item["answer"] for item in before if item.get("answer")}
    found: list[Change] = []
    new = 0
    for item in now:
        answer = item.get("answer")
        if not answer:
            continue
        was = earlier.get(item["question"])
        if was is None:
            new += 1
            continue
        why = why_changed(was, answer)
        if why is not None:
            then, today = (str(each.get("answer", "")).strip() for each in (was, answer))
            found.append(Change(item["question"], why, then, today))
    return found, new

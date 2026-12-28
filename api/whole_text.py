"""Text with half a character in it, made whole.

An emoji is two UTF-16 units; text cut by length in a browser, a damaged file or a model
server's stream can end after the first. JSON carries such a half (``\\ud83d``) into a
Python string, but nothing can write it out again: not an answer, sqlite or a hash.
"""

from __future__ import annotations

import json
import re
from typing import Any

_SURROGATE_ESCAPE_RE = re.compile(rb"\\u[dD][89a-fA-F]")


def whole_text(text: str) -> str:
    """``text`` with the two halves of a character joined and a lone half as U+FFFD."""

    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def ends_in_half(text: str) -> bool:
    """Whether ``text`` stops after a character's first half: the other may follow."""

    return "\ud800" <= text[-1:] <= "\udbff"


def loads_whole(raw: str | bytes) -> Any:
    """``json.loads`` for a file somebody hands over, or a model's reply: one name with half
    a character in it, written as an escape, failed a whole restore."""

    data = json.loads(raw)
    encoded = raw.encode("utf-8", "replace") if isinstance(raw, str) else raw
    if not _SURROGATE_ESCAPE_RE.search(encoded):
        return data
    return json.loads(whole_text(json.dumps(data, ensure_ascii=False)))

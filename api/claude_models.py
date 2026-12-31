"""What a Claude model does with a request, told from its name (never over the network).

From Anthropic's documentation: Claude 5 and later think unless told not to, inside
``max_tokens``, and most can't be told; 4.6 and later refuse a trailing assistant message;
4.7 and later refuse a temperature."""

from __future__ import annotations

import re

# "claude-opus-4-6", "claude-3-5-sonnet-20241022", "claude-sonnet-4.6": the date in
# "claude-opus-4-20250514" is no minor version.
_VERSION_RE = re.compile(
    r"claude-(?:[a-z]+-)?(?P<major>\d{1,2})(?!\d)(?:[-.](?P<minor>\d{1,2})(?!\d))?", re.IGNORECASE
)


def claude_version(model: str) -> tuple[int, int] | None:
    """(5, 5) of "anthropic/claude-sonnet-5-5"; None for another model or an unknown name."""

    found = _VERSION_RE.search(model)
    return (int(found["major"]), int(found["minor"] or 0)) if found else None


def _from(model: str, first: tuple[int, int]) -> bool:
    """``model`` is a Claude of version ``first`` or later, or one of no known version."""

    if "claude-" not in model.lower():
        return False
    version = claude_version(model)
    return version is None or version >= first


def thinks_unasked(model: str) -> bool:
    """It spends output tokens on thinking without being asked to."""

    return claude_version(model) is not None and _from(model, (5, 0))


def prefill_refused(model: str) -> bool:
    """It answers 400 to a conversation ending with an assistant message."""

    return _from(model, (4, 6))


def temperature_refused(model: str) -> bool:
    """It answers 400 to any temperature but its own."""

    return _from(model, (4, 7))

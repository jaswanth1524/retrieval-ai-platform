"""What an extraction asks for and gives back: shared by ``extraction``, which reads the
documents, and the registers kept of it, which an answer may use (importing ``extraction``
there would import the pipeline again)."""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass

from api.citations import SourceCitation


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


def fold_name(name: str) -> str:
    """A field name compared without case, and with "_", "-" and spaces alike
    ("start_date" is "Start date")."""

    return re.sub(r"[\s_-]+", " ", name).strip().casefold()


def content_key(sha256: object, uploaded_at: object) -> str:
    """What says a document holds the same as before: its bytes' hash, or, for one indexed
    before that was kept, when it was uploaded."""

    return sha256 if isinstance(sha256, str) and sha256 else f"uploaded {uploaded_at}"

"""Conversations kept on the server, shared links and scheduled questions."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.answers import CitationResponse
from api.schemas.limits import (
    MAX_QUESTION_CHARS,
    REQUEST_FILENAMES_MAX,
    RequestFilename,
    RequestTag,
)

SHARE_MAX_TURNS = 100


SHARE_TITLE_MAX_CHARS = 200


class SharedTurn(BaseModel):
    """One question and its answer as it was shown: the answer text, its sources with
    the passages' text, and how it was answered."""

    question: str = Field(max_length=20_000)
    answer: str = Field(max_length=200_000)
    sources: list[CitationResponse] = Field(default=[], max_length=100)
    # The answer's answer_status (extensible), the model that wrote it, when it was asked.
    answer_status: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=200)
    asked_at: float | None = None
    truncated: bool = False
    # Set by the server, whatever the request says: each source's page, section and
    # text were read from the index when it was shared, and how many it didn't hold
    # (re-indexed or deleted since the answer) were left out. False on older shares.
    sources_checked: bool = False
    sources_dropped: int = 0


class ShareCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=SHARE_TITLE_MAX_CHARS)
    turns: list[SharedTurn] = Field(min_length=1, max_length=SHARE_MAX_TURNS)


class ShareSummaryResponse(BaseModel):
    id: str
    title: str
    workspace: str
    created_at: float
    # Null: kept until deleted (SHARE_TTL_DAYS=0).
    expires_at: float | None = None
    # The name of the key that shared it (API_KEYS_FILE), "full"/"read", or "open".
    created_by: str
    turns: int


# A scheduled question is asked at least this often: every 90 days.
SCHEDULE_MAX_HOURS = 24 * 90


class ScheduleCreateRequest(BaseModel):
    """POST /schedules: a question to ask again every so often."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    every_hours: int = Field(default=24, ge=1, le=SCHEDULE_MAX_HOURS)
    # As a question's own: only these documents, or documents with any of these tags.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


class ScheduledAnswerResponse(BaseModel):
    answer: str
    answer_status: str
    sources: list[CitationResponse]


class ScheduledChangeResponse(BaseModel):
    """One time the answer changed."""

    at: float
    # answered_now, no_longer_answered, other_figures or other_facts; others may come.
    why: str
    before: str
    after: str


class ScheduleResponse(BaseModel):
    id: str
    question: str
    every_hours: int
    filenames: list[str] = []
    tags: list[str] = []
    created_at: float
    # The name of the key that made it.
    created_by: str
    next_run_at: float
    # It is that time already: being asked, or within a minute. By the server's clock, for
    # clients whose own is off.
    due: bool = False
    # Last looked at; last put to the model (not again while nothing it could be
    # answered from changed).
    checked_at: float | None = None
    asked_at: float | None = None
    # The answer later ones are compared with; null before the first run.
    answer: ScheduledAnswerResponse | None = None
    # Newest first, the last few.
    changes: list[ScheduledChangeResponse] = []
    # Why the last run gave no answer; it is tried again at ``next_run_at``.
    error: str | None = None


class ScheduleListResponse(BaseModel):
    schedules: list[ScheduleResponse]


class ChatSaveRequest(BaseModel):
    """PUT /chats/{id}: a whole conversation, as the UI keeps it."""

    # The revision this copy was made from; 0 when the server had none.
    base_revision: int = Field(default=0, ge=0)
    conversation: dict[str, Any]


class ChatRevisionResponse(BaseModel):
    revision: int


class ChatRecordResponse(BaseModel):
    """One conversation as the server has it; ``conversation`` is null once deleted."""

    id: str
    revision: int
    # When it was deleted, in the client's milliseconds.
    deleted_at: float | None = None
    conversation: dict[str, Any] | None = None


class ChatChangesResponse(BaseModel):
    """GET /chats: what changed since a revision, oldest change first."""

    # Whose history this is (the key's name), and whether everyone who uses this server
    # shares it (one key for all, or none).
    owner: str
    shared: bool
    # Names this history. Another one than last time (another key, or the server's file
    # was lost), or a ``revision`` below the one asked from: start over from 0.
    history: str
    # Ask again from here; ``more``: at once, this was one page of it.
    revision: int
    more: bool = False
    # How long a delete is remembered. A client away for longer can't tell a deleted
    # conversation from one the server never had.
    tombstone_days: int
    chats: list[ChatRecordResponse]


class ShareListResponse(BaseModel):
    shares: list[ShareSummaryResponse]


class SharedConversationResponse(ShareSummaryResponse):
    """GET /shares/{id}: the frozen conversation."""

    conversation: list[SharedTurn]

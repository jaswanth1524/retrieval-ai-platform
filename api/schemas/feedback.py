"""Ratings of answers."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api.schemas.limits import (
    FEEDBACK_CITATION_NUMBER_MAX,
    FEEDBACK_CITED_FILENAMES_MAX,
    FEEDBACK_EXCERPT_MAX_CHARS,
    MAX_QUESTION_CHARS,
    REQUEST_TRACE_ID_MAX_CHARS,
    RequestFilename,
)


class FeedbackRequest(BaseModel):
    """A thumbs up/down rating of an assistant answer, optionally one citation.

    Denormalized rather than trace_id-only: the client already holds the question,
    answer, and cited filenames for the turn being rated, and TraceStore's ring
    buffer can evict trace_id before this ever reaches durable storage.
    """

    trace_id: str | None = Field(default=None, max_length=REQUEST_TRACE_ID_MAX_CHARS)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    answer_excerpt: str = Field(min_length=1, max_length=FEEDBACK_EXCERPT_MAX_CHARS)
    cited_filenames: list[RequestFilename] = Field(
        default_factory=list, max_length=FEEDBACK_CITED_FILENAMES_MAX
    )
    rating: Literal["up", "down"]
    # Set only when the rating targets one specific citation (its [n] source_number
    # as shown in the answer), rather than the answer as a whole.
    citation_source_number: int | None = Field(default=None, ge=1, le=FEEDBACK_CITATION_NUMBER_MAX)
    # What was rated: an answer to a question (the default, and all a client that
    # predates this sends), a suggested follow-up question, or a summary/comparison.
    # Only "question" ratings become retrieval labels (eval/feedback_dataset.py).
    kind: Literal["question", "follow_up", "summary"] = "question"


class FeedbackResponse(BaseModel):
    """Confirmation that a feedback rating was recorded."""

    id: str


class FeedbackItemResponse(BaseModel):
    """One recorded rating, as stored — the denormalized row, not a trace_id join."""

    id: str
    trace_id: str | None
    question: str
    answer_excerpt: str
    cited_filenames: list[str]
    rating: Literal["up", "down"]
    citation_source_number: int | None
    created_at: float
    kind: Literal["question", "follow_up", "summary"] = "question"
    # The name of the key that gave it (API_KEYS_FILE), "full"/"read"/"open"; "" when
    # recorded before names were.
    key_name: str = ""


class FeedbackListResponse(BaseModel):
    """Recently recorded ratings, newest first."""

    feedback: list[FeedbackItemResponse]

"""Search without an answer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.answers import CitationSpanResponse
from api.schemas.limits import (
    MAX_QUESTION_CHARS,
    REQUEST_FILENAMES_MAX,
    REQUEST_HISTORY_MAX_MESSAGES,
    REQUEST_RERANK_TOP_K_MAX,
    SEARCH_WORKSPACES_MAX,
    RequestChunkId,
    RequestFilename,
    RequestTag,
)
from api.schemas.questions import HistoryMessageRequest, PassageNarrowing


class SearchRequest(PassageNarrowing):
    """Retrieval without an answer: the passages a question would be answered from, or
    (``like_chunk_id``) the passages most like a stored one."""

    query: str = Field(default="", max_length=MAX_QUESTION_CHARS)
    # Each result's rank on the dense and the BM25 search, and with expect_chunk_id or
    # expect_filename, where that passage was lost (`explanation`).
    explain: bool = False
    expect_chunk_id: RequestChunkId | None = None
    expect_filename: RequestFilename | None = None
    # Search from this passage instead of a query: its own stored vectors drive both
    # search legs and the reranker scores against its text; it is left out of the
    # results. 404 when no passage has the id.
    like_chunk_id: RequestChunkId | None = None
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # How many reranked passages to return; capped by the server's fused_top_n (400).
    rerank_top_k: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    workspaces: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=SEARCH_WORKSPACES_MAX,
        description='Search these workspaces together (WORKSPACES_ENABLED; "default" is the '
        "default one) instead of the request's: each is searched with its own settings and "
        "the passages merged by rerank score, each naming its workspace. The key must be "
        "allowed every one. Not with like_chunk_id or explain.",
    )
    order: Literal["relevance", "answer"] = Field(
        default="relevance",
        description='"relevance": the reranker\'s own order. "answer": the order an answer '
        "reads them in — RECENCY_BOOST_WEIGHT and ARCHIVED_DOCUMENT_PENALTY applied (an "
        "archived document by name or tag lower), unless the query asks about the past. "
        "Not with workspaces.",
    )
    history: list[HistoryMessageRequest] | None = Field(
        default=None,
        max_length=REQUEST_HISTORY_MAX_MESSAGES,
        description="The conversation a follow-up belongs to, oldest first: the query is "
        "rewritten into a standalone one first (an LLM call, as /questions makes) and both "
        "are searched. Not with like_chunk_id.",
    )

    @model_validator(mode="after")
    def _query_or_passage(self) -> SearchRequest:
        if not self.query.strip() and self.like_chunk_id is None:
            raise ValueError("Give a query, or like_chunk_id to search from a passage.")
        if self.workspaces and (self.like_chunk_id is not None or self.explain):
            raise ValueError("workspaces can't be combined with like_chunk_id or explain.")
        if self.workspaces and self.order != "relevance":
            raise ValueError('workspaces can\'t be combined with order "answer".')
        return self


class SearchResultResponse(BaseModel):
    """One passage, best first, with the scores that ranked it."""

    rank: int
    filename: str
    page: int
    section: str
    chunk_id: str
    chunk_ordinal: int | None
    text: str
    # RRF-fused hybrid score, then the cross-encoder's score normalized to [0, 1].
    retrieval_score: float
    rerank_score: float
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None
    # The sentences that share the most words with the query (offsets into `text`),
    # for highlighting; empty when none shares enough.
    spans: list[CitationSpanResponse] = []
    # With `explain`: its 1-based rank on the dense and the BM25 search (null: that
    # search didn't return it).
    dense_rank: int | None = None
    sparse_rank: int | None = None
    # With `workspaces`: the workspace the passage is in ("" is the default one).
    workspace: str | None = None


class SearchExplanationResponse(BaseModel):
    """What became of the expected passage (`expect_chunk_id`, or the best passage of
    `expect_filename`): the first search stage that left it out."""

    target: str
    # returned / not_retrieved / not_scored / below_min_score / near_duplicate /
    # past_top_k (extensible).
    outcome: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "returned",
                "not_retrieved",
                "not_scored",
                "below_min_score",
                "near_duplicate",
                "past_top_k",
            ]
        }
    )
    detail: str
    chunk_id: str | None = None
    dense_rank: int | None = None
    sparse_rank: int | None = None
    fused_rank: int | None = None
    rerank_rank: int | None = None
    rerank_score: float | None = None
    returned_rank: int | None = None


class SearchTimingsResponse(BaseModel):
    embed_ms: float
    search_ms: float
    rerank_ms: float


class SearchResponse(BaseModel):
    results: list[SearchResultResponse]
    timings: SearchTimingsResponse
    # No passage cleared RERANK_MIN_SCORE (the bar an answer's sources must clear); the
    # results are the closest ones, best first. Typical of a one- or two-word search,
    # which the cross-encoder scores low even against a passage containing the words.
    weak_matches: bool = False
    # With `explain` and an expected passage: where it was lost.
    explanation: SearchExplanationResponse | None = None
    # With `history`: the standalone query the follow-up was rewritten into.
    searched_as: str | None = None

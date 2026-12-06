"""Pass 31: a document marked archived by a tag, and /search in an answer's order."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from api.dependencies import get_reranker
from api.passage_selection import looks_archived, recency_ordered
from api.reranking import RerankedChunk
from api.retrieval import scored_point_to_chunk
from api.schemas import SearchRequest
from tests.routes_http.support import keyed_client, upload_and_wait


def _chunk(point_id: str, score: float, tags: tuple[str, ...] = ()) -> RerankedChunk:
    return RerankedChunk(
        point_id=point_id,
        filename=f"{point_id}.md",
        page=1,
        section="S",
        chunk_id=point_id,
        text=point_id,
        retrieval_score=0.5,
        rerank_score=score,
        tags=tags,
    )


@pytest.mark.parametrize(
    ("tags", "archived"),
    [
        ((), False),
        (("finance",), False),
        (("Archived",), True),
        (("hr", " superseded "), True),
        (("archives",), False),
    ],
)
def test_a_tag_marks_a_document_archived_as_a_whole_word(
    tags: tuple[str, ...], archived: bool
) -> None:
    assert looks_archived("fees.md", tags) is archived


def test_a_tagged_document_goes_after_the_others_like_an_archived_name() -> None:
    old = _chunk("fees", 0.8, ("archived",))
    new = _chunk("fees2026", 0.7)
    assert recency_ordered([old, new], 0.0, 0.3) == [new, old]
    assert recency_ordered([old, new], 0.0, 0.0) == [old, new]


def test_a_search_hit_carries_its_documents_tags_and_shrugs_off_bad_ones() -> None:
    from qdrant_client import models

    def point(tags: Any) -> models.ScoredPoint:
        payload = {"filename": "a.md", "page": 1, "section": "S", "chunk_id": "c", "text": "t"}
        if tags is not None:
            payload["tags"] = tags
        return models.ScoredPoint(id=1, version=0, score=0.5, payload=payload)

    assert scored_point_to_chunk(point(["archived", 3])).tags == ("archived",)
    assert scored_point_to_chunk(point(None)).tags == ()
    assert scored_point_to_chunk(point("archived")).tags == ()


def test_answer_order_is_not_offered_across_workspaces() -> None:
    with pytest.raises(ValidationError):
        SearchRequest(query="q", workspaces=["a"], order="answer")
    assert SearchRequest(query="q").order == "relevance"


class _OldFirstReranker:
    """Scores the 2019 schedule above the current one, as the real reranker did."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [3.0 if "thirty" in document else 2.0 for document in documents]


def test_search_in_answer_order_puts_a_tagged_archive_after_the_current_document() -> None:
    with keyed_client("", extra_overrides={get_reranker: _OldFirstReranker}) as client:
        old = b"Fees\nFull membership costs thirty pounds a month."
        new = b"Fees\nFull membership costs forty-two pounds a month."
        assert upload_and_wait(client, "fees_a.txt", old)["state"] == "done"
        assert upload_and_wait(client, "fees_b.txt", new)["state"] == "done"

        def order(query: str, how: str) -> list[str]:
            body = client.post("/search", json={"query": query, "order": how}).json()
            return [result["filename"] for result in body["results"]]

        # Untagged: the reranker's order either way.
        assert order("membership price", "answer") == ["fees_a.txt", "fees_b.txt"]
        tagged = client.patch("/documents/fees_a.txt/tags", json={"tags": ["archived"]})
        assert tagged.status_code == 200
        assert order("membership price", "relevance") == ["fees_a.txt", "fees_b.txt"]
        assert order("membership price", "answer") == ["fees_b.txt", "fees_a.txt"]
        # A question about the past keeps the archive where it scored.
        assert order("membership price in 2019", "answer") == ["fees_a.txt", "fees_b.txt"]
        # An answer reads the tagged one second as well.
        answer = client.post("/questions", json={"question": "membership price"}).json()
        assert [source["filename"] for source in answer["sources"]][:1] == ["fees_b.txt"]


_OPENING = "The provided documents do not contain enough information to determine that."


@pytest.mark.parametrize(
    ("after", "status"),
    [
        # qwen2.5 on the hard set: a refusal first, then the cited fact before a "but".
        (
            "The documents mention that a steward who covers four shifts a month pays no "
            "membership fee that month [1], but they do not provide other ways.",
            "answered",
        ),
        (
            "The documents mention that guests may not operate any powered machine [3], "
            "but they do not specify which machines.",
            "answered",
        ),
        # A topic named, nothing given: still a refusal.
        (
            "[1] mentions the location of the first aid kit, but it does not specify where "
            "the band-aid box is.",
            "insufficient_context",
        ),
        ("The context covers travel [1], but does not mention dividends.", "insufficient_context"),
        (
            "The documents mention that there is no information on it [1], but they cover "
            "employees.",
            "insufficient_context",
        ),
    ],
)
def test_a_cited_statement_after_a_refusal_is_a_partial_answer(after: str, status: str) -> None:
    from api.citations import answer_status

    assert answer_status(f"{_OPENING} {after}", 1, 3) == status
    # The refusal alone, cited, stays one.
    assert answer_status(_OPENING[:-1] + " [1].", 1, 3) == "insufficient_context"

"""Documents a name or a tag says were replaced go after the current ones."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from api.answer_cache import answer_cache_key
from api.dependencies import get_reranker
from api.passage_selection import (
    asks_about_the_past,
    looks_archived,
    recency_ordered,
    select_passages,
    without_recency_for_the_past,
)
from api.reranking import RerankedChunk
from api.retrieval import scored_point_to_chunk
from api.schemas import SearchRequest
from tests.factories import make_test_settings
from tests.helpers.answers import ranked_chunk
from tests.routes_http.support import keyed_client, upload_and_wait


@pytest.mark.parametrize(
    ("name", "archived"),
    [
        ("travel_policy_2019_archived.md", True),
        ("Fees-OLD.pdf", True),
        ("handbook (superseded).docx", True),
        ("deprecated/api.md", True),
        ("legacy_setup.txt", True),
        ("household.md", False),
        ("golden_rules.md", False),
        ("archives_index.md", False),
        ("travel_policy.md", False),
    ],
)
def test_a_name_says_its_document_was_replaced_only_as_a_word(name: str, archived: bool) -> None:
    assert looks_archived(name) is archived


def test_archived_passages_go_after_the_others_only_when_asked() -> None:
    old = ranked_chunk("old", 0.8, "fees_2019_archived.md")
    new = ranked_chunk("new", 0.7, "fees_2026.md")
    assert recency_ordered([old, new], 0.0) == [old, new]
    assert recency_ordered([old, new], 0.0, 0.3) == [new, old]
    # Under the score gap, the order stays.
    assert recency_ordered([old, new], 0.0, 0.05) == [old, new]
    # Nothing archived: unchanged.
    plain = ranked_chunk("plain", 0.9)
    assert recency_ordered([plain, new], 0.0, 0.3) == [plain, new]


def test_weak_matches_put_an_archived_document_last_too() -> None:
    """Under the bar the passages kept the reranker's order: an archived one 0.003 ahead
    was read, and cited, first."""

    old = ranked_chunk("old", 0.127, "fees_2019_archived.md")
    new = ranked_chunk("new", 0.124, "fees_2026.md")
    other = ranked_chunk("other", 0.05, "opening_hours.md")
    settings = make_test_settings(
        rerank_min_score=0.15, rerank_fallback_count=3, archived_document_penalty=0.3
    )

    chosen, weak = select_passages([old, new, other], settings, "What is the fee?")
    assert weak and [chunk.point_id for chunk in chosen] == ["new", "other", "old"]

    past, _ = select_passages([old, new, other], settings, "What was the previous fee?")
    assert [chunk.point_id for chunk in past] == ["old", "new", "other"]


def test_the_penalty_and_the_boost_add_up() -> None:
    year = 365 * 24 * 3600.0
    old = ranked_chunk("old", 0.8, "fees_archived.md", uploaded_at=10 * year)
    older = ranked_chunk("older", 0.75, "fees.md", uploaded_at=9 * year)
    # The boost alone keeps the archived (newer) one first; the penalty moves it back.
    assert recency_ordered([old, older], 0.1) == [old, older]
    assert recency_ordered([old, older], 0.1, 0.3) == [older, old]


def test_a_question_about_the_past_keeps_archived_documents_where_they_scored() -> None:
    settings = make_test_settings(archived_document_penalty=0.3)
    assert without_recency_for_the_past(settings, "How much is membership?") is settings
    for question in ("What did it cost in 2019?", "the old fee schedule"):
        past = without_recency_for_the_past(settings, question)
        assert past.archived_document_penalty == 0.0
        assert past.recency_boost_weight == 0.0


def test_new_settings_default_on_and_change_the_answer_key() -> None:
    settings = make_test_settings()
    # On since pass 30 (owner-approved, measured).
    assert settings.archived_document_penalty == 0.3
    assert settings.rerank_dense_blend == 0.5
    plain = answer_cache_key("q", settings, None)
    for change in (
        {"archived_document_penalty": 0.0},
        {"rerank_dense_blend": 0.0},
        {"rerank_dense_blend_below": 0.4},
    ):
        assert answer_cache_key("q", make_test_settings(**change), None) != plain, change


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


@pytest.mark.parametrize(
    ("question", "past"),
    [
        ("How old must I be to join?", False),
        ("Can a 16-year-old use the saw?", False),
        ("May people 65 or older join for free?", False),
        ("Do I need the original receipt?", False),
        ("Is prior approval needed before booking?", False),
        ("Whom do I tell prior to travelling?", False),
        ("What was the old policy?", True),
        ("What did the older version say?", True),
        ("What was the original rule?", True),
        ("How old was the old policy?", True),
        ("What did the 2019 policy say?", True),
    ],
)
def test_an_age_or_an_original_receipt_is_no_question_about_the_past(
    question: str, past: bool
) -> None:
    """Such a question lost what keeps archived documents behind the current ones."""

    assert asks_about_the_past(question) is past


def test_older_than_a_year_is_a_question_about_the_past() -> None:
    assert asks_about_the_past("Which policies are older than 2019?")
    assert not asks_about_the_past("Is anyone older than 65 exempt?")

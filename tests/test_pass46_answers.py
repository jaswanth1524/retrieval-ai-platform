"""Pass 46: questions and answers (each test fails on the code before)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import pytest

from api.dependencies import get_generator, get_reranker
from api.prompting import clip_text
from tests.helpers.answers import Says
from tests.routes_http.support import keyed_client, upload_and_wait

KEY = {"X-API-Key": "shared"}
LEGAL = {**KEY, "X-Workspace": "legal"}


# ---- Several workspaces (H1, H5, H6, H8) --------------------------------------------------


class _Scores:
    """A cross-encoder scoring each passage by the first word it holds of ``by``."""

    def __init__(self, by: dict[str, float]) -> None:
        self.by = by
        self.queries: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.queries.append(query)
        return [
            next((score for word, score in self.by.items() if word in document), 0.0)
            for document in documents
        ]


@pytest.fixture
def spanning() -> Iterator[Any]:
    """Two workspaces and a scoring reranker; the default one stays empty."""

    scores = _Scores({})
    with keyed_client(
        "shared",
        {get_generator: lambda: Says("It is so [1]."), get_reranker: lambda: scores},
        workspaces_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
        rerank_min_score=0.5,
        trace_enabled=True,
    ) as client:
        created = client.post("/workspaces", json={"name": "legal"}, headers=KEY)
        assert created.status_code == 201
        yield client, scores


BOTH = {"workspaces": ["default", "legal"]}


def test_an_empty_workspace_does_not_hide_the_others_closest_passages(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}  # under the bar: only the closest passages are shown
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)

    alone = client.post("/questions", json={"question": "How long?"}, headers=LEGAL).json()
    assert [s["filename"] for s in alone["sources"]] == ["nda.txt"]

    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert [s["filename"] for s in asked["sources"]] == ["nda.txt"]
    assert asked["weak_matches"] is True
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert [r["filename"] for r in found["results"]] == ["nda.txt"]
    assert found["weak_matches"] is True


def test_workspaces_that_all_find_nothing_are_not_called_a_weak_match(spanning: Any) -> None:
    client, _ = spanning
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert found["results"] == [] and found["weak_matches"] is False
    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert asked["answer_status"] == "no_context" and asked["weak_matches"] is False


def test_an_archived_document_comes_second_across_workspaces_too(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"ninety": 0.9, "eighty": 0.8}
    upload_and_wait(client, "fees_archived.txt", b"Fees\nThe fee is ninety euros.", headers=LEGAL)
    upload_and_wait(client, "fees_current.txt", b"Fees\nThe fee is eighty euros.", headers=KEY)

    def order(question: str) -> list[str]:
        asked = client.post("/questions", json={"question": question, **BOTH}, headers=KEY).json()
        trace = client.get(f"/traces/{asked['trace_id']}", headers=KEY).json()
        prompt = trace["prompt_messages"]
        text = "\n".join(str(message["content"]) for message in prompt)
        return sorted(("fees_archived.txt", "fees_current.txt"), key=text.index)

    assert order("What is the fee?") == ["fees_current.txt", "fees_archived.txt"]
    # A question about the past wants the old one.
    assert order("What was the previous fee?") == ["fees_archived.txt", "fees_current.txt"]


def test_a_file_in_another_searched_workspace_is_not_called_missing(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    body = {"question": "How long?", "strong_matches_only": True, **BOTH}

    def status(name: str) -> str:
        asked = client.post("/questions", json={**body, "filenames": [name]}, headers=KEY)
        return str(asked.json()["answer_status"])

    assert status("nda.txt") == "no_context"
    assert status("typo.txt") == "empty_scope"


def test_a_follow_up_search_keeps_the_original_wording_in_every_workspace(
    spanning: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.pipeline_core import PipelineCore

    client, _ = spanning
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    monkeypatch.setattr(
        PipelineCore, "retrieval_query", lambda self, query, *_: "What is the NDA length?"
    )
    also: list[str | None] = []
    real = PipelineCore.retrieve

    def retrieve(self: Any, *args: Any, **kwargs: Any) -> Any:
        also.append(kwargs.get("also_search"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PipelineCore, "retrieve", retrieve)
    history = [{"role": "user", "content": "NDA?"}, {"role": "assistant", "content": "Yes."}]
    body = {"query": "And how long does it last?", "history": history, **BOTH}
    found = client.post("/search", json=body, headers=KEY)
    assert found.json()["searched_as"] == "What is the NDA length?"
    assert also == ["And how long does it last?"] * 2


# ---- H2: refusals in other languages ------------------------------------------------------


# ---- H3: recheck --------------------------------------------------------------------------


# ---- H4: numbers --------------------------------------------------------------------------


# ---- H7, H9, H10, H11 ---------------------------------------------------------------------


def test_a_long_chinese_answer_is_not_cut_to_its_first_line() -> None:
    text = "年假如下：\n" + "员工每年有二十八天假期。" * 400
    assert len(clip_text(text, 1500)) == 1501
    assert clip_text("alpha beta gamma delta", 14) == "alpha beta…"


# ---- Continue after a citation added at the cut ----------------------------------------------

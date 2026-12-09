"""Pass 25: a split follow-up keeps the raw question, and isn't also expanded."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator, get_reranker
from api.pipeline_core import PipelineCore
from api.prompting import (
    CONDENSE_SYSTEM_PROMPT,
    DECOMPOSITION_SYSTEM_PROMPT,
    EXPANSION_SYSTEM_PROMPT,
)
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.routes_http.support import make_settings as route_settings
from tests.test_pass21_decomposition import PARTS, _Overlap

FOLLOWUP = "and how do those compare to the equipment one?"


class _Model:
    def __init__(self) -> None:
        self.expansions = 0

    def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
        system = messages[0]["content"] if messages else ""
        if system == CONDENSE_SYSTEM_PROMPT:
            return "How do the leave and expense policies compare to the equipment policy?"
        if system == EXPANSION_SYSTEM_PROMPT:
            self.expansions += 1
            return "Another way to ask it?"
        if system == DECOMPOSITION_SYSTEM_PROMPT:
            return PARTS
        return "From the documents [1]."

    def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
        yield self.complete(messages, settings)


@pytest.mark.parametrize("stream", [False, True])
def test_a_split_follow_up_searches_the_raw_question_and_is_not_expanded(
    stream: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    searched: list[list[str]] = []
    real = PipelineCore._search

    def watching(self: PipelineCore, queries: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        # Pass 33: the raw follow-up is searched once and its results shared by every
        # part (``shared``), still fused right after the part.
        shared = kwargs.get("shared")
        searched.append([*queries, *([shared.query] if shared is not None else [])])
        return real(self, queries, *args, **kwargs)

    monkeypatch.setattr(PipelineCore, "_search", watching)
    clear_dependency_caches()
    settings = route_settings(
        query_decomposition_enabled=True,
        query_expansion_enabled=True,
        rerank_min_score=0.5,
        citation_retry_enabled=False,
        followups_enabled=False,
    )
    model = _Model()
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: model
    app.dependency_overrides[get_reranker] = lambda: _Overlap()
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", b"Leave\nLeave policy: staff get 28 days.")
        body = {
            "question": FOLLOWUP,
            "history": [
                {"role": "user", "content": "What do the leave and expense policies say?"},
                {"role": "assistant", "content": "28 days of leave [1]."},
            ],
        }
        response = client.post("/questions/stream" if stream else "/questions", json=body)
        assert response.status_code == 200, response.text
    clear_dependency_caches()
    # One search per part, each with the raw follow-up beside it.
    assert searched == [[part, FOLLOWUP] for part in PARTS.splitlines()]
    # The expansion's variants were thrown away for a split question: not asked for.
    assert model.expansions == 0

"""Follow-up questions: rewriting one for the search, and offering more."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.llm import ChatMessage
from api.prompting import generate_followups
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.helpers.answers import LEAVE_DOC, one_document_pipeline, policy_passage, scored_file
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.routes_http.support import make_settings as route_settings
from tests.test_pipeline import FakeGenerator


def test_follow_ups_are_asked_for_in_the_answer_language() -> None:
    seen: list[list[ChatMessage]] = []

    class Recording:
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            seen.append(list(messages))
            return "Wie viele Tage?"

        def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
            yield ""

    settings = make_test_settings(followup_count=2, answer_language="German")
    out = generate_followups("q", "a", [scored_file("a.md", 0.9)], Recording(), settings)

    assert out == ["Wie viele Tage?"]
    assert seen[0][0]["content"].endswith("Write the questions in German.")


def test_a_long_standalone_cjk_question_skips_the_condense_call() -> None:
    from api.prompting import needs_condense

    assert not needs_condense("员工每年可以享受多少天的带薪年假")
    assert not needs_condense("年次休暇は何日取得できますか")
    assert needs_condense("它是多少")
    assert needs_condense("それはいつ")
    assert needs_condense("多少")
    assert needs_condense("What about it?")


class _CountsCondense(FakeGenerator):
    """Rewrites follow-ups (counted) and answers everything else."""

    def __init__(self, answer: str) -> None:
        super().__init__(answer)
        self.condense_calls = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if "standalone search query" in messages[0]["content"]:
            self.condense_calls += 1
            return "What is alpha beta?"
        return super().complete(messages, settings)


def test_a_follow_up_asked_again_reuses_its_rewrite_unless_regenerated() -> None:
    generator = _CountsCondense("Alpha is documented [1].")
    pipeline = one_document_pipeline(generator, followups_enabled=False)
    history: list[ChatMessage] = [
        {"role": "user", "content": "Tell me about alpha beta"},
        {"role": "assistant", "content": "Alpha beta is described in the guide."},
    ]
    pipeline.answer("And what about it?", history=history, use_cache=False)
    assert generator.condense_calls == 1
    # Asked again: the rewrite is remembered — no call, no "condensing" stage.
    events = list(pipeline.answer_stream("And what about it?", history=history))
    assert generator.condense_calls == 1
    assert not any(e["type"] == "stage" and e.get("stage") == "condensing" for e in events)
    # Regenerate asks the model again.
    pipeline.answer("And what about it?", history=history, use_cache=False)
    assert generator.condense_calls == 2


def test_follow_up_questions_may_end_in_a_full_width_mark() -> None:
    from api.prompting import generate_followups
    from tests.factories import make_test_settings

    class Writes:
        def complete(self, messages: Any, settings: Any) -> str:
            return (
                "年假可以结转吗？\nこの休暇は繰り越せますか？\nHow many days carry over?\nNot one."
            )

    settings = make_test_settings(followup_count=5)
    found = generate_followups(
        "年假？", "28天[1]。", [policy_passage("年假28天。")], Writes(), settings
    )  # type: ignore[arg-type]
    assert found == ["年假可以结转吗？", "この休暇は繰り越せますか？", "How many days carry over?"]


def test_a_search_kept_as_asked_is_not_reported_as_rewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.pipeline_core import PipelineCore

    clear_dependency_caches()
    monkeypatch.setattr(PipelineCore, "retrieval_query", lambda self, query, *_: query.strip())
    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", LEAVE_DOC)
        history = [{"role": "user", "content": "Leave?"}, {"role": "assistant", "content": "Yes."}]
        found = client.post("/search", json={"query": " How much leave? ", "history": history})
    clear_dependency_caches()
    assert found.json()["searched_as"] is None

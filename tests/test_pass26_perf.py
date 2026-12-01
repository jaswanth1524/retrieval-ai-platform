"""Pass 26: performance fixes."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.llm import GenerationSlot, someone_is_waiting
from api.prompting import FOLLOWUP_SYSTEM_PROMPT
from api.repository import VectorRepository
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


def test_a_request_waiting_for_the_local_model_is_seen() -> None:
    settings = make_test_settings(llm_provider="ollama", ollama_max_parallel=1)
    holder = GenerationSlot(settings)
    assert holder.acquire()
    assert not someone_is_waiting(settings)
    got = threading.Event()

    def second() -> None:
        slot = GenerationSlot(settings)
        slot.acquire()
        got.set()
        slot.release()

    thread = threading.Thread(target=second)
    thread.start()
    for _ in range(100):
        if someone_is_waiting(settings):
            break
        time.sleep(0.01)
    assert someone_is_waiting(settings)
    holder.release()
    assert got.wait(5)
    thread.join()
    assert not someone_is_waiting(settings)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("busy", [False, True])
def test_follow_ups_give_way_to_a_waiting_question(
    stream: bool, busy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    class _Model:
        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            if messages and messages[0]["content"] == FOLLOWUP_SYSTEM_PROMPT:
                asked.append("followups")
                return "What else is there?\nWhat comes after alpha?"
            return "Alpha is first [1]."

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield self.complete(messages, settings)

    for module in ("api.pipeline_core", "api.answer_stream"):
        monkeypatch.setattr(f"{module}.someone_is_waiting", lambda settings: busy)
    clear_dependency_caches()
    app = hermetic_app(make_settings(followups_enabled=True), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: _Model()
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        upload_and_wait(client, "a.txt", b"Intro\nAlpha is first.")
        route = "/questions/stream" if stream else "/questions"
        response = client.post(route, json={"question": "What is alpha?"})
        assert response.status_code == 200, response.text
    clear_dependency_caches()
    assert asked == ([] if busy else ["followups"])
    assert ("What comes after alpha?" in response.text) is not busy


def test_a_scope_is_checked_without_listing_the_whole_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    clear_dependency_caches()
    settings = make_settings()
    qdrant = QdrantClient(":memory:")
    app = hermetic_app(settings, qdrant)
    with TestClient(app) as client:
        upload_and_wait(client, "a.txt", b"Intro\nAlpha is first.")
        repository = VectorRepository(qdrant)

        def no_listing(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the whole collection was read")

        monkeypatch.setattr(VectorRepository, "filename_metadata", no_listing)
        assert repository.holds_any(settings, ["a.txt", "typo.txt"])
        assert not repository.holds_any(settings, ["typo.txt"])
        from api.pipeline_core import PipelineCore

        pipeline = PipelineCore.__new__(PipelineCore)
        pipeline._settings = settings  # noqa: SLF001
        pipeline._repository = repository  # noqa: SLF001
        assert pipeline.scope_matches_nothing(["typo.txt"], None)
        assert not pipeline.scope_matches_nothing(["a.txt"], None)
    clear_dependency_caches()

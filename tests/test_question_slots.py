"""Question slots: which requests need one, and which are served without."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.settings import AppSettings


def test_a_blank_question_is_a_400_before_a_slot_on_both_routes() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import get_question_slots
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    class _NoSlots:
        def try_acquire(self, kind: str = "question") -> None:
            raise AssertionError("a slot was taken for a blank question")

    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    app.dependency_overrides[get_question_slots] = lambda: _NoSlots()
    with TestClient(app) as client:
        for path in ("/questions", "/questions/stream"):
            response = client.post(path, json={"question": "  \n "})
            assert response.status_code == 400
            assert "Query text is required" in response.json()["detail"]


def test_a_missing_key_for_the_default_provider_is_a_503_before_any_search() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches, get_embedding_provider
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    class _NoEmbedding:
        def embed_query(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("searched before the provider was checked")

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"embedding used: {name}")

    clear_dependency_caches()
    app = hermetic_app(
        route_settings(llm_provider="openai", openai_api_key=None), QdrantClient(":memory:")
    )
    app.dependency_overrides[get_embedding_provider] = lambda: _NoEmbedding()
    with TestClient(app) as client:
        for path in ("/questions", "/questions/stream"):
            response = client.post(path, json={"question": "alpha?"})
            assert response.status_code == 503, path
            assert "OPENAI_API_KEY" in response.json()["detail"]
        # A per-request provider the server can't use is still the request's fault.
        bad = client.post("/questions", json={"question": "alpha?", "llm_provider": "anthropic"})
        assert bad.status_code == 400
    clear_dependency_caches()


def test_a_cached_answer_is_served_when_every_question_slot_is_busy() -> None:
    from fastapi.testclient import TestClient

    from api.admission import QuestionSlots
    from api.dependencies import clear_dependency_caches, get_question_slots
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    slots = QuestionSlots(1)
    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    app.dependency_overrides[get_question_slots] = lambda: slots
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        assert client.post("/questions", json={"question": "alpha?"}).status_code == 200
        held = slots.try_acquire()
        assert held is not None
        try:
            again = client.post("/questions", json={"question": "alpha?"})
            assert again.status_code == 200 and again.json()["cached"] is True
            streamed = client.post("/questions/stream", json={"question": "alpha?"})
            assert streamed.status_code == 200 and '"cached": true' in streamed.text
            # Nothing stored for this one: the server is still full.
            assert client.post("/questions", json={"question": "beta?"}).status_code == 429
            regenerate = client.post("/questions", json={"question": "alpha?", "use_cache": False})
            assert regenerate.status_code == 429
        finally:
            held()
    clear_dependency_caches()


def test_a_full_server_lets_a_request_wait_for_an_identical_run_without_a_slot() -> None:
    import threading

    from api.admission import QuestionSlots
    from api.answer_cache import AnswerCache, CachedAnswer
    from api.routes.questions import question_slot_unless_cached
    from api.run_coordination import NoSlotForRun, drain, follow_only

    slots = QuestionSlots(1)
    held = slots.try_acquire()
    assert held is not None
    event = threading.Event()
    admitted = question_slot_unless_cached(slots, lambda: None, lambda: event)
    assert admitted.follow is event and admitted.cached is None
    admitted.release()  # releases nothing
    assert slots.try_acquire() is None

    cache = AnswerCache(max_entries=4, ttl_seconds=60)
    key = ("k",)
    answer = CachedAnswer.__new__(CachedAnswer)
    event.set()
    cache.put(key, answer)
    assert drain(follow_only(cache, key, event, None)) is answer
    # The run it waited for left no answer: a 429, never a slotless run.
    with pytest.raises(NoSlotForRun):
        drain(follow_only(cache, ("other",), event, None))
    held()


def test_identical_questions_sent_together_on_one_slot_all_get_the_one_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from fastapi.testclient import TestClient

    import api.routes.questions as question_routes
    from api.admission import QuestionSlots
    from api.dependencies import clear_dependency_caches, get_generator, get_question_slots
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    # No settling wait: the claim at admission alone must make them followers.
    monkeypatch.setattr(question_routes, "IDENTICAL_RUN_SETTLE_SECONDS", 0.0)

    class _Slow:
        calls = 0

        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            type(self).calls += 1
            time.sleep(0.5)
            return "Alpha is documented [1]."

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield self.complete(messages, settings)

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    slots = QuestionSlots(1)
    app.dependency_overrides[get_question_slots] = lambda: slots
    app.dependency_overrides[get_generator] = lambda: _Slow()
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        codes: list[int] = []

        def ask() -> None:
            codes.append(client.post("/questions", json={"question": "alpha?"}).status_code)

        threads = [threading.Thread(target=ask) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(codes) == [200, 200, 200, 200]
        assert _Slow.calls == 1
        # Nothing left claimed: the same question again is a cache hit.
        assert client.post("/questions", json={"question": "alpha?"}).json()["cached"] is True
    clear_dependency_caches()

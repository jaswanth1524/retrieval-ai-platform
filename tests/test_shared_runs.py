"""Identical questions sharing one run: when its leader fails, and the slots its followers take."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi import HTTPException

from api.admission import QuestionSlots
from api.dependencies import clear_dependency_caches
from api.settings import AppSettings
from tests.routes_http.support import upload_and_wait


def test_followers_of_a_leader_that_failed_run_the_question_instead_of_a_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    import api.routes.questions as question_routes
    from api.dependencies import clear_dependency_caches, get_generator, get_question_slots
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    monkeypatch.setattr(question_routes, "IDENTICAL_RUN_SETTLE_SECONDS", 0.0)

    class _FailsFirst:
        calls = 0
        lock = threading.Lock()

        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            with type(self).lock:
                type(self).calls += 1
                first = type(self).calls == 1
            time.sleep(0.5)
            if first:
                raise RuntimeError("provider fell over")
            return "Alpha is documented [1]."

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield self.complete(messages, settings)

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    slots = QuestionSlots(1)
    app.dependency_overrides[get_question_slots] = lambda: slots
    app.dependency_overrides[get_generator] = lambda: _FailsFirst()
    with TestClient(app, raise_server_exceptions=False) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        codes: list[int] = []

        def ask() -> None:
            codes.append(client.post("/questions", json={"question": "alpha?"}).status_code)

        threads = [threading.Thread(target=ask) for _ in range(4)]
        for thread in threads:
            thread.start()
            time.sleep(0.05)  # the first leads
        for thread in threads:
            thread.join()
        assert 429 not in codes
        assert codes.count(200) == 3
        # One retry run, not one per follower.
        assert _FailsFirst.calls == 2
    clear_dependency_caches()


def test_requests_waiting_on_an_identical_run_are_capped() -> None:
    from api.admission import FOLLOWERS_PER_SLOT
    from api.routes.questions import question_slot_unless_cached

    slots = QuestionSlots(1)
    held = slots.try_acquire()
    assert held is not None
    event = threading.Event()
    admitted = [
        question_slot_unless_cached(slots, lambda: None, lambda: event)
        for _ in range(FOLLOWERS_PER_SLOT)
    ]
    assert all(a.follow is event for a in admitted)
    with pytest.raises(HTTPException) as refused:
        question_slot_unless_cached(slots, lambda: None, lambda: event)
    assert refused.value.status_code == 429
    admitted[0].release()
    admitted[0].release()  # idempotent
    assert question_slot_unless_cached(slots, lambda: None, lambda: event).follow is event
    held()


def test_a_follower_releases_a_slot_it_took_late() -> None:
    from api.routes.questions import question_slot_unless_cached

    slots = QuestionSlots(1)
    held = slots.try_acquire()
    assert held is not None
    event = threading.Event()
    admitted = question_slot_unless_cached(slots, lambda: None, lambda: event)
    assert admitted.take_slot is not None and not admitted.take_slot()
    held()
    assert admitted.take_slot()
    assert slots.try_acquire() is None
    admitted.release()
    again = slots.try_acquire()
    assert again is not None
    again()


def test_a_full_server_doesnt_wait_for_a_run_a_question_cant_join() -> None:
    from api.routes.questions import question_slot_unless_cached

    slots = QuestionSlots(1)
    held = slots.try_acquire()
    assert held is not None
    began = time.monotonic()
    with pytest.raises(HTTPException) as refused:
        question_slot_unless_cached(slots, lambda: None, None)
    assert refused.value.status_code == 429
    assert time.monotonic() - began < 0.5
    held()


def test_a_run_claimed_after_its_answer_was_stored_replays_it_and_frees_the_slot() -> None:
    from api.answer_cache import CachedAnswer
    from api.routes.questions import question_slot_unless_cached

    slots = QuestionSlots(1)
    answer = CachedAnswer.__new__(CachedAnswer)
    finished: list[bool] = []
    event = threading.Event()
    admitted = question_slot_unless_cached(
        slots,
        lambda: answer,
        lambda: None,
        lambda: (event, True, lambda: finished.append(True)),
    )
    assert admitted.cached is answer and finished == [True]
    free = slots.try_acquire()
    assert free is not None
    free()


def test_a_failing_claim_frees_the_slot() -> None:
    from api.routes.questions import question_slot_unless_cached

    slots = QuestionSlots(1)

    def claim() -> Any:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        question_slot_unless_cached(slots, lambda: None, lambda: None, claim)
    free = slots.try_acquire()
    assert free is not None
    free()


def test_followers_of_a_failed_leader_take_one_slot_between_them() -> None:
    import threading

    from api.answer_cache import AnswerCache, CachedAnswer
    from api.run_coordination import drain, follow_only

    cache = AnswerCache(16, 600)
    key = ("q", ())
    first, leading = cache.inflight.claim(key)
    assert leading
    taken: list[int] = []
    lock = threading.Lock()

    def take_slot() -> bool:
        with lock:
            taken.append(1)
        return True

    results: list[Any] = []

    def follow() -> None:
        results.append(drain(follow_only(cache, key, first, None, take_slot)))

    threads = [threading.Thread(target=follow) for _ in range(4)]
    for thread in threads:
        thread.start()
    cache.inflight.finish(key, first)  # the leader failed: no answer stored
    # Whoever leads now answers; the others follow it, without a slot of their own.
    for _ in range(100):
        new = cache.inflight.running(key)
        if new is not None and new is not first:
            break
        threading.Event().wait(0.02)
    assert new is not None
    threading.Event().wait(0.3)
    answer = CachedAnswer.from_done({"answer": "Alpha [1].", "sources": [], "trace_id": None})
    led = next(r for r in results if isinstance(r, threading.Event))
    cache.put(key, answer)
    cache.inflight.finish(key, led)
    for thread in threads:
        thread.join(5)
    assert len(taken) == 1
    assert sum(isinstance(r, threading.Event) for r in results) == 1
    assert sum(isinstance(r, CachedAnswer) for r in results) == 3


def test_followers_fail_with_a_failure_asking_again_would_repeat() -> None:
    import threading

    import pytest

    from api.answer_cache import AnswerCache
    from api.llm import GenerationError
    from api.run_coordination import drain, follow_only, lead_or_join

    cache = AnswerCache(16, 600)
    key = ("q", ())
    event, _ = cache.inflight.claim(key)
    bad_key = GenerationError(
        "Generation provider request failed: credentials.", worth_retrying=False
    )
    cache.inflight.finish(key, event, bad_key)
    with pytest.raises(GenerationError, match="credentials") as raised:
        drain(follow_only(cache, key, event, None, lambda: True))
    assert raised.value is not bad_key  # a copy: the leader's is still on its way up

    # A failure worth retrying (a rate limit, a blip): the follower leads it again.
    event, _ = cache.inflight.claim(key)
    cache.inflight.finish(key, event, GenerationError("rate limited", worth_retrying=True))
    led = drain(follow_only(cache, key, event, None, lambda: True))
    assert isinstance(led, threading.Event)
    cache.inflight.finish(key, led)

    # The sync path's join (lead_or_join) shares it too.
    event, _ = cache.inflight.claim(key)
    joiner_error: list[BaseException] = []

    def join() -> None:
        try:
            drain(lead_or_join(cache, key, None))
        except GenerationError as exc:
            joiner_error.append(exc)

    joiner = threading.Thread(target=join)
    joiner.start()
    threading.Event().wait(0.1)
    cache.inflight.finish(key, event, bad_key)
    joiner.join(5)
    assert joiner_error and "credentials" in str(joiner_error[0])


def test_identical_questions_against_a_rejecting_provider_call_it_once(
    monkeypatch: Any,
) -> None:
    import threading
    import time

    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    import api.routes.questions as question_routes
    from api.admission import QuestionSlots
    from api.dependencies import get_generator, get_question_slots
    from api.llm import GenerationError
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    monkeypatch.setattr(question_routes, "IDENTICAL_RUN_SETTLE_SECONDS", 0.0)

    class _Rejects:
        calls = 0
        lock = threading.Lock()

        def complete(self, messages: Sequence[Any], settings: Any) -> str:
            with type(self).lock:
                type(self).calls += 1
            time.sleep(0.5)
            raise GenerationError(
                "Generation provider request failed: credentials.", worth_retrying=False
            )

        def stream(self, messages: Sequence[Any], settings: Any) -> Any:
            yield self.complete(messages, settings)

    clear_dependency_caches()
    app = hermetic_app(
        route_settings(followups_enabled=False, citation_retry_enabled=False),
        QdrantClient(":memory:"),
    )
    slots = QuestionSlots(1)
    app.dependency_overrides[get_question_slots] = lambda: slots
    app.dependency_overrides[get_generator] = lambda: _Rejects()
    with TestClient(app, raise_server_exceptions=False) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        codes: list[int] = []

        def ask() -> None:
            codes.append(client.post("/questions", json={"question": "alpha?"}).status_code)

        threads = [threading.Thread(target=ask) for _ in range(4)]
        for thread in threads:
            thread.start()
            time.sleep(0.05)
        for thread in threads:
            thread.join()
        assert sorted(codes) == [502] * 4
        assert _Rejects.calls == 1
        assert slots.try_acquire() is not None
    clear_dependency_caches()

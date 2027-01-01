"""POST /search with a conversation: a client that leaves while its follow-up is being
rewritten isn't searched for, and gives its place back."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.admission import QuestionSlots
from api.dependencies import clear_dependency_caches, get_generator, get_question_slots
from api.llm import ChatMessage, GenerationSlot
from api.pipeline import RagPipeline
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_pipeline import make_settings as pipeline_settings

BODY = {
    "query": "And for contractors?",
    "history": [
        {"role": "user", "content": "How much annual leave do staff get?"},
        {"role": "assistant", "content": "Staff get 28 days [1]."},
    ],
}


class _Model:
    def __init__(self) -> None:
        self.calls = 0
        self.asked, self.go_on = threading.Event(), threading.Event()

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls += 1
        self.asked.set()
        assert self.go_on.wait(10)
        return "How much annual leave do contractors get?"


async def _post(app: Any, leaves: threading.Event) -> int:
    """The status of the search, whose client leaves once ``leaves`` is set."""

    sent: list[Any] = [{"type": "http.request", "body": json.dumps(BODY).encode()}]
    status: list[int] = []

    async def receive() -> Any:
        if sent:
            return sent.pop()
        while not leaves.is_set():
            await asyncio.sleep(0.02)
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])

    headers = [(b"host", b"testserver"), (b"content-type", b"application/json")]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/search",
        "raw_path": b"/search",
        "query_string": b"",
        "headers": headers,
        "client": ("testclient", 1),
        "server": ("testserver", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), 15)
    return status[0]


@pytest.mark.parametrize("model_is_busy", [True, False], ids=["waiting", "rewriting"])
def test_a_client_that_leaves_is_not_searched_for(
    model_is_busy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    settings = make_settings(
        llm_provider="ollama", ollama_max_parallel=1, conversation_condense_enabled=True
    )
    app = hermetic_app(settings, QdrantClient(":memory:"))
    model = _Model()
    slots = QuestionSlots(1)
    app.dependency_overrides[get_generator] = lambda: model
    app.dependency_overrides[get_question_slots] = lambda: slots
    searched: list[str] = []
    monkeypatch.setattr(RagPipeline, "retrieve", lambda *a, **k: searched.append("searched"))

    leaves = threading.Event()
    other = GenerationSlot(settings)

    def visit() -> None:
        if model_is_busy:
            leaves.set()
            return
        assert model.asked.wait(10)
        leaves.set()
        threading.Event().wait(0.8)  # the watcher looks every half second
        model.go_on.set()

    if model_is_busy:
        # Another question has the one place at the model for as long as this takes.
        holder = threading.Thread(target=other.try_acquire)
        holder.start()
        holder.join()
    visitor = threading.Thread(target=visit)
    visitor.start()
    try:
        assert asyncio.run(_post(app, leaves)) == 499
    finally:
        model.go_on.set()
        visitor.join()
        if model_is_busy:
            other._semaphore.release()  # type: ignore[union-attr]
    assert searched == []
    assert model.calls == (0 if model_is_busy else 1)
    assert slots.try_acquire()  # its place among the questions is free
    clear_dependency_caches()


def test_the_qdrant_client_takes_its_timeout_only_when_set(monkeypatch: Any) -> None:
    from api import qdrant_schema

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(qdrant_schema, "QdrantClient", lambda **kw: seen.append(kw))
    qdrant_schema.make_qdrant_client(pipeline_settings())
    qdrant_schema.make_qdrant_client(pipeline_settings(qdrant_timeout_seconds=30))
    assert seen[0]["timeout"] is None
    assert seen[1]["timeout"] == 30

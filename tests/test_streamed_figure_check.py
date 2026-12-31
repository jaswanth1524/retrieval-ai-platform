"""The figure check of a streamed answer reads the question as /questions does: a year
only a follow-up's rewrite names is the reader's, not a figure the answer made up."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.llm import ChatMessage, reset_finish_reason
from api.settings import AppSettings
from tests.routes_http.support import (
    hermetic_app,
    make_settings,
    parse_sse_events,
    upload_and_wait,
)

ASKED = {
    "question": "And for contractors?",
    "history": [
        {"role": "user", "content": "How much annual leave do staff get in 2031?"},
        {"role": "assistant", "content": "Staff get 28 days [1]."},
    ],
    "use_cache": False,
}
REWRITE = "How much annual leave do contractors get in 2031?"


class _Model:
    """Rewrites the follow-up, then says ``parts``, each but the last cut off."""

    def __init__(self, *parts: str) -> None:
        self.parts = list(parts)

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        return REWRITE

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        yield self.parts.pop(0)
        reset_finish_reason("length" if self.parts else "stop")


def _done(text: str) -> dict[str, Any]:
    return next(event for event in parse_sse_events(text) if event["type"] == "done")


def test_a_year_from_the_rewritten_question_is_not_flagged() -> None:
    clear_dependency_caches()
    model = _Model("Contractors get 12 days of annual", " leave in 2031 [1].")
    app = hermetic_app(
        make_settings(citation_retry_enabled=False, followups_enabled=False, chunk_size_tokens=64),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: model
    passage = b"Contractors get 12 days of annual leave a year."
    with TestClient(app) as client:
        assert upload_and_wait(client, "leave.txt", passage)["state"] == "done"
        cut = _done(client.post("/questions/stream", json=ASKED).text)
        assert cut["retrieval_query"] == REWRITE
        body = {"trace_id": cut["trace_id"]}
        whole = _done(client.post("/questions/continue", json=body).text)
        assert whole["answer"] == "Contractors get 12 days of annual leave in 2031 [1]."
        assert whole.get("unsupported_numbers", 0) == 0

        model.parts = ["Contractors get 12 days of annual leave in 2031 [1]."]
        streamed = _done(client.post("/questions/stream", json=ASKED).text)
        assert streamed.get("unsupported_numbers", 0) == 0
        # A year nobody named still is.
        model.parts = ["Contractors get 12 days of annual leave in 2032 [1]."]
        wrong = _done(client.post("/questions/stream", json=ASKED).text)
        assert wrong["unsupported_numbers"] == 1

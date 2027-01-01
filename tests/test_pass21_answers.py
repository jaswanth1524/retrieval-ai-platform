"""Pass 21: answer-path fixes."""

from __future__ import annotations


def test_a_streamed_no_context_answer_reports_weak_matches_like_the_sync_route() -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from tests.helpers.answers import sse_events
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    app = hermetic_app(route_settings(rerank_min_score=0.99), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        events = sse_events(client.post("/questions/stream", json={"question": "zzz?"}).text)
        done = next(e for e in events if e["type"] == "done")
        sync = client.post("/questions", json={"question": "zzz?", "use_cache": False}).json()
        assert done["answer_status"] == sync["answer_status"]
        assert "weak_matches" in done and done["weak_matches"] == sync["weak_matches"]
    clear_dependency_caches()

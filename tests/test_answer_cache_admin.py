"""The answer cache's own routes: what it holds, for whom, and clearing it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.helpers.servers import ask_question, settings_client
from tests.routes_http.support import upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(trace_leg_ranks=True, answer_cache_size=16, workspaces_enabled=True)


def test_the_answer_cache_lists_and_clears_this_workspace(client: TestClient) -> None:
    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta")["state"] == "done"
    ask_question(client, "What is alpha?")
    ask_question(client, "What is beta?")

    listing = client.get("/answer-cache").json()
    assert listing["enabled"] is True and listing["max_entries"] == 16
    assert sorted(entry["question"] for entry in listing["entries"]) == [
        "what is alpha?",
        "what is beta?",
    ]
    assert client.delete("/answer-cache").json() == {"removed": 2}
    assert client.get("/answer-cache").json()["entries"] == []
    assert ask_question(client, "What is alpha?")["cached"] is False


def test_the_answer_cache_view_says_when_it_is_off() -> None:
    for client in settings_client(answer_cache_size=0):
        assert client.get("/answer-cache").json()["enabled"] is False
        assert client.delete("/answer-cache").json() == {"removed": 0}


def test_a_workspace_limited_key_sees_only_its_workspaces_cache_counts() -> None:
    from api.answer_cache import AnswerCache, InflightRuns

    runs = InflightRuns()
    # A question's key holds its collection at index 5.
    runs.claim(("q", (), (), None, None, "docs__legal"))
    runs.claim(("q", (), (), None, None, "docs__hr"))
    assert runs.count_for("docs__legal") == 1
    cache = AnswerCache(10, 60.0)
    assert cache.count_for("docs__legal") == 0

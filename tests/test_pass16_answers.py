"""Pass 16 answer-path fixes: summaries of a page range counted and read through the
index's filter, error traces that keep what was found, and the rest."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as client:
        yield client
    clear_dependency_caches()


def test_an_answer_says_which_bar_it_was_given_under(client: TestClient) -> None:
    import json

    assert upload_and_wait(client, "a.txt", b"Intro\nalpha beta gamma")["state"] == "done"
    bar = client.get("/config").json()["rerank_min_score"]

    sync = client.post("/questions", json={"question": "alpha", "use_cache": False}).json()
    assert sync["rerank_min_score"] == bar
    with client.stream("POST", "/questions/stream", json={"question": "alpha"}) as response:
        frames = [
            json.loads(line[len("data:") :])
            for line in response.iter_lines()
            if line.startswith("data:")
        ]
    (done,) = [frame for frame in frames if frame["type"] == "done"]
    assert done["rerank_min_score"] == bar

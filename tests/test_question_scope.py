"""A question's scope: what is said when it names nothing indexed, and how that is checked."""

from __future__ import annotations

from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.repository import VectorRepository
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


def test_a_scope_that_names_nothing_indexed_says_so_and_a_follow_up_says_what_it_searched() -> None:
    import json

    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    with TestClient(hermetic_app(route_settings(), QdrantClient(":memory:"))) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        for body in ({"filenames": ["guid.txt"]}, {"tags": ["nothing-has-this"]}):
            sync = client.post("/questions", json={"question": "alpha?", **body}).json()
            assert sync["answer_status"] == "empty_scope", body
            streamed = client.post("/questions/stream", json={"question": "alpha?", **body})
            done = [
                json.loads(line[6:])
                for line in streamed.text.splitlines()
                if line.startswith("data: ") and '"done"' in line
            ][0]
            assert done["answer_status"] == "empty_scope", body
        # A named document that is indexed is a scope like any other.
        plain = client.post("/questions", json={"question": "alpha?", "filenames": ["guide.txt"]})
        assert plain.json()["answer_status"] != "empty_scope"
        follow = client.post(
            "/questions",
            json={
                "question": "and beta?",
                "history": [
                    {"role": "user", "content": "alpha?"},
                    {"role": "assistant", "content": "Alpha is documented [1]."},
                ],
            },
        ).json()
        assert "retrieval_query" in follow
    clear_dependency_caches()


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

"""Pass 28: an answer across workspaces — passages from each, citations naming their
workspace, never cached, its trace only for keys allowed every workspace, and no
Continue or rerun."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.dependencies import get_generator
from api.keys import key_table
from tests.routes_http.support import keyed_client, upload_and_wait
from tests.test_pass21_features import _Says

FULL = {"X-API-Key": "shared"}
ALL = {"X-API-Key": "all-key-1"}
HOME_ONLY = {"X-API-Key": "home-key-2"}
DOC = b"Intro\nStaff get annual leave of twenty-eight days."


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("all", "all-key-1", "full", ["*"])
        + key_table("home", "home-key-2", "full", ["default"])
    )
    with keyed_client(
        "shared",
        {get_generator: lambda: _Says("Staff get twenty-eight days [1] and the same [2].")},
        api_keys_file=str(keys),
        workspaces_enabled=True,
        trace_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
    ) as test_client:
        assert (
            test_client.post("/workspaces", json={"name": "legal"}, headers=FULL).status_code == 201
        )
        # The same file in both: the same chunk ids, told apart by workspace.
        upload_and_wait(test_client, "leave.txt", DOC, headers=FULL)
        upload_and_wait(test_client, "leave.txt", DOC, headers={**FULL, "X-Workspace": "legal"})
        yield test_client


def _stream_done(response: Any) -> dict[str, Any]:
    frames = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    return next(frame for frame in frames if frame.get("type") == "done")


def test_an_answer_spans_workspaces_with_citations_naming_each(client: TestClient) -> None:
    body = {"question": "How much annual leave?", "workspaces": ["default", "legal"]}
    answered = client.post("/questions", json=body, headers=ALL)
    assert answered.status_code == 200, answered.text
    sources = answered.json()["sources"]
    assert {(s["filename"], s["workspace"]) for s in sources} == {
        ("leave.txt", ""),
        ("leave.txt", "legal"),
    }
    assert answered.json()["cached"] is False
    # Asked again: answered again, never from the cache.
    assert client.post("/questions", json=body, headers=ALL).json()["cached"] is False
    streamed = _stream_done(client.post("/questions/stream", json=body, headers=ALL))
    assert {(s["filename"], s["workspace"]) for s in streamed["sources"]} == {
        ("leave.txt", ""),
        ("leave.txt", "legal"),
    }
    # Without it, as before: no workspace on a citation.
    plain = client.post("/questions", json={"question": "How much annual leave?"}, headers=ALL)
    assert all(s.get("workspace") is None for s in plain.json()["sources"])


def test_a_key_kept_out_of_one_workspace_can_neither_ask_nor_read_the_trace(
    client: TestClient,
) -> None:
    body = {"question": "How much annual leave?", "workspaces": ["default", "legal"]}
    assert client.post("/questions", json=body, headers=HOME_ONLY).status_code == 403
    trace_id = client.post("/questions", json=body, headers=ALL).json()["trace_id"]
    # Stored in the request's workspace (the default), which the home-only key can use,
    # yet it quotes the legal workspace's passages: not found for it.
    assert client.get(f"/traces/{trace_id}", headers=HOME_ONLY).status_code == 404
    listed = client.get("/traces", headers=HOME_ONLY).json()["traces"]
    assert trace_id not in {row["trace_id"] for row in listed}
    exported = client.get("/traces/export", headers=HOME_ONLY).text
    assert trace_id not in exported
    detail = client.get(f"/traces/{trace_id}", headers=ALL)
    assert detail.status_code == 200
    assert trace_id in {
        row["trace_id"] for row in client.get("/traces", headers=ALL).json()["traces"]
    }
    # Neither continued nor rerun: each would read one workspace.
    rerun = client.post(f"/traces/{trace_id}/rerun", json={}, headers=ALL)
    assert rerun.status_code == 409
    cont = client.post("/questions/continue", json={"trace_id": trace_id}, headers=ALL)
    assert cont.status_code == 409


def test_workspaces_are_refused_where_they_mean_nothing(client: TestClient) -> None:
    batch = {"questions": ["leave?"], "workspaces": ["legal"]}
    assert client.post("/questions/batch", json=batch, headers=ALL).status_code == 422
    missing = {"question": "leave?", "workspaces": ["nope"]}
    assert client.post("/questions", json=missing, headers=ALL).status_code == 404


def test_an_answer_across_workspaces_leaves_no_trace_of_the_others_in_ratings_or_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, make_settings

    clear_dependency_caches()
    settings = make_settings(
        workspaces_enabled=True,
        trace_enabled=True,
        feedback_enabled=True,
        feedback_store_path=str(tmp_path / "feedback.db"),
        query_log_enabled=True,
        query_log_path=str(tmp_path / "queries.db"),
        citation_retry_enabled=False,
        followups_enabled=False,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: _Says("Two years [1].")
    with TestClient(app) as test_client:
        assert test_client.post("/workspaces", json={"name": "legal"}).status_code == 201
        upload_and_wait(
            test_client,
            "nda.txt",
            b"Intro\nAn NDA lasts two years.",
            headers={"X-Workspace": "legal"},
        )
        body = {"question": "How long is an NDA?", "workspaces": ["default", "legal"]}
        answered = test_client.post("/questions", json=body).json()
        assert answered["sources"], answered
        rating = {
            "trace_id": answered["trace_id"],
            "question": "How long is an NDA?",
            "answer_excerpt": "Two years.",
            "rating": "up",
        }
        assert test_client.post("/feedback", json=rating).status_code == 409
        plain = {**rating, "trace_id": None}
        assert test_client.post("/feedback", json=plain).status_code == 201
        logged = test_client.get("/query-log").json()["queries"]
        assert logged and all(not row["filenames"] for row in logged)
    monkeypatch.undo()
    clear_dependency_caches()


def test_a_trace_spanning_only_the_default_is_kept_from_a_key_without_it(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("both", "both-key-1", "full", ["default", "legal"])
        + key_table("legal", "legal-key-2", "full", ["legal"])
    )
    both = {"X-API-Key": "both-key-1", "X-Workspace": "legal"}
    legal_only = {"X-API-Key": "legal-key-2", "X-Workspace": "legal"}
    with keyed_client(
        "shared",
        {get_generator: lambda: _Says("Twenty-eight days [1].")},
        api_keys_file=str(keys),
        workspaces_enabled=True,
        trace_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
    ) as test_client:
        assert (
            test_client.post("/workspaces", json={"name": "legal"}, headers=FULL).status_code == 201
        )
        upload_and_wait(test_client, "leave.txt", DOC, headers=FULL)
        # Asked in legal, searching the default workspace only: spans == [""].
        body = {"question": "How much annual leave?", "workspaces": ["default"]}
        trace_id = test_client.post("/questions", json=body, headers=both).json()["trace_id"]
        assert test_client.get(f"/traces/{trace_id}", headers=legal_only).status_code == 404
        listed = test_client.get("/traces", headers=legal_only).json()["traces"]
        assert trace_id not in {row["trace_id"] for row in listed}
        assert trace_id not in test_client.get("/traces/export", headers=legal_only).text
        assert test_client.get(f"/traces/{trace_id}", headers=both).status_code == 200

"""Settings of a workspace: what they change, and that they last."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.workspace_settings import WorkspaceSettingsStore
from tests.helpers.servers import ask_question, settings_client
from tests.routes_http.support import upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(trace_leg_ranks=True, answer_cache_size=16, workspaces_enabled=True)


def test_a_workspace_bar_applies_to_its_questions_only_and_empties_its_cache(
    client: TestClient,
) -> None:
    assert client.post("/workspaces", json={"name": "legal"}).status_code == 201
    ws = {"X-Workspace": "legal"}
    for headers in ({}, ws):
        assert (
            upload_and_wait(client, "guide.md", b"# Guide\nalpha beta", headers=headers)["state"]
            == "done"
        )
    client.post("/questions", json={"question": "What is alpha?"}, headers=ws)
    assert client.get("/answer-cache", headers=ws).json()["entries"]

    put = client.put(
        "/workspaces/legal/settings", json={"rerank_min_score": 1.0, "answer_format": "bullets"}
    )
    assert put.status_code == 200, put.text
    assert put.json()["effective"]["rerank_min_score"] == 1.0
    # The change emptied the workspace's cached answers (given under the old bar).
    assert client.get("/answer-cache", headers=ws).json()["entries"] == []

    legal = client.post("/questions", json={"question": "What is alpha?"}, headers=ws).json()
    default = ask_question(client, "What is alpha?")
    # Nothing clears a bar of 1.0 there: answered from the closest passages only.
    assert legal["weak_matches"] is True
    assert default["weak_matches"] is False and default["sources"]
    assert client.get("/workspaces/default/settings").json()["settings"] == {
        "rerank_min_score": None,
        "recency_boost_weight": None,
        "answer_language": None,
        "answer_format": None,
        "rerank_fallback_count": None,
        "rerank_relative_floor": None,
        "max_context_chunks": None,
        "followups_enabled": None,
    }

    assert (
        client.put("/workspaces/legal/settings", json={}).json()["settings"]["rerank_min_score"]
        is None
    )
    assert client.get("/workspaces/nope/settings").status_code == 404
    bad = client.put("/workspaces/legal/settings", json={"answer_language": "<script>"})
    assert bad.status_code == 422


def test_workspace_settings_survive_a_restart(tmp_path: Path) -> None:
    path = str(tmp_path / "settings.db")
    WorkspaceSettingsStore(path).put("legal", {"rerank_min_score": 0.3, "unknown": 1})
    reopened = WorkspaceSettingsStore(path)
    assert reopened.get("legal") == {"rerank_min_score": 0.3}
    assert reopened.delete_workspace("legal") == 1
    assert WorkspaceSettingsStore(path).get("legal") == {}


@pytest.fixture
def cached_client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


def test_a_workspace_can_refuse_weak_matches_and_answer_from_fewer_passages(
    cached_client: TestClient,
) -> None:
    body = b"# Guide\n" + b"\n\n".join(
        f"## Part {n}\nalpha beta gamma fact {n} {'word ' * 40}".encode() for n in range(6)
    )
    assert upload_and_wait(cached_client, "guide.md", body)["state"] == "done"
    saved = cached_client.put(
        "/workspaces/default/settings",
        json={"rerank_min_score": 1.0, "rerank_fallback_count": 0, "max_context_chunks": 1},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["effective"]["max_context_chunks"] == 1

    refused = ask_question(cached_client, "What is alpha?")
    # Nothing clears 1.0 and the fallback is off here: not answered from weak matches.
    assert refused["weak_matches"] is False and refused["answer_status"] == "no_context"
    cached_client.put("/workspaces/default/settings", json={"max_context_chunks": 1})
    answered = ask_question(cached_client, "What is alpha?")
    trace = cached_client.get(f"/traces/{answered['trace_id']}").json()
    assert trace["config"]["max_context_chunks"] == 1
    refused = cached_client.put("/workspaces/default/settings", json={"max_context_chunks": 0})
    assert refused.status_code == 422


def test_workspace_settings_update_merges_in_one_step() -> None:
    from api.workspace_settings import WorkspaceSettingsStore

    store = WorkspaceSettingsStore()
    store.put("w", {"answer_language": "fr"})
    merged = {"answer_language": "fr", "rerank_min_score": 0.3}
    assert store.update("w", rerank_min_score=0.3) == merged
    assert store.get("w") == merged


def test_settings_that_could_not_be_saved_do_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WorkspaceSettingsStore(str(tmp_path / "settings.sqlite"))
    store.put("legal", {"rerank_min_score": 0.3})

    def full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_connect", full)
    for values in ({"rerank_min_score": 0.9}, {}):
        with pytest.raises(OSError, match="disk full"):
            store.put("legal", values)
        assert store.get("legal") == {"rerank_min_score": 0.3}

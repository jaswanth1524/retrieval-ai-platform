"""Pass 15 tuning tools: a trace re-run under other ranking settings, relevance settings
per workspace, the answer cache's view and clear, and each candidate's leg ranks."""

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


def test_a_running_server_is_scored_through_its_search(client: TestClient, tmp_path: Path) -> None:
    from cli.client import DocragClient
    from eval.harness import RetrievalExample, main, run_retrieval_eval, server_ranker

    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    example = RetrievalExample(
        question="What is alpha?",
        relevant_filenames=frozenset({"guide.md"}),
        relevant_chunk_ids=frozenset(),
        reference=None,
    )

    result = run_retrieval_eval(
        [example],
        None,
        (1, 3),
        ranker=server_ranker(docrag, 3),
        fingerprint={"server": "http://testserver", "arm": "reranked"},
    )

    assert result["aggregate"]["filename"]["hit@1"] == 1.0
    assert result["fingerprint"]["server"] == "http://testserver"
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "q", "relevant_filenames": ["guide.md"]}\n')
    code = main(["retrieval", str(dataset), "--server", "http://x", "--baseline", str(dataset)])
    assert code == 2

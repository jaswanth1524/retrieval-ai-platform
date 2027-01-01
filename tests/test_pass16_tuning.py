"""Pass 16 tuning fixes: a re-run repeats the question as it was asked, the query log
keeps a question's scope and kind, and the cache keys carry every setting a workspace
can change."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_query_log_store
from api.query_log import LoggedQuery, QueryLogStore
from tests.helpers.servers import ask_question, settings_client
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


@pytest.fixture
def logged(tmp_path: Path) -> Iterator[tuple[TestClient, QueryLogStore]]:
    clear_dependency_caches()
    store = QueryLogStore(str(tmp_path / "log.db"), max_rows=100)
    app = hermetic_app(make_settings(answer_cache_size=16), QdrantClient(":memory:"))
    app.dependency_overrides[get_query_log_store] = lambda: store
    with TestClient(app) as client:
        yield client, store
    clear_dependency_caches()


def test_a_scoped_miss_is_logged_as_a_question_and_rechecked_in_its_scope(
    logged: tuple[TestClient, QueryLogStore],
) -> None:
    client, store = logged
    assert upload_and_wait(client, "a.txt", b"Intro\nalpha beta gamma")["state"] == "done"
    assert upload_and_wait(client, "b.txt", b"Intro\nunrelated words here")["state"] == "done"
    # Nothing on page 99: no candidates at all, still a question, logged with its scope.
    ask_question(client, "What is alpha?", filenames=["a.txt"], page_min=99)
    (row,) = store.recent("", limit=10)
    assert row.kind == "question" and row.status == "insufficient_context"
    assert row.scope == {"filenames": ["a.txt"], "narrowing": {"page_min": 99}}

    # Asked over b.txt only and declined there; a whole-workspace search would find
    # a.txt on top and call it covered.
    store.add(
        LoggedQuery(
            2e9,
            "",
            "What is alpha?",
            "insufficient_context",
            0.99,
            "sync",
            None,
            top_filename="b.txt",
            scope={"filenames": ["b.txt"]},
        )
    )
    rechecked = client.post("/query-log/recheck").json()
    assert rechecked["checked"] == 2 and rechecked["covered_now"] == 0
    assert {item["top_filename"] for item in rechecked["items"]} == {"b.txt", None}


def test_a_cached_answer_is_logged_each_time_it_is_served(
    logged: tuple[TestClient, QueryLogStore],
) -> None:
    client, store = logged
    assert upload_and_wait(client, "a.txt", b"Intro\nalpha beta gamma")["state"] == "done"
    first = ask_question(client, "What is alpha?")
    again = ask_question(client, "What is alpha?")
    assert again["cached"] is True
    rows = store.recent("", limit=10)
    assert [row.cached for row in rows] == [True, False]
    assert rows[0].trace_id == first["trace_id"] and rows[0].question == "What is alpha?"

    summary = {"mode": "summarize", "filenames": ["a.txt"]}
    for _ in range(2):
        assert client.post("/questions/summary", json=summary).status_code == 200
    latest = store.recent("", limit=1)[0]
    assert latest.kind == "summary" and latest.cached


def test_a_workspace_can_refuse_weak_matches_and_answer_from_fewer_passages(
    client: TestClient,
) -> None:
    body = b"# Guide\n" + b"\n\n".join(
        f"## Part {n}\nalpha beta gamma fact {n} {'word ' * 40}".encode() for n in range(6)
    )
    assert upload_and_wait(client, "guide.md", body)["state"] == "done"
    saved = client.put(
        "/workspaces/default/settings",
        json={"rerank_min_score": 1.0, "rerank_fallback_count": 0, "max_context_chunks": 1},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["effective"]["max_context_chunks"] == 1

    refused = ask_question(client, "What is alpha?")
    # Nothing clears 1.0 and the fallback is off here: not answered from weak matches.
    assert refused["weak_matches"] is False and refused["answer_status"] == "no_context"
    client.put("/workspaces/default/settings", json={"max_context_chunks": 1})
    answered = ask_question(client, "What is alpha?")
    trace = client.get(f"/traces/{answered['trace_id']}").json()
    assert trace["config"]["max_context_chunks"] == 1
    refused = client.put("/workspaces/default/settings", json={"max_context_chunks": 0})
    assert refused.status_code == 422


def test_a_server_run_records_what_the_server_reports(client: TestClient) -> None:
    from cli.client import DocragClient
    from eval.harness import server_fingerprint
    from eval.metrics import baseline_shape_problems

    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    fingerprint = server_fingerprint(docrag, "http://testserver")
    config = client.get("/config").json()
    assert fingerprint["reranker_model"] == config["reranker_model"]
    assert fingerprint["rerank_min_score"] == config["rerank_min_score"]
    assert fingerprint["server_version"] == client.get("/health").json()["version"]
    assert fingerprint["workspace"] == "default"

    run = {
        "k_values": [1],
        "question_count": 1,
        "fingerprint": fingerprint,
        "aggregate": {"filename": {"hit@1": 1.0}},
    }
    # Another host, same settings: comparable; another bar: not.
    elsewhere = {**run, "fingerprint": {**fingerprint, "server": "http://other"}}
    assert baseline_shape_problems(run, elsewhere) == []
    stricter = {**run, "fingerprint": {**fingerprint, "rerank_min_score": 0.5}}
    assert baseline_shape_problems(run, stricter)

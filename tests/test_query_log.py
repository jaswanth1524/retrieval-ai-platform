"""The opt-in query log (QUERY_LOG_ENABLED) and GET /query-log."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_query_log_store
from api.query_log import LoggedQuery, QueryLogStore, logged_query
from tests.helpers.servers import ask_question
from tests.helpers.traces import query_trace, trace_candidate, trace_config
from tests.routes_http.support import hermetic_app, keyed_client, make_settings, upload_and_wait

FULL = {"X-API-Key": "full-key"}
READ = {"X-API-Key": "read-key"}


def _row(question: str, status: str = "ok", workspace: str = "", at: float = 1.0) -> LoggedQuery:
    return LoggedQuery(at, workspace, question, status, 0.5, "sync", None)


def test_the_store_keeps_rows_per_workspace_newest_first_and_trims(tmp_path: Path) -> None:
    store = QueryLogStore(str(tmp_path / "log.db"), max_rows=3)
    for n in range(1, 5):
        store.add(_row(f"q{n}", at=float(n)))
    store.add(_row("elsewhere", workspace="legal", at=9.0))
    store.add(_row("not covered", status="insufficient_context", at=10.0))

    questions = [row.question for row in store.recent("", limit=10)]
    assert questions[0] == "not covered"
    assert "elsewhere" not in questions
    assert [row.question for row in store.recent("", limit=10, uncovered=True)] == ["not covered"]
    # Trimmed to the cap now and then (every 100 inserts, the first included).
    many = QueryLogStore(str(tmp_path / "many.db"), max_rows=5)
    for n in range(102):
        many.add(_row(f"q{n}", at=float(n)))
    assert len(many.recent("", limit=500)) <= 5 + 100


def test_questions_are_logged_and_listed_with_the_full_key_only(tmp_path: Path) -> None:
    store = QueryLogStore(str(tmp_path / "log.db"), max_rows=100)
    with keyed_client(
        "full-key",
        api_read_key="read-key",
        extra_overrides={get_query_log_store: lambda: store},
        trace_enabled=False,  # logged even with the trace buffer off
    ) as client:
        assert (
            upload_and_wait(client, "g.txt", b"Intro\nalpha beta", headers=FULL)["state"] == "done"
        )
        assert (
            client.post("/questions", json={"question": "alpha"}, headers=READ).status_code == 200
        )

        listed = client.get("/query-log", headers=FULL)
        assert listed.status_code == 200
        (entry,) = listed.json()["queries"]
        assert entry["question"] == "alpha" and entry["status"] == "ok"
        assert entry["top_score"] is not None
        assert client.get("/query-log", headers=READ).status_code == 403
        assert client.get("/query-log?uncovered=true", headers=FULL).json()["queries"] == []


def test_the_route_is_404_when_the_log_is_off() -> None:
    with keyed_client("full-key", extra_overrides={get_query_log_store: lambda: None}) as client:
        assert client.get("/query-log", headers=FULL).status_code == 404


def test_a_deleted_workspaces_questions_are_removed(tmp_path: Path) -> None:
    store = QueryLogStore(str(tmp_path / "log.db"), max_rows=100)
    store.add(_row("legal one", workspace="legal"))
    store.add(_row("default one"))

    assert store.delete_workspace("legal") == 1
    assert store.recent("legal", limit=10) == []
    assert [row.question for row in store.recent("", limit=10)] == ["default one"]


def test_rows_name_their_documents_and_filter_by_one(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "log.db"
    # A log from before documents were recorded: opened, it gains the column.
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE queries (created_at REAL NOT NULL, workspace TEXT NOT NULL "
            "DEFAULT '', question TEXT NOT NULL, status TEXT NOT NULL, top_score REAL, "
            "mode TEXT NOT NULL, trace_id TEXT)"
        )
        conn.execute("INSERT INTO queries VALUES (1, '', 'old', 'ok', 0.5, 'sync', NULL)")
    store = QueryLogStore(str(path), max_rows=100)
    store.add(LoggedQuery(2.0, "", "a?", "ok", 0.9, "sync", None, ("a.txt", "b.txt")))
    store.add(LoggedQuery(3.0, "", "aa?", "ok", 0.9, "sync", None, ("aa.txt",)))

    assert [r.question for r in store.recent("", limit=10, filename="a.txt")] == ["a?"]
    assert [r.filenames for r in store.recent("", limit=10)] == [
        ("aa.txt",),
        ("a.txt", "b.txt"),
        (),
    ]


def test_only_an_answered_question_is_drawn_from_its_documents() -> None:
    from dataclasses import replace

    from api.query_log import logged_query
    from api.tracing import QueryTrace, TraceCandidate

    candidate = TraceCandidate("p", "a.txt", 1, "S", "c", 0.1, 0.02, True, None, True, False)
    trace = QueryTrace(
        trace_id="t",
        created_at=1.0,
        question="q",
        mode="sync",
        status="ok",
        config=None,
        candidates=[candidate],
        prompt_messages=None,
        answer="A [1].",
        cited_source_numbers=[1],
        timings=None,
        error=None,
    )
    assert logged_query(trace).filenames == ("a.txt",)
    # Declined over weak matches: it read a.txt but drew nothing from it.
    assert logged_query(replace(trace, status="insufficient_context")).filenames == ()


def test_a_row_says_whether_its_documents_were_cited(tmp_path: Path) -> None:
    from dataclasses import replace

    from api.query_log import logged_query
    from api.tracing import QueryTrace, TraceCandidate

    read = TraceCandidate("p", "a.txt", 1, "S", "c", 0.1, 0.02, True, None, True, False)
    trace = QueryTrace(
        trace_id="t",
        created_at=1.0,
        question="q",
        mode="sync",
        status="ok",
        config=None,
        candidates=[read, replace(read, filename="b.txt", chunk_id="d", cited=True)],
        prompt_messages=None,
        answer="A [2].",
        cited_source_numbers=[2],
        timings=None,
        error=None,
    )
    cited = logged_query(trace)
    assert cited.filenames == ("b.txt",) and cited.cited is True
    # Citing none, its documents are the prompt's: not where the answer is, as such.
    uncited = logged_query(replace(trace, candidates=[read]))
    assert uncited.filenames == ("a.txt",) and uncited.cited is False

    store = QueryLogStore(str(tmp_path / "log.db"), max_rows=10)
    store.add(cited)
    store.add(replace(uncited, created_at=2.0))
    assert [row.cited for row in store.recent("", limit=10)] == [False, True]


def test_the_log_counts_the_documents_an_answer_cited() -> None:
    cited = replace(trace_candidate("p1", 0.9), filename="cited.md", source_number=1, cited=True)
    uncited = replace(trace_candidate("p2", 0.8), filename="other.md", source_number=2)
    trace = replace(
        query_trace([cited, uncited], trace_config()),
        condensed_question="What about part-timers' leave?",
        question="what about part-timers?",
    )

    row = logged_query(trace)

    assert row.filenames == ("cited.md",)
    assert row.kind == "question" and row.top_filename == "cited.md"
    assert row.retrieval_query == "What about part-timers' leave?"
    # Nothing cited (or traced before citations were recorded): the prompt's documents.
    assert logged_query(query_trace([trace_candidate("p1", 0.9)], trace_config())).filenames == (
        "a.md",
    )


def test_a_summary_is_logged_as_one() -> None:
    trace = replace(query_trace([], trace_config(filenames=["a.pdf"])), kind="summary")
    row = logged_query(trace)
    assert row.kind == "summary" and row.filenames == ("a.pdf",)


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


def test_old_logged_questions_and_ratings_go_after_their_retention_days(tmp_path: Any) -> None:
    import time

    from api.feedback import FeedbackStore
    from api.query_log import LoggedQuery, QueryLogStore

    old = time.time() - 40 * 86_400

    def logged(created_at: float, question: str) -> LoggedQuery:
        return LoggedQuery(
            created_at=created_at,
            workspace="",
            question=question,
            status="answered",
            top_score=0.5,
            mode="question",
            trace_id=None,
        )

    log = QueryLogStore(str(tmp_path / "q.db"), 1000, max_age_days=30)
    log.add(logged(old, "stale"))  # the first insert removes it at once: older than 30 days
    log.add(logged(time.time(), "fresh"))
    assert [q.question for q in log.recent("", limit=10)] == ["fresh"]
    kept = QueryLogStore(str(tmp_path / "k.db"), 1000)
    kept.add(logged(old, "stale"))
    assert [q.question for q in kept.recent("", limit=10)] == ["stale"]

    ratings = FeedbackStore(str(tmp_path / "f.db"), max_rows=100, max_age_days=30)
    first = dict(answer_excerpt="a", cited_filenames=[], rating="up", citation_source_number=None)
    ratings.add(trace_id=None, question="old", **first)  # type: ignore[arg-type]
    import sqlite3

    with sqlite3.connect(tmp_path / "f.db") as conn:
        conn.execute("UPDATE feedback SET created_at = ?", (old,))
    ratings.add(trace_id=None, question="new", **first)  # type: ignore[arg-type]
    with sqlite3.connect(tmp_path / "f.db") as conn:
        assert [r[0] for r in conn.execute("SELECT question FROM feedback")] == ["new"]

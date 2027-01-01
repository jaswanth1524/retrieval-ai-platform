"""Pass 33: backend efficiency and gap fixes."""

from __future__ import annotations

from typing import Any

from tests.test_pipeline import make_settings


def test_a_big_import_in_one_workspace_keeps_anothers_change_history() -> None:
    from api.corpus import (
        _CHANGE_LOG_SIZE,
        bump_corpus_generation,
        changed_since,
        corpus_generation,
    )

    bump_corpus_generation(["a.md"], collection="pass33_quiet")
    before = corpus_generation("pass33_quiet")
    bump_corpus_generation(["b.md"], collection="pass33_quiet")
    for n in range(_CHANGE_LOG_SIZE + 10):
        bump_corpus_generation([f"{n}.md"], collection="pass33_busy")
    assert changed_since(before, "pass33_quiet") == frozenset({"b.md"})
    # The busy one's own oldest changes have left its log: not known.
    assert changed_since(before, "pass33_busy") is None
    # A bump naming no collection still counts for every one.
    bump_corpus_generation(None)
    assert changed_since(before, "pass33_quiet") is None


def test_the_qdrant_client_takes_its_timeout_only_when_set(monkeypatch: Any) -> None:
    from api import qdrant_schema

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(qdrant_schema, "QdrantClient", lambda **kw: seen.append(kw))
    qdrant_schema.make_qdrant_client(make_settings())
    qdrant_schema.make_qdrant_client(make_settings(qdrant_timeout_seconds=30))
    assert seen[0]["timeout"] is None
    assert seen[1]["timeout"] == 30


def test_a_rate_limit_counts_each_question_of_a_batch() -> None:
    # One token per request let a 20-question batch cost what one question does.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        # Three questions: three of the four tokens.
        assert (
            client.post("/questions/batch", json={"questions": ["a?", "b?", "c?"]}).status_code
            == 200
        )
        refused = client.post("/questions/batch", json={"questions": ["d?", "e?"]})
        assert refused.status_code == 429
        assert int(refused.headers["retry-after"]) >= 1
        assert "each of its questions" in refused.json()["detail"]


def test_a_batch_bigger_than_the_rate_limit_still_goes_on_a_full_bucket() -> None:
    # Its own token taken by the guard, a batch past the limit could never be charged.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        batch = {"questions": [f"q{n}?" for n in range(10)]}
        assert client.post("/questions/batch", json=batch).status_code == 200
        refused = client.post("/questions/batch", json={"questions": ["a?", "b?"]})
        assert refused.status_code == 429


def test_a_cost_past_the_bucket_takes_the_whole_bucket() -> None:
    from api.rate_limit import RateLimiter

    now = [0.0]
    limiter = RateLimiter(4, clock=lambda: now[0])
    assert limiter.take("c", cost=10) == 0.0  # a full bucket: allowed, emptied
    assert limiter.take("c") > 0
    now[0] += 60.0
    assert limiter.take("c", cost=3) == 0.0
    assert limiter.take("c", cost=2) > 0


def test_a_background_import_past_the_waiting_limit_is_refused(monkeypatch: Any) -> None:
    import pytest
    from fastapi import HTTPException

    from api import imports
    from api.storage import require_import_room

    monkeypatch.setattr(imports, "waiting_imports", lambda: 2)
    require_import_room(make_settings(max_waiting_imports=3))
    require_import_room(make_settings(max_waiting_imports=0))  # no limit
    with pytest.raises(HTTPException) as refused:
        require_import_room(make_settings(max_waiting_imports=2))
    assert refused.value.status_code == 429
    assert refused.value.headers == {"Retry-After": "30"}


def test_every_background_import_route_checks_the_waiting_limit(monkeypatch: Any) -> None:
    from api import imports
    from tests.routes_http.support import keyed_client

    monkeypatch.setattr(imports, "waiting_imports", lambda: 99)
    zipped = {"file": ("a.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")}
    with keyed_client("", max_waiting_imports=2) as client:
        assert (
            client.post("/documents/archive", files=zipped, data={"background": "true"}).status_code
            == 429
        )
        assert client.post("/import", files=zipped, data={"background": "true"}).status_code == 429


def test_mcp_add_file_sends_no_hidden_file_without_a_root(monkeypatch: Any, tmp_path: Any) -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    secret = tmp_path / ".docker" / "config.json"
    secret.parent.mkdir()
    secret.write_text("{}")
    dotenv = tmp_path / ".env"
    dotenv.write_text("KEY=1")
    plain = tmp_path / "notes.md"
    plain.write_text("# Notes")
    # Pass 37: without a root nothing is sent at all.
    monkeypatch.delenv("DOCRAG_MCP_FILE_ROOT", raising=False)
    with pytest.raises(ToolError, match="DOCRAG_MCP_FILE_ROOT"):
        _readable_file(str(plain))
    # Under a root (pass 36): a root of $HOME still holds ~/.docker and .env files.
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    for hidden in (secret, dotenv, tmp_path / ".docker" / ".." / ".env"):
        with pytest.raises(ToolError, match="hidden"):
            _readable_file(str(hidden))
    assert _readable_file(str(plain)) == plain.resolve()
    # A ".." on the way is not a hidden folder.
    assert _readable_file(str(tmp_path / "sub" / ".." / "notes.md")) == plain.resolve()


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


def test_the_cli_lists_and_cancels_sitemap_imports() -> None:
    import argparse
    import io

    from cli.admin_commands import cmd_imports

    calls: list[tuple[str, str]] = []

    class _Client:
        def sitemap_imports(self) -> list[dict[str, Any]]:
            calls.append(("list", ""))
            item = {"id": "s1", "state": "running", "done": 3, "total": 9, "queued": 2}
            return [{**item, "unchanged": 1, "failed": 0, "url": "https://x/sitemap.xml"}]

        def cancel_sitemap_import(self, import_id: str) -> dict[str, Any]:
            calls.append(("cancel", import_id))
            return {"id": import_id, "state": "cancelling"}

    out = io.StringIO()
    listed = argparse.Namespace(sitemaps=True, cancel=None, json=False)
    assert cmd_imports(_Client(), listed, out) == 0  # type: ignore[arg-type]
    assert "s1  running    3/9 pages: queued 2" in out.getvalue()
    stop = argparse.Namespace(sitemaps=True, cancel="s1", json=False)
    assert cmd_imports(_Client(), stop, io.StringIO()) == 0  # type: ignore[arg-type]
    assert calls == [("list", ""), ("cancel", "s1")]


def test_a_webhook_goes_to_the_address_checked_not_a_second_lookup() -> None:
    import http.server
    import threading

    from api.notify import _pinned_post

    seen: list[tuple[str, bytes]] = []

    class _Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.headers["Host"], body))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Hook)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # A name that resolves nowhere: only the pinned address can reach the server.
        response = _pinned_post(
            f"http://hooks.invalid:{port}/T0/secret", address="127.0.0.1", json={"text": "hi"}
        )
    finally:
        server.shutdown()
    assert response.status_code == 204
    assert seen == [(f"hooks.invalid:{port}", b'{"text":"hi"}')]


def test_the_notifier_pins_its_default_post_to_the_checked_address(monkeypatch: Any) -> None:
    from api import notify

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        notify,
        "_pinned_post",
        lambda url, address, **kw: (
            sent.append({"url": url, "address": address}) or httpx_response()
        ),
    )
    notifier = notify.Notifier(
        make_settings(notify_url="https://hooks.example.com/T0"),
        check_address=lambda url: ["93.184.216.34"],
    )
    try:
        notifier.send("backup_failed", "x")
    finally:
        notifier.close()
    assert sent == [{"url": "https://hooks.example.com/T0", "address": "93.184.216.34"}]


def httpx_response() -> Any:
    import httpx

    return httpx.Response(200, request=httpx.Request("POST", "https://hooks.example.com"))

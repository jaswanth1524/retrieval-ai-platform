"""Pass 33: backend efficiency and gap fixes."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from qdrant_client import QdrantClient

from api.pipeline import IngestService
from api.repository import VectorRepository
from api.reranking import RerankedChunk
from tests.test_pipeline import StaticEmbeddingProvider, make_embedding, make_settings

_DOC = (
    b"Leave\nStaff take annual leave by asking their manager in writing first. "
    b"Requests go through the portal and are answered within a week by the team. "
    b"The allowance is 42 days for every member of staff after the first year."
)


class _Each(StaticEmbeddingProvider):
    def embed_texts(self, texts: Sequence[str]) -> list[Any]:
        return [make_embedding(1.0) for _ in texts]


def _leave_corpus() -> tuple[Any, VectorRepository, list[dict[str, object]]]:
    settings = make_settings(chunk_size_tokens=20, chunk_overlap_tokens=0)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, _Each([]), settings).ingest("leave.txt", _DOC)
    payloads = repository.chunks_for_filename(settings, "leave.txt")
    assert len(payloads) >= 3
    return settings, repository, payloads


def _chunk(payload: dict[str, object]) -> RerankedChunk:
    return RerankedChunk(
        point_id=str(payload["chunk_id"]),
        filename="leave.txt",
        page=1,
        section="Leave",
        chunk_id=str(payload["chunk_id"]),
        text=str(payload["text"]),
        retrieval_score=1.0,
        rerank_score=1.0,
        chunk_ordinal=int(payload["chunk_ordinal"]),  # type: ignore[call-overload]
    )


def test_a_continued_answer_is_widened_only_within_its_first_narrowing() -> None:
    # The checks over a continued answer read each passage with the neighbour text its
    # first prompt had; widening outside that question's narrowing let a neighbour the
    # prompt never saw back a number.
    from api.answer_stream import _with_neighbour_text
    from api.citations import unsupported_numbers

    settings, repository, payloads = _leave_corpus()
    holder = next(i for i, p in enumerate(payloads) if "42" in str(p["text"]))
    chunk = _chunk(payloads[holder - 1])
    answer = "The allowance is 42 days [1]."
    candidate = SimpleNamespace(point_id=chunk.point_id, neighbor_expanded=True)
    left_out = {"exclude_chunk_ids": [str(payloads[holder]["chunk_id"])]}

    def trace(narrowing: dict[str, Any] | None) -> Any:
        return SimpleNamespace(candidates=[candidate], config=SimpleNamespace(narrowing=narrowing))

    widened = _with_neighbour_text([chunk], trace(None), repository, settings)
    assert unsupported_numbers(answer, widened) == 0
    narrowed = _with_neighbour_text([chunk], trace(left_out), repository, settings)
    assert "42" not in (narrowed[0].expanded_text or narrowed[0].text)
    assert unsupported_numbers(answer, narrowed) == 1


def test_cited_passages_are_read_in_one_query_per_workspace() -> None:
    from api.citations import SourceCitation
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    calls: list[str] = []

    class _Counting(VectorRepository):
        def chunks_for_filename(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("per document")
            return super().chunks_for_filename(*args, **kwargs)

        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("batched")
            return super().passages_by_chunk_id(*args, **kwargs)

    counting = _Counting(repository._client)
    pipeline = RagPipeline(
        repository=counting,
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    sources = [
        SourceCitation(
            source_number=n + 1,
            filename="leave.txt",
            page=1,
            section="Leave",
            chunk_id=str(payload["chunk_id"]),
            text=str(payload["text"])[:20],
        )
        for n, payload in enumerate(payloads[:3])
    ]
    found = pipeline.cited_passages(sources)
    assert calls == ["batched"]
    assert set(found) == {source.chunk_id for source in sources}
    whole = found[sources[0].chunk_id]
    assert whole.text == payloads[0]["text"]
    assert whole.chunk_ordinal == payloads[0]["chunk_ordinal"]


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


def test_the_self_check_reads_this_requests_prompt_passages_from_memory() -> None:
    from dataclasses import replace as replaced

    from api.citations import SourceCitation
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    calls: list[str] = []

    class _Counting(VectorRepository):
        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("read")
            return super().passages_by_chunk_id(*args, **kwargs)

        def fetch_neighbors(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("neighbours")
            return super().fetch_neighbors(*args, **kwargs)

    pipeline = RagPipeline(
        repository=_Counting(repository._client),
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    prompt = [
        replaced(_chunk(payloads[0]), expanded_text="WIDE " + str(payloads[0]["text"])),
        _chunk(payloads[1]),
    ]
    pipeline._remember_prompt_passages(prompt)
    sources = [
        SourceCitation(
            source_number=n + 1,
            filename="leave.txt",
            page=1,
            section="Leave",
            chunk_id=chunk.chunk_id,
            text=chunk.text[:20],
        )
        for n, chunk in enumerate(prompt)
    ]
    found = pipeline.cited_passages(sources)
    assert set(found) == {chunk.chunk_id for chunk in prompt}
    # The prompt's own text: widened for the one it widened, alone for the other.
    assert pipeline.neighbour_text(prompt[0]).startswith("WIDE ")
    assert pipeline.neighbour_text(prompt[1]) == prompt[1].text
    assert calls == []


def test_recheck_reads_every_documents_passages_at_once() -> None:
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    reads: list[str] = []

    class _Counting(VectorRepository):
        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            reads.append("batched")
            return super().passages_by_chunk_id(*args, **kwargs)

        def chunks_for_filename(self, *args: Any, **kwargs: Any) -> Any:
            reads.append("per document")
            return super().chunks_for_filename(*args, **kwargs)

    pipeline = RagPipeline(
        repository=_Counting(repository._client),
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    first = str(payloads[0]["chunk_id"])
    now = pipeline.passages_now_of({"leave.txt": [first, "gone"], "missing.txt": ["x"]})
    assert reads == ["batched"]
    indexed, found = now["leave.txt"]
    assert indexed and set(found) == {first} and found[first].text == payloads[0]["text"]
    assert now["missing.txt"] == (False, {})

"""Pass 27: a Continue that finishes a cut word, a failed Continue's trace, an
in-words auto-continue that stops, and shutdown/cleanup fixes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api.continuation import continue_text
from api.dependencies import clear_dependency_caches
from api.llm import reset_finish_reason
from tests.routes_http.support import upload_and_wait
from tests.test_pass17_answers import _sse_events
from tests.test_pass21_features import _DOC, _client


def test_a_continuation_that_finishes_the_cut_word_is_joined_without_a_space() -> None:
    joined, added = continue_text(
        "Costs are paid as a reimburse", "reimbursement within 30 days.", prefilled=False
    )
    assert joined == "Costs are paid as a reimbursement within 30 days."
    assert added == "ment within 30 days."
    # Two words repeated, the last one finished.
    assert continue_text(
        "Costs are paid as a reimburse", "a reimbursement within 30 days.", prefilled=False
    )[0] == ("Costs are paid as a reimbursement within 30 days.")
    # A whole word repeated keeps its space (pass 21's "within two days").
    assert continue_text("Paid within", "within two days.", prefilled=False)[0] == (
        "Paid within two days."
    )
    # A short word is not taken as a repeat ("of the" then "the policy").
    assert continue_text("It is part of the", "theory.", prefilled=False)[0] == (
        "It is part of the theory."
    )


def test_a_prefilled_continuation_is_joined_as_the_model_wrote_it() -> None:
    assert continue_text("Costs are reimburse", "ment within", prefilled=True)[0] == (
        "Costs are reimbursement within"
    )
    assert continue_text("Costs are", " paid", prefilled=True)[0] == "Costs are paid"


_CUT = "Staff take annual leave of 28 days [1] after asking their"


class _FailsOnContinue:
    calls = 0

    def complete(self, messages: Any, settings: Any) -> str:
        return "".join(self.stream(messages, settings))

    def stream(self, messages: Any, settings: Any) -> Any:
        type(self).calls += 1
        if type(self).calls == 1:
            yield _CUT
            reset_finish_reason("length")
            return
        yield " manager in"
        raise RuntimeError("provider went away")


def test_a_continue_that_fails_part_way_leaves_a_trace_to_continue_from() -> None:
    _FailsOnContinue.calls = 0
    with _client("unused", llm_auto_continue=0) as client:
        from api.dependencies import get_generator

        client.app.dependency_overrides[get_generator] = lambda: _FailsOnContinue()
        assert upload_and_wait(client, "leave.txt", _DOC)["state"] == "done"
        first = _sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in first if e["type"] == "done")
        events = _sse_events(
            client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
        )
        assert any(e["type"] == "error" for e in events)
        new_id = next(e for e in events if e["type"] == "sources")["trace_id"]
        trace = client.get(f"/traces/{new_id}").json()
        assert trace["status"] == "error"
        assert trace["answer"].endswith("their manager in")
        assert trace["truncated"] is True
        # Nothing of the parent's outcome: no citations or timings it never had.
        assert not trace.get("cited_source_numbers")
        assert trace.get("timings") is None
    clear_dependency_caches()


def test_an_in_words_auto_continue_stops_reading_when_the_reader_leaves() -> None:
    from api.answer_stream import StreamingAnswers
    from tests.factories import make_test_settings

    pulled: list[str] = []
    closed: list[bool] = []

    class _Endless:
        def stream(self, messages: Any, settings: Any) -> Any:
            try:
                while True:
                    pulled.append("x")
                    yield " more"
            finally:
                closed.append(True)

    gone = {"now": False}

    def should_stop() -> bool:
        if pulled:
            gone["now"] = True
        return gone["now"]

    settings = make_test_settings(llm_provider="openai", openai_api_key="x", auto_continue_max=1)
    run = SimpleNamespace(parts=["Staff take annual leave"])
    reset_finish_reason("length")
    events = list(
        StreamingAnswers._auto_continue(
            None,  # type: ignore[arg-type]
            run,  # type: ignore[arg-type]
            settings,
            _Endless(),  # type: ignore[arg-type]
            [{"role": "user", "content": "leave?"}],
            should_stop,
        )
    )
    from api.llm import stopped_at_token_limit

    # Still cut off: the trace and done frame say so (not a finished answer).
    assert stopped_at_token_limit()
    reset_finish_reason()
    assert [e["type"] for e in events] == ["stage"]
    assert len(pulled) == 1 and closed == [True]
    assert run.parts == ["Staff take annual leave"]


def test_an_archive_from_url_whose_record_cannot_be_written_leaves_no_zip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import functools
    import io
    import zipfile

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings
    from tests.test_url_fetch import resolver, transport

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", b"Intro\nfirst")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=buffer.getvalue(), headers={"content-type": "application/zip"}
        )

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(
        "api.routes.documents_write.fetch_document",
        functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler)),
    )
    monkeypatch.setattr("api.routes.documents_write.remember", full_disk)
    spool = tmp_path / "spool"
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(url_ingest_enabled=True, import_spool_dir=str(spool)),
        QdrantClient(":memory:"),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/documents/archive-from-url", json={"url": "https://x.example/d.zip"}
        )
        assert response.status_code == 500
    assert [p.name for p in spool.rglob("*") if p.is_file()] == []
    clear_dependency_caches()


def test_an_import_started_after_shutdown_is_refused_and_cleaned_up() -> None:
    from api import imports

    imports.shutdown()
    cleaned: list[bool] = []
    ran: list[bool] = []
    status = imports.start(
        "archive",
        "late.zip",
        "default",
        "c",
        lambda s: ran.append(True),
        lambda: cleaned.append(True),
    )
    assert status.finished_at is not None and cleaned == [True] and ran == []
    assert imports._pool is None  # no pool built that nothing would shut down
    imports.reopen()


def test_the_mcp_server_reports_a_client_that_cannot_be_built_as_a_tool_error() -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.client import DocragError
    from cli.mcp_server import _make_call

    def broken() -> Any:
        raise DocragError("DOCRAG_URL is not a URL")

    call = _make_call(broken)
    with pytest.raises(ToolError, match="DOCRAG_URL"):
        asyncio.run(call(lambda client, stop: "unused"))


def test_mcp_list_jobs_survives_a_job_without_a_state() -> None:
    from cli.mcp_server import build_server

    class _Client:
        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def active_jobs(self) -> list[dict[str, Any]]:
            return [{"job_id": "j1", "state": None, "filename": "a.txt"}]

        def finished_jobs(self, **_: Any) -> list[dict[str, Any]]:
            return []

    server = build_server(_Client)  # type: ignore[arg-type]
    result = asyncio.run(server.call_tool("list_jobs", {}))
    assert "j1" in str(result) and "a.txt" in str(result)

"""Pass 27: a Continue that finishes a cut word, a failed Continue's trace, an
in-words auto-continue that stops, and shutdown/cleanup fixes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from api.dependencies import clear_dependency_caches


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
        "api.routes.documents_url.fetch_document",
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

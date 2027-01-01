"""Pass 17: ingest and ops fixes."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


def test_a_backup_download_counts_against_the_rate_limit() -> None:
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/backups/docrag-20260101-000000.zip")
    assert not is_rate_limited("GET", "/backups")


def test_the_cli_preview_raises_a_docrag_error_for_an_error_response(tmp_path: object) -> None:
    from pathlib import Path

    from cli.client import DocragClient, DocragError

    file = Path(str(tmp_path)) / "notes.xyz"
    file.write_bytes(b"x")
    http = httpx.Client(
        base_url="http://docrag.test",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"detail": "Unsupported file type."})
        ),
    )
    with pytest.raises(DocragError, match="Unsupported"):
        DocragClient("http://docrag.test", http=http).preview(file)


def test_audit_events_are_kept_and_listed_when_audit_log_path_is_set(tmp_path: object) -> None:
    from pathlib import Path

    from api.audit_log import AuditLog
    from api.dependencies import get_audit_log

    store = AuditLog(str(Path(str(tmp_path)) / "audit.db"), 1000)
    clear_dependency_caches()
    app = hermetic_app(make_settings(), QdrantClient(":memory:"))
    app.dependency_overrides[get_audit_log] = lambda: store
    with TestClient(app) as client:
        upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")
        assert client.delete("/documents/guide.txt").status_code in (200, 204)
        listed = client.get("/admin/audit").json()["entries"]
        events = [entry["event"] for entry in listed]
        assert events[0] == "document.delete" and "document.upload" in events
        assert listed[0]["fields"]["filename"] == "guide.txt"
        only = client.get("/admin/audit", params={"event": "document.delete"}).json()["entries"]
        assert [entry["event"] for entry in only] == ["document.delete"]
        prefix = client.get("/admin/audit", params={"event": "document."}).json()["entries"]
        assert len(prefix) == len(events)
    clear_dependency_caches()

    off = hermetic_app(make_settings(), QdrantClient(":memory:"))
    with TestClient(off) as client:
        assert client.get("/admin/audit").status_code == 404
    clear_dependency_caches()

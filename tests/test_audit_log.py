"""The audit log: what is kept, listed, trimmed and imported."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.audit_log import AuditLog
from api.dependencies import clear_dependency_caches
from tests.routes_http.support import (
    hermetic_app,
    make_settings,
    raw_storage_client,
    upload_and_wait,
)


def test_audit_events_are_kept_and_listed_when_audit_log_path_is_set(tmp_path: object) -> None:
    from pathlib import Path

    from fastapi.testclient import TestClient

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


def test_downloading_an_original_is_audited_and_counted_by_the_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with raw_storage_client(tmp_path, monkeypatch) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        with caplog.at_level(logging.INFO, logger="api.audit"):
            assert client.get("/documents/a.txt/original").status_code == 200
        assert any("document.download" in r.getMessage() for r in caplog.records)
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/documents/folder/a.txt/original")
    assert not is_rate_limited("GET", "/documents/a.txt/outline")
    assert not is_rate_limited("GET", "/documents")


def test_importing_old_events_never_pushes_this_servers_newer_ones_out(tmp_path: Path) -> None:
    # The log keeps its newest AUDIT_LOG_MAX_ROWS by when things happened: events from
    # a bundle are stored last but are old.
    log = AuditLog(str(tmp_path / "audit.db"), max_rows=100)

    def row(at: float, event: str) -> dict[str, object]:
        return {"created_at": at, "workspace": "default", "event": event, "key": "full"}

    for i in range(60):
        assert log.import_entries([row(2_000_000 + i, "local.event")]) == 1
    for i in range(150):
        log.import_entries([row(1_000 + i, "imported.old")])
    assert log.import_entries([row(3_000_000, "local.event")]) == 1
    # Enough further imports that the log trims again.
    for i in range(150, 350):
        log.import_entries([row(1_000 + i, "imported.old")])
    entries = log.recent(None, limit=1_000)
    # Every one of this server's: fewer than the cap, and all newer than any imported.
    assert sum(entry.event == "local.event" for entry in entries) == 61
    # Trimmed every so often, so it may hold a little over the cap, never far over.
    assert 100 <= len(entries) <= 200
    # The room left goes to the newest of the imported ones.
    old = [entry.created_at for entry in entries if entry.event == "imported.old"]
    assert max(old) == 1_349 and min(old) > 1_150


def test_downloads_are_trimmed_from_the_audit_log_before_a_delete(tmp_path: Any) -> None:
    from api.audit_log import AuditEntry, AuditLog

    log = AuditLog(str(tmp_path / "audit.db"), max_rows=3)
    log.add(AuditEntry(1.0, "", "workspace.delete", "full", None, {}, "full"))
    for at in range(150):
        log.add(AuditEntry(2.0 + at, "", "document.download", "read", None, {}, "read"))
    assert [e.event for e in log.recent(None, event="workspace.delete")] == ["workspace.delete"]


def test_a_read_keys_own_change_outlives_a_download_flood(tmp_path: Any) -> None:
    from api.audit_log import AuditEntry, AuditLog

    log = AuditLog(str(tmp_path / "audit.db"), max_rows=3)
    log.add(AuditEntry(1.0, "", "share.delete", "read", None, {}, "read"))
    for at in range(150):
        log.add(AuditEntry(2.0 + at, "", "document.download", "read", None, {}, "read"))
    assert [e.event for e in log.recent(None, event="share.delete")] == ["share.delete"]


def test_a_bundles_audit_events_import_quickly_and_once(tmp_path: Path) -> None:
    # Each event was checked on one connection and added on another (two transactions,
    # ~0.65 ms an event: over a minute for 100,000), with room for a duplicate between.
    log = AuditLog(str(tmp_path / "audit.db"), max_rows=10_000)
    rows = [
        {"created_at": 1_000 + i, "workspace": "", "event": "document.upload", "key": "full"}
        for i in range(5_000)
    ]
    started = time.monotonic()
    assert log.import_entries([*rows, {"not": "an event"}]) == 5_000
    assert time.monotonic() - started < 2
    # Imported again (a retried migration): nothing added twice.
    assert log.import_entries(rows) == 0
    assert len(log.recent(None, limit=20_000)) == 5_000


def test_an_audit_import_keeps_the_newest_events_within_the_cap(tmp_path: Path) -> None:
    log = AuditLog(str(tmp_path / "audit.db"), max_rows=100)
    rows = [
        {"created_at": 1_000 + i, "workspace": "", "event": "e", "key": "f"} for i in range(2_500)
    ]
    assert log.import_entries(rows) == 2_500
    kept = log.recent(None, limit=1_000)
    assert len(kept) == 100
    assert min(entry.created_at for entry in kept) == 1_000 + 2_400

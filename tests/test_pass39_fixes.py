"""Pass 39: a compressed copy of the UI revalidated by its own ETag; a migration
bundle's audit events imported a batch per transaction, each checked and added in the
same one."""

from __future__ import annotations

import time
from pathlib import Path

from api.audit_log import AuditLog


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

"""The audit events (``api.audit``) kept in sqlite (AUDIT_LOG_PATH, off by default), so
they outlive log rotation: ``GET /audit`` and ``docrag audit`` read them back.

The newest AUDIT_LOG_MAX_ROWS are kept. Not in backups, and not removed with a
workspace — the record of a deletion has to survive it. A failed write is logged and
never fails the action it records.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from api.sqlite_store import CappedRowLog, add_missing_columns

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS audit (
    created_at REAL NOT NULL,
    workspace TEXT NOT NULL,
    event TEXT NOT NULL,
    key TEXT NOT NULL,
    client TEXT,
    fields_json TEXT NOT NULL
)
"""


# Events that only read: trimmed before any other (``AuditLog._trim``), whichever key
# caused them. Not the full key's exports and backup downloads.
READ_EVENTS = ("document.download",)


@dataclass(frozen=True)
class AuditEntry:
    created_at: float
    workspace: str
    event: str
    # The kind of key used ("full", "read", "open") or "system" (background work).
    key: str
    client: str | None
    fields: dict[str, Any]
    # The key's name (API_KEYS_FILE), "full"/"read" for the shared keys, "system";
    # "" on a row written before pass 24.
    key_name: str = ""


# Rows per transaction when importing a bundle's events.
_IMPORT_BATCH = 1000


def _row_values(entry: AuditEntry) -> tuple[Any, ...]:
    return (
        entry.created_at,
        entry.workspace,
        entry.event,
        entry.key,
        entry.client,
        json.dumps(entry.fields, default=str, ensure_ascii=False),
        entry.key_name,
    )


def _imported_entry(row: dict[str, Any]) -> AuditEntry | None:
    """A bundle row as an event; None for one that isn't."""

    try:
        return AuditEntry(
            float(row["created_at"]),
            str(row["workspace"]),
            str(row["event"]),
            str(row["key"]),
            None if row.get("client") is None else str(row["client"]),
            dict(row.get("fields") or {}),
            str(row.get("key_name") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


class AuditLog(CappedRowLog):
    _table = "audit"

    def __init__(self, path: str, max_rows: int) -> None:
        super().__init__(path, max_rows)
        with self._connect() as conn:
            conn.execute(_CREATE_TABLE)
            add_missing_columns(conn, "audit", [("key_name", "TEXT NOT NULL DEFAULT ''")])
            conn.execute(
                "CREATE INDEX IF NOT EXISTS audit_workspace_created_at "
                "ON audit (workspace, created_at)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS audit_created_at ON audit (created_at)")

    def _trim(self, conn: sqlite3.Connection) -> None:
        """Newest by when it happened, not when it was stored: events imported from a
        migration bundle are stored last but are old, and trimming by insertion order
        removed this server's own newer ones to keep them.

        Reads (a download) go first: a read key could download one small original
        100,000 times and push the record of a delete out of the log. Only reads: a read
        key's own changes (deleting a share) are kept as long as anyone's."""

        (count,) = conn.execute("SELECT COUNT(*) FROM audit").fetchone()
        excess = int(count) - self._max_rows
        if excess > 0:
            marks = ",".join("?" for _ in READ_EVENTS)
            conn.execute(
                "DELETE FROM audit WHERE rowid IN (SELECT rowid FROM audit "  # noqa: S608
                f"WHERE event IN ({marks}) "
                "ORDER BY created_at ASC, rowid ASC LIMIT ?)",
                (*READ_EVENTS, excess),
            )
        conn.execute(
            "DELETE FROM audit WHERE rowid IN "
            "(SELECT rowid FROM audit ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
            (self._max_rows,),
        )

    def add(self, entry: AuditEntry) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO audit "
                "(created_at, workspace, event, key, client, fields_json, key_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                _row_values(entry),
            )
            self._added_one(conn)

    def export_lines(self) -> Iterator[str]:
        """Every event as one JSON line, oldest first (a migration bundle's)."""

        for entry in reversed(self.recent(None, limit=self._max_rows)):
            yield json.dumps(asdict(entry), default=str, ensure_ascii=False)

    def import_entry(self, row: dict[str, Any]) -> bool:
        """An event from another server's bundle, unless it is here already; False
        for one skipped (here, or not an event)."""

        return self.import_entries([row]) == 1

    def import_entries(self, rows: Iterable[dict[str, Any]]) -> int:
        """Events from another server's bundle, each unless it is here already; how
        many were added. A transaction per ``_IMPORT_BATCH`` rows, check and insert
        together: one per row (two connections each) took ~0.65 ms a row, over a
        minute for a 100,000-event log."""

        added = 0
        batch: list[AuditEntry] = []
        for row in rows:
            entry = _imported_entry(row)
            if entry is None:
                continue
            batch.append(entry)
            if len(batch) >= _IMPORT_BATCH:
                added += self._import_batch(batch)
                batch = []
        if batch:
            added += self._import_batch(batch)
        return added

    def _import_batch(self, entries: Sequence[AuditEntry]) -> int:
        added = 0
        with self._lock, self._connect() as conn:
            for entry in entries:
                here = conn.execute(
                    "SELECT 1 FROM audit WHERE created_at = ? AND workspace = ? AND event = ? "
                    "AND key_name = ? LIMIT 1",
                    (entry.created_at, entry.workspace, entry.event, entry.key_name),
                ).fetchone()
                if here is not None:
                    continue
                conn.execute(
                    "INSERT INTO audit "
                    "(created_at, workspace, event, key, client, fields_json, key_name) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    _row_values(entry),
                )
                added += 1
            if added:
                # Once per batch, not every 100 inserts: the trim keeps the newest by
                # when each happened, so where in the batch it runs doesn't matter.
                self._added += added
                self._trim(conn)
        return added

    def recent(
        self,
        workspace: str | None,
        *,
        event: str | None = None,
        since: float | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]:
        """Newest first; only ``workspace``'s (None: every workspace), ``event``'s
        (an exact name, or a prefix ending in "." such as "document."), since ``since``."""

        where: list[str] = []
        params: list[Any] = []
        if workspace is not None:
            where.append("workspace = ?")
            params.append(workspace)
        if event:
            if event.endswith("."):
                where.append("event LIKE ? ESCAPE '\\'")
                params.append(
                    event.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                )
            else:
                where.append("event = ?")
                params.append(event)
        if since is not None:
            where.append("created_at >= ?")
            params.append(since)
        clause = f"WHERE {' AND '.join(where)} " if where else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT created_at, workspace, event, key, client, fields_json, key_name "
                "FROM audit "
                # By time, not insertion: rows imported from a bundle are older.
                f"{clause}ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        entries = []
        for created_at, workspace_name, event_name, key, client, fields_json, name in rows:
            try:
                fields = json.loads(fields_json)
            except ValueError:
                fields = {}
            entries.append(
                AuditEntry(
                    float(created_at),
                    str(workspace_name),
                    str(event_name),
                    str(key),
                    client,
                    fields if isinstance(fields, dict) else {},
                    str(name or ""),
                )
            )
        return entries

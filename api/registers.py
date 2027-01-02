"""Registers (REGISTER_STORE_PATH): an extraction kept as a table of the workspace, one row
per document, each value with its status and the passage it was read from.

A row belongs to what its document held when it was read (``extraction.content_key``).
One whose document has changed since still shows its values, marked as out of date, and a
document not read yet has a row of its own: a register never leaves a document out without
saying so. Answers use them with REGISTER_ANSWERS (api/question_registers.py). One sqlite
file; a backup carries a workspace's own
(api/register_backup.py).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from api.backoff import doubled_wait
from api.extraction_types import ExtractedValue, ExtractionField, ExtractionRow, content_key
from api.register_values import RegisterFilter, matches, notation_of, sort_keys
from api.repository import DocumentMetadata
from api.sqlite_store import enable_wal, sqlite_transaction
from api.whole_text import whole_text

MAX_REGISTERS_PER_WORKSPACE = 50
# Tries at a document that can't be read, until it changes or is asked for again.
MAX_FAILURES = 3
RETRY_SECONDS = 900.0
CHANGED_MEANWHILE = "It changed while it was read."
# Quotes kept of a passage: what the viewer marks when a value is opened.
_MAX_QUOTES = 3

_CREATE = """
CREATE TABLE IF NOT EXISTS registers (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    name TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    filenames_json TEXT,
    tags_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS registers_workspace ON registers (workspace, created_at);
CREATE TABLE IF NOT EXISTS register_rows (
    register_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    values_json TEXT NOT NULL DEFAULT '[]',
    truncated INTEGER NOT NULL DEFAULT 0,
    prompt_cut INTEGER NOT NULL DEFAULT 0,
    incomplete TEXT,
    read_at REAL,
    tried TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    retry_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (register_id, filename)
)
"""
_REGISTER_COLUMNS = (
    "id, workspace, name, fields_json, filenames_json, tags_json, created_at, created_by"
)
_ROW_COLUMNS = (
    "filename, content, values_json, truncated, prompt_cut, incomplete, read_at, tried, "
    "failures, error, retry_at"
)


class RegisterLimitError(Exception):
    """The workspace already has MAX_REGISTERS_PER_WORKSPACE of them."""


@dataclass(frozen=True)
class Register:
    id: str
    workspace: str
    name: str
    fields: tuple[ExtractionField, ...]
    # The documents it covers: these, those with any of the tags, or (neither) all.
    filenames: tuple[str, ...] | None
    tags: tuple[str, ...]
    created_at: float
    created_by: str

    def covers(self, filename: str, metadata: DocumentMetadata) -> bool:
        if self.filenames is not None:
            return filename in self.filenames
        return not self.tags or not set(self.tags).isdisjoint(metadata.tags)


@dataclass(frozen=True)
class StoredRow:
    filename: str
    # What the document held when these values were read; "" when none were.
    content: str = ""
    # Each: field, status, value, sources (page, section, chunk_id, quotes).
    values: tuple[dict[str, Any], ...] = ()
    truncated: bool = False
    prompt_cut: bool = False
    incomplete: str | None = None
    read_at: float | None = None
    # The content last tried, how often that failed, why, and when it is tried again.
    tried: str = ""
    failures: int = 0
    error: str | None = None
    retry_at: float = 0.0


# read: its values are the document's as it is now. changed: they are of an earlier
# version. waiting: not read yet. failed: it couldn't be read (a changed document's
# earlier values are kept).
RowState = Literal["read", "changed", "waiting", "failed"]


@dataclass(frozen=True)
class RegisterRow:
    """A document the register covers, as it stands now."""

    filename: str
    state: RowState
    stored: StoredRow
    # What the document holds now; None while it is being written.
    content: str | None


def rows_now(
    register: Register, stored: Mapping[str, StoredRow], listing: Mapping[str, DocumentMetadata]
) -> list[RegisterRow]:
    """Every indexed document ``register`` covers, by name. A row whose document isn't
    listed is left out, not removed: an index being rebuilt lists its documents one by one."""

    rows: list[RegisterRow] = []
    for filename in sorted(listing):
        metadata = listing[filename]
        if not register.covers(filename, metadata):
            continue
        content = (
            None
            if metadata.incomplete
            else content_key(metadata.content_sha256, metadata.uploaded_at)
        )
        row = stored.get(filename, StoredRow(filename))
        state: RowState
        if row.values and row.content == content:
            state = "read"
        elif row.failures and row.tried == content:
            state = "failed"
        else:
            state = "changed" if row.values else "waiting"
        rows.append(RegisterRow(filename, state, row, content))
    return rows


def to_read(row: RegisterRow, now: float) -> bool:
    """Whether a document is to be read now: its content once, and again, a few times,
    when that failed or left fields unread."""

    if row.content is None or (row.state == "read" and not row.stored.incomplete):
        return False
    stored = row.stored
    if stored.tried != row.content:
        return True
    return stored.failures < MAX_FAILURES and stored.retry_at <= now


# --- Filters and sorting -------------------------------------------------------------------


@dataclass(frozen=True)
class ShownRow:
    row: RegisterRow
    # The filtered fields this document can't be held against: it is shown, and marked.
    uncertain: tuple[str, ...] = ()


def _value_of(row: RegisterRow, field: str) -> dict[str, Any] | None:
    return next((value for value in row.stored.values if value["field"] == field), None)


def _known(row: RegisterRow, field: str) -> str | None:
    """The value when it is sure to be the document's: read from it as it is now, and
    stated by the passage it cites."""

    value = _value_of(row, field)
    if row.state != "read" or value is None or value["status"] != "found":
        return None
    return value["value"] or None


def shown_rows(
    rows: Sequence[RegisterRow],
    filters: Sequence[RegisterFilter],
    sort: str | None = None,
    descending: bool = False,
) -> list[ShownRow]:
    """The rows no filter is sure to exclude, sorted by a field's values (by document,
    without one). Rows with no value to sort by come last either way."""

    notations = {
        each.field: notation_of([text for row in rows if (text := _known(row, each.field))])
        for each in filters
    }
    shown: list[ShownRow] = []
    for row in rows:
        uncertain: list[str] = []
        for each in filters:
            text = _known(row, each.field)
            fits = None if text is None else matches(text, each, notations[each.field])
            if fits is False:
                break
            if fits is None:
                uncertain.append(each.field)
        else:
            shown.append(ShownRow(row, tuple(dict.fromkeys(uncertain))))
    if sort is None:
        return shown[::-1] if descending else shown
    # An unsure value has its place too: it is marked where it stands.
    texts = [(_value_of(each.row, sort) or {}).get("value") for each in shown]
    keyed = list(zip(sort_keys(texts), shown, strict=True))
    placed = sorted(
        ((key, each) for key, each in keyed if key is not None),
        key=lambda pair: pair[0],
        reverse=descending,
    )
    return [each for _, each in placed] + [each for key, each in keyed if key is None]


# --- Storage -------------------------------------------------------------------------------


def _json(value: Any) -> str:
    return whole_text(json.dumps(value, ensure_ascii=False))


def _register(row: Sequence[Any]) -> Register:
    values = dict(zip(_REGISTER_COLUMNS.split(", "), row, strict=True))
    filenames = values.pop("filenames_json")
    return Register(
        fields=tuple(ExtractionField(**each) for each in json.loads(values.pop("fields_json"))),
        filenames=None if filenames is None else tuple(json.loads(filenames)),
        tags=tuple(json.loads(values.pop("tags_json"))),
        **values,
    )


def _same(one: Register, other: Register) -> bool:
    """The same table under another id: brought here from a server it was moved to."""

    return (one.name, one.fields, one.filenames, one.tags) == (
        other.name,
        other.fields,
        other.filenames,
        other.tags,
    )


def _stored(row: Sequence[Any]) -> StoredRow:
    values = dict(zip(_ROW_COLUMNS.split(", "), row, strict=True))
    return StoredRow(
        values=tuple(json.loads(values.pop("values_json"))),
        truncated=bool(values.pop("truncated")),
        prompt_cut=bool(values.pop("prompt_cut")),
        **values,
    )


def _kept_value(value: ExtractedValue) -> dict[str, Any]:
    """A value with where it was read, not the passages' text."""

    return {
        "field": value.field,
        "status": value.status,
        "value": value.value,
        "sources": [
            {
                "page": source.page,
                "section": source.section,
                "chunk_id": source.chunk_id,
                "quotes": [span.quote for span in source.spans if span.quote][:_MAX_QUOTES],
            }
            for source in value.sources
        ],
    }


class RegisterStore:
    """Sqlite-backed; a short-lived connection per call, under one lock (as
    ``ScheduleStore``). ``clock`` is for tests."""

    def __init__(self, path: str, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        enable_wal(path)
        with self._connect() as conn:
            for statement in _CREATE.split(";"):
                conn.execute(statement)
            (changes,) = conn.execute("PRAGMA user_version").fetchone()
        self._changes = int(changes)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with sqlite_transaction(self._path) as conn:
            yield conn
            if conn.total_changes:
                # Kept in the file, so a restart doesn't make old rows look new.
                (before,) = conn.execute("PRAGMA user_version").fetchone()
                self._changes = (before + 1) % 2**31
                conn.execute(f"PRAGMA user_version = {self._changes}")

    @property
    def changes(self) -> int:
        """Goes up with every write: an answer drawn from the rows is as old as this."""

        return self._changes

    def now(self) -> float:
        return self._clock()

    def add(
        self,
        *,
        workspace: str,
        name: str,
        fields: Sequence[ExtractionField],
        created_by: str,
        filenames: Sequence[str] | None = None,
        tags: Sequence[str] = (),
        rows: Sequence[ExtractionRow] = (),
    ) -> Register:
        """A new register with what an extraction read; rows without values are left for
        the updates to read."""

        register = Register(
            id=secrets.token_hex(8),
            workspace=workspace,
            name=whole_text(name),
            fields=tuple(fields),
            filenames=None if filenames is None else tuple(dict.fromkeys(filenames)),
            tags=tuple(dict.fromkeys(tags)),
            created_at=self._clock(),
            created_by=created_by,
        )
        with self._lock, self._connect() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM registers WHERE workspace = ?", (workspace,)
            ).fetchone()
            if count >= MAX_REGISTERS_PER_WORKSPACE:
                raise RegisterLimitError
            self._insert(conn, register)
            for row in rows:
                if row.values:
                    self._put(conn, register.id, row, row.content, StoredRow(row.filename))
        return register

    def put_back(self, register: Register, rows: Iterable[StoredRow]) -> bool:
        """``register`` with its rows out of a backup; False when its workspace has it
        already, which stays as it is. All of it or nothing: a restore cut off half way
        is done again, and would take half a register for the whole."""

        # Put back into another workspace of this server, where its id is taken: the same
        # other id each time, by which a second restore knows it.
        other = hashlib.sha256(f"{register.workspace}\n{register.id}".encode()).hexdigest()[:16]
        with self._lock, self._connect() as conn:
            here = self._of_workspace(conn, register.workspace)
            if any(each.id in (register.id, other) or _same(each, register) for each in here):
                return False
            if len(here) >= MAX_REGISTERS_PER_WORKSPACE:
                raise RegisterLimitError
            if conn.execute("SELECT 1 FROM registers WHERE id = ?", (register.id,)).fetchone():
                register = dataclasses.replace(register, id=other)
            self._insert(conn, register)
            conn.executemany(
                "INSERT OR REPLACE INTO register_rows (register_id, filename, content, "
                "values_json, truncated, prompt_cut, incomplete, read_at, tried) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        register.id,
                        row.filename,
                        row.content,
                        _json(row.values),
                        row.truncated,
                        row.prompt_cut,
                        row.incomplete,
                        row.read_at,
                        row.content,
                    )
                    for row in rows
                ),
            )
        return True

    def _insert(self, conn: sqlite3.Connection, register: Register) -> None:
        conn.execute(
            f"INSERT INTO registers ({_REGISTER_COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                register.id,
                register.workspace,
                register.name,
                _json([dataclasses.asdict(each) for each in register.fields]),
                None if register.filenames is None else _json(register.filenames),
                _json(register.tags),
                register.created_at,
                register.created_by,
            ),
        )

    def of_workspace(self, workspace: str) -> list[Register]:
        with self._lock, self._connect() as conn:
            return self._of_workspace(conn, workspace)

    def _of_workspace(self, conn: sqlite3.Connection, workspace: str) -> list[Register]:
        rows = conn.execute(
            f"SELECT {_REGISTER_COLUMNS} FROM registers WHERE workspace = ? "  # noqa: S608
            "ORDER BY created_at DESC, id",
            (workspace,),
        ).fetchall()
        return [_register(row) for row in rows]

    def get(self, register_id: str, workspace: str) -> Register | None:
        """The register, when it is ``workspace``'s."""

        with self._lock, self._connect() as conn:
            row = conn.execute(
                f"SELECT {_REGISTER_COLUMNS} FROM registers "  # noqa: S608
                "WHERE id = ? AND workspace = ?",
                (register_id, workspace),
            ).fetchone()
        return _register(row) if row is not None else None

    def all(self) -> list[Register]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_REGISTER_COLUMNS} FROM registers ORDER BY created_at, id"  # noqa: S608
            ).fetchall()
        return [_register(row) for row in rows]

    def rename(self, register_id: str, name: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE registers SET name = ? WHERE id = ?", (whole_text(name), register_id)
            )

    def delete(self, register_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM register_rows WHERE register_id = ?", (register_id,))
            conn.execute("DELETE FROM registers WHERE id = ?", (register_id,))

    def delete_workspace(self, workspace: str) -> int:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM register_rows WHERE register_id IN "
                "(SELECT id FROM registers WHERE workspace = ?)",
                (workspace,),
            )
            return conn.execute("DELETE FROM registers WHERE workspace = ?", (workspace,)).rowcount

    def forget_document(self, workspace: str, filename: str) -> int:
        """Remove a deleted document's row from every register of ``workspace``."""

        with self._lock, self._connect() as conn:
            return conn.execute(
                "DELETE FROM register_rows WHERE filename = ? AND register_id IN "
                "(SELECT id FROM registers WHERE workspace = ?)",
                (filename, workspace),
            ).rowcount

    def rename_document(self, workspace: str, old: str, new: str) -> None:
        """``old``'s rows, and its place on the lists of documents, are ``new``'s: the same
        bytes under another name."""

        with self._lock, self._connect() as conn:
            listed = conn.execute(
                "SELECT id, filenames_json FROM registers WHERE workspace = ?", (workspace,)
            ).fetchall()
            for register_id, filenames in listed:
                conn.execute(
                    "UPDATE OR REPLACE register_rows SET filename = ? "
                    "WHERE register_id = ? AND filename = ?",
                    (whole_text(new), register_id, old),
                )
                if filenames is not None:
                    names = [new if name == old else name for name in json.loads(filenames)]
                    conn.execute(
                        "UPDATE registers SET filenames_json = ? WHERE id = ?",
                        (_json(names), register_id),
                    )

    def rows(self, register_id: str, *, values: bool = True) -> dict[str, StoredRow]:
        """The register's rows by document. Without ``values``, a row that has some holds
        an empty one: enough to tell its state, and a large register is read at each pass."""

        columns = _ROW_COLUMNS
        if not values:
            columns = columns.replace(
                "values_json", "CASE values_json WHEN '[]' THEN '[]' ELSE '[{}]' END"
            )
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT {columns} FROM register_rows WHERE register_id = ?",  # noqa: S608
                (register_id,),
            ).fetchall()
        return {row.filename: row for row in map(_stored, rows)}

    def _stored_row(
        self, conn: sqlite3.Connection, register_id: str, filename: str
    ) -> StoredRow | None:
        """The document's row as it is, or an empty one; None when the register is gone."""

        if not conn.execute("SELECT 1 FROM registers WHERE id = ?", (register_id,)).fetchone():
            return None
        row = conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM register_rows "  # noqa: S608
            "WHERE register_id = ? AND filename = ?",
            (register_id, filename),
        ).fetchone()
        return _stored(row) if row is not None else StoredRow(filename)

    def save_read(self, register_id: str, row: ExtractionRow, tried: str) -> None:
        """What a document was just read to say; ``tried`` is what it was listed as
        holding. Fields left unread are tried again, and keep what an earlier try at the
        same content read. Nothing is kept for a register deleted meanwhile."""

        with self._lock, self._connect() as conn:
            before = self._stored_row(conn, register_id, whole_text(row.filename))
            if before is not None:
                self._put(conn, register_id, row, tried, before)

    def save_failure(
        self, register_id: str, filename: str, tried: str, error: str, *, counts: bool
    ) -> None:
        """A document that couldn't be read: earlier values stay. ``counts``: towards
        MAX_FAILURES (not when nothing could be read, the model being down)."""

        filename = whole_text(filename)
        now = self._clock()
        with self._lock, self._connect() as conn:
            before = self._stored_row(conn, register_id, filename)
            if before is None:
                return
            failures = before.failures if before.tried == tried else 0
            wait = doubled_wait(RETRY_SECONDS, failures, 86400.0) if counts else 0.0
            conn.execute(
                "INSERT INTO register_rows (register_id, filename, tried, failures, error, "
                "retry_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (register_id, filename) DO "
                "UPDATE SET tried = excluded.tried, failures = excluded.failures, "
                "error = excluded.error, retry_at = excluded.retry_at",
                (
                    register_id,
                    filename,
                    tried,
                    failures + counts,
                    whole_text(error)[:500],
                    now + wait,
                ),
            )

    def forget_row(self, register_id: str, filename: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM register_rows WHERE register_id = ? AND filename = ?",
                (register_id, filename),
            )

    def retry_failed(self, register_id: str) -> int:
        """Have the documents that couldn't be read tried again; how many."""

        with self._lock, self._connect() as conn:
            return conn.execute(
                "UPDATE register_rows SET failures = 0, retry_at = 0 "
                "WHERE register_id = ? AND failures > 0",
                (register_id,),
            ).rowcount

    def _put(
        self,
        conn: sqlite3.Connection,
        register_id: str,
        row: ExtractionRow,
        tried: str,
        before: StoredRow,
    ) -> None:
        values = [_kept_value(value) for value in row.values]
        if before.content == row.content:
            known = {value["field"]: value for value in before.values}
            values = [
                known.get(value["field"], value) if value["status"] == "not_read" else value
                for value in values
            ]
        incomplete = row.incomplete
        if not any(value["status"] == "not_read" for value in values):
            incomplete = None
        # Replaced while it was read, or its passages disagree about what it holds.
        changed = row.content != tried
        failures = 0
        if incomplete or changed:
            failures = 1 + (before.failures if before.tried == tried else 0)
        now = self._clock()
        conn.execute(
            f"INSERT OR REPLACE INTO register_rows (register_id, {_ROW_COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                register_id,
                whole_text(row.filename),
                row.content,
                _json(values),
                row.truncated,
                row.prompt_cut,
                incomplete and whole_text(incomplete),
                now,
                tried,
                failures,
                CHANGED_MEANWHILE if changed else None,
                now + doubled_wait(RETRY_SECONDS, failures - 1, 86400.0) if failures else 0.0,
            ),
        )


_stores: dict[str, RegisterStore] = {}
_stores_lock = Lock()


def register_store(path: str) -> RegisterStore | None:
    """The process's one store at ``path`` (REGISTER_STORE_PATH), None without one."""

    if not path:
        return None
    with _stores_lock:
        store = _stores.get(path)
        if store is None:
            store = _stores[path] = RegisterStore(path)
        return store


def forget_register_stores() -> None:
    with _stores_lock:
        _stores.clear()

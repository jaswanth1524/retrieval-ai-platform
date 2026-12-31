"""Shared connection handling and column upgrades for the small sqlite-backed stores
(jobs, feedback, the query log, the trace archive)."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Lock

from api.notify import notify

logger = logging.getLogger(__name__)

# Turning WAL on: tries, and the wait for the lock on each (then that times the try).
WAL_SWITCH_ATTEMPTS = 5
WAL_SWITCH_WAIT_SECONDS = 0.2

_NOT_NULL_RE = re.compile(r"\bNOT\s+NULL\b", re.I)
_DEFAULT_RE = re.compile(r"\bDEFAULT\b", re.I)
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def add_missing_columns(
    conn: sqlite3.Connection, table: str, columns: Iterable[tuple[str, str]]
) -> list[str]:
    """Add each ``(name, declaration)`` column ``table`` lacks; the names added.

    How every store upgrades a file an older version wrote: it looks at what is there
    rather than a version number, so a file at any earlier state (or one a newer
    version already upgraded) opens the same way, and running it twice is harmless.
    Rows already in the table take the column's default.
    """

    columns = list(columns)
    # Names go into the statement itself (sqlite takes no parameters there).
    for identifier in (table, *(name for name, _ in columns)):
        if not _IDENTIFIER_RE.fullmatch(identifier):
            raise ValueError(f"not a table or column name: {identifier!r}")
    for name, declaration in columns:
        # sqlite refuses ADD COLUMN ... NOT NULL without a default, but only on a table
        # that has to be upgraded — caught here, before any file is that old.
        if _NOT_NULL_RE.search(declaration) and not _DEFAULT_RE.search(declaration):
            raise ValueError(f"{table}.{name}: an added NOT NULL column needs a DEFAULT")
    present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    added: list[str] = []
    for name, declaration in columns:
        if name not in present:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
            except sqlite3.OperationalError as exc:
                # Another process (a second worker starting) added it since the look.
                if "duplicate column name" not in str(exc):
                    raise
                continue
            added.append(name)
    return added


def enable_wal(path: str) -> None:
    """Switch the database to WAL once; the mode persists in the file itself.

    Readers (1s job polls, GET /feedback) then stop contending with the ingest worker's
    progress writes, and with ``synchronous=NORMAL`` a commit no longer fsyncs twice.
    """

    # Created owner-only: the query log, traces, audit and shares hold questions,
    # answers and passages, and the default umask made them readable by every local
    # user. SQLite gives its -wal and -shm files the database's mode.
    if path != ":memory:":
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    # Switching the journal mode needs the database to itself, and SQLite answers "locked"
    # at once rather than waiting: two requests building the same store on a fresh
    # server (both the first to need it) failed one of them with a 500. Already WAL
    # (every start after the first) needs no switch; otherwise a few short retries, and
    # failing those it stays in rollback mode until the next start (WAL only speeds it).
    connection = sqlite3.connect(path, timeout=WAL_SWITCH_WAIT_SECONDS)
    try:
        for attempt in range(WAL_SWITCH_ATTEMPTS):
            try:
                mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
                if str(mode).lower() == "wal":
                    return
                connection.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                time.sleep(WAL_SWITCH_WAIT_SECONDS * (attempt + 1))
        logger.warning("%s is busy and stays in rollback-journal mode until the next start.", path)
    finally:
        connection.close()


@contextmanager
def sqlite_transaction(path: str) -> Iterator[sqlite3.Connection]:
    """One short-lived connection: commit on success, roll back on error, always close.

    ``with sqlite3.connect(...) as conn`` commits but never closes the connection —
    that was left to garbage collection on every call.
    """

    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA synchronous=NORMAL")
        # Deleted rows are overwritten: a deleted chat, or a question past its retention,
        # stayed readable in the file until SQLite used the page again.
        connection.execute("PRAGMA secure_delete=ON")
        with connection:
            yield connection
    finally:
        connection.close()


# The file itself is broken. Never "locked", "disk full" or an I/O error: those pass, and
# the file is good.
_DAMAGED = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})


def _is_damage(exc: sqlite3.DatabaseError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in _DAMAGED


def open_or_set_aside[Store](setting: str, path: str, opened: Callable[[], Store]) -> Store:
    """``opened()``, or a new, empty store when the file at ``path`` is damaged: that file
    is kept beside it as ``<name>.damaged-<time>`` and reported. For logs only (traces, the
    query log), which every question opens: a damaged one failed them all."""

    try:
        store = opened()
        with sqlite_transaction(path) as conn:
            sound = conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        if sound:
            return store
    except sqlite3.DatabaseError as exc:
        if not _is_damage(exc):
            raise
    aside = f"{path}.damaged-{time.time_ns()}"
    # The main file last: with its -wal left behind, a new database would read that.
    for suffix in ("-wal", "-shm", ""):
        with contextlib.suppress(FileNotFoundError):
            os.replace(path + suffix, aside + suffix)
    logger.error("%s: %s is damaged; kept as %s, and a new file started.", setting, path, aside)
    notify(
        "store_damaged",
        f"{setting}: the file was damaged and has been set aside as {Path(aside).name}, in the "
        "same folder. A new, empty one was started.",
    )
    return opened()


# Rows added between trims of a capped table: a count over the table on every insert
# would be the costliest part of adding a row.
_TRIM_EVERY = 100


class CappedRowLog:
    """A sqlite table of rows kept newest ``max_rows`` (by rowid), each with a
    ``workspace`` column: a connection per call under one lock (sqlite3 connections
    aren't shared across threads), trimmed every ``_TRIM_EVERY`` inserts. The query log
    and the trace archive are both this."""

    _table: str

    def __init__(self, path: str, max_rows: int) -> None:
        self._path = path
        self._max_rows = max_rows
        self._lock = Lock()
        self._added = 0
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        enable_wal(path)

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return sqlite_transaction(self._path)

    def _added_one(self, conn: sqlite3.Connection) -> None:
        """Count an insert made on ``conn`` (under the lock), trimming every so often."""

        self._added += 1
        if self._added % _TRIM_EVERY == 1:
            self._trim(conn)

    def _trim(self, conn: sqlite3.Connection) -> None:
        """Remove all but the newest ``max_rows``, newest meaning last inserted: right
        for a log only ever appended to as things happen."""

        conn.execute(
            f"DELETE FROM {self._table} WHERE rowid <= "  # noqa: S608 - a class constant
            f"(SELECT MAX(rowid) FROM {self._table}) - ?",
            (self._max_rows,),
        )

    def delete_workspace(self, workspace: str) -> int:
        """Remove every row of ``workspace`` (deleted), so one created again under its
        name starts empty; how many went."""

        with self._lock, self._connect() as conn:
            return int(
                conn.execute(
                    f"DELETE FROM {self._table} WHERE workspace = ?",  # noqa: S608
                    (workspace,),
                ).rowcount
            )

"""``add_missing_columns``: how every sqlite store upgrades a file an older version wrote."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from api import feedback, jobs, query_log, trace_archive
from api.dependencies import clear_dependency_caches
from api.sqlite_store import add_missing_columns


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def test_missing_columns_are_added_with_their_defaults_and_present_ones_left() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE things (id TEXT, kind TEXT)")
    conn.execute("INSERT INTO things VALUES ('a', 'old')")

    added = add_missing_columns(
        conn,
        "things",
        [("kind", "TEXT"), ("count", "INTEGER NOT NULL DEFAULT 3"), ("note", "TEXT")],
    )

    assert added == ["count", "note"]
    assert _columns(conn, "things") == ["id", "kind", "count", "note"]
    assert conn.execute("SELECT kind, count, note FROM things").fetchone() == ("old", 3, None)
    # Opening the same file again changes nothing.
    assert add_missing_columns(conn, "things", [("count", "INTEGER NOT NULL DEFAULT 3")]) == []


def test_a_not_null_column_without_a_default_is_refused_before_any_old_file_needs_it() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE things (id TEXT)")

    with pytest.raises(ValueError, match="needs a DEFAULT"):
        # Refused even though the column exists: a file without it would fail later.
        add_missing_columns(conn, "things", [("id", "TEXT NOT NULL")])


@pytest.mark.parametrize("name", ["things; DROP TABLE x", "1things", ""])
def test_names_that_are_not_identifiers_are_refused(name: str) -> None:
    conn = sqlite3.connect(":memory:")

    with pytest.raises(ValueError, match="not a table or column name"):
        add_missing_columns(conn, name, [])
    with pytest.raises(ValueError, match="not a table or column name"):
        add_missing_columns(conn, "things", [(name, "TEXT")])


@pytest.mark.parametrize(
    "columns",
    [
        jobs._ADDED_COLUMNS,
        query_log._ADDED_COLUMNS,
        trace_archive._SUMMARY_COLUMNS,
    ],
)
def test_every_store_s_added_columns_can_be_added_to_an_old_table(
    columns: tuple[tuple[str, str], ...],
) -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE old (rowid_only INTEGER)")
    conn.execute("INSERT INTO old VALUES (1)")

    assert add_missing_columns(conn, "old", columns) == [name for name, _ in columns]


def test_a_jobs_file_from_before_workspaces_opens_with_every_column(tmp_path: Path) -> None:
    path = tmp_path / "jobs.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, filename TEXT NOT NULL, state TEXT NOT NULL,"
        " chunks_total INTEGER NOT NULL, chunks_done INTEGER NOT NULL, error TEXT,"
        " result_json TEXT, created_at_wall REAL NOT NULL)"
    )
    conn.commit()
    conn.close()

    jobs.SqliteIngestJobStore(str(path), max_retained=10)

    conn = sqlite3.connect(path)
    assert set(_columns(conn, "jobs")) >= {name for name, _ in jobs._ADDED_COLUMNS}
    conn.close()


def test_a_feedback_file_without_kind_gains_it(tmp_path: Path) -> None:
    path = str(tmp_path / "feedback.db")
    store = feedback.FeedbackStore(path)
    conn = sqlite3.connect(path)
    assert "kind" in _columns(conn, "feedback")
    conn.close()
    assert store is not None


def test_a_store_built_while_its_database_is_busy_still_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found in the live run: two first requests building the same store at once — one
    switching the journal mode while the other held the database — got a 500 from
    ``database is locked`` (SQLite answers that at once for a mode switch)."""

    import sqlite3

    import api.sqlite_store as store

    monkeypatch.setattr(store, "WAL_SWITCH_ATTEMPTS", 2)
    monkeypatch.setattr(store, "WAL_SWITCH_WAIT_SECONDS", 0.01)
    path = str(tmp_path / "log.db")
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        store.enable_wal(path)  # raised OperationalError before
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA journal_mode").fetchone()[0] != "wal"
    check.close()
    store.enable_wal(path)  # free now: switched
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    check.close()


@pytest.mark.usefixtures("fresh_caches")
def test_two_first_requests_share_one_store(tmp_path: Path) -> None:
    """Found in the live run: two first questions at once each built the trace store —
    the second's schema upgrade failed ("duplicate column name") with a 500, and what
    a discarded store recorded was lost. The stores are now built once."""

    import threading

    from api.dependencies import get_query_log_store, get_trace_store

    calls: list[int] = []
    from api import dependencies

    original = dependencies.TraceArchive

    class Slow(original):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append(1)
            threading.Event().wait(0.2)
            super().__init__(*args, **kwargs)

    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr(dependencies, "TraceArchive", Slow)
        patch.setenv("TRACE_STORE_PATH", str(tmp_path / "traces.db"))
        clear_dependency_caches()
        got: list[Any] = []
        threads = [threading.Thread(target=lambda: got.append(get_trace_store())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len(calls) == 1
    assert all(store is got[0] for store in got)
    assert get_query_log_store() is get_query_log_store()


def test_a_column_another_process_added_meanwhile_is_not_an_error(tmp_path: Path) -> None:
    import sqlite3

    from api.sqlite_store import add_missing_columns

    conn = sqlite3.connect(tmp_path / "t.db")
    conn.execute("CREATE TABLE t (a TEXT)")
    real = conn.execute

    class Racing:
        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("ALTER TABLE"):
                real(sql, *args)  # the other process, between the look and the add
            return real(sql, *args)

    added = add_missing_columns(Racing(), "t", [("b", "TEXT")])  # type: ignore[arg-type]
    assert added == []
    assert [row[1] for row in conn.execute("PRAGMA table_info(t)")] == ["a", "b"]

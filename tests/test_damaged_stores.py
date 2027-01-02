"""A damaged trace or query-log file doesn't take the questions down with it."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from api import sqlite_store
from api.chat_history import ChatHistoryStore
from api.query_log import QueryLogStore
from api.storage import enabled_store_directories
from api.trace_archive import TraceArchive
from tests.factories import make_test_settings


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(sqlite_store, "notify", lambda event, text: sent.append((event, text)))
    return sent


def _opened(path: Path) -> QueryLogStore:
    return sqlite_store.open_or_set_aside(
        "QUERY_LOG_PATH", str(path), lambda: QueryLogStore(str(path), 100)
    )


@pytest.mark.parametrize("damage", ["not a database", "malformed", "malformed rows"])
def test_a_damaged_log_is_set_aside_and_a_new_one_started(
    tmp_path: Path, notices: list[tuple[str, str]], damage: str
) -> None:
    path = tmp_path / "log.db"
    if damage == "not a database":
        path.write_bytes(b"this was cut off by a full disk" * 200)
    else:
        QueryLogStore(str(path), 100)
        conn = sqlite3.connect(path)
        with conn:
            conn.executemany(
                "INSERT INTO queries "
                "(created_at, workspace, question, status, mode, trace_id, filenames_json) "
                "VALUES (1, '', ?, 'answered', 'hybrid', 't', '[]')",
                [("q" * 500,)] * 300,
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        held = bytearray(path.read_bytes())
        start = 100 if damage == "malformed" else 4096 * 8
        held[start : start + 4096 * 4] = b"\xff" * (4096 * 4)
        path.write_bytes(held)
    before = path.read_bytes()

    store = _opened(path)

    assert store.delete_workspace("nobody") == 0  # it works
    kept = [p for p in tmp_path.iterdir() if ".damaged-" in p.name and p.name[-1].isdigit()]
    assert [p.read_bytes() for p in kept] == [before]
    ((event, text),) = notices
    assert event == "store_damaged" and "QUERY_LOG_PATH" in text and kept[0].name in text


def test_a_locked_or_unwritable_file_is_never_set_aside(
    tmp_path: Path, notices: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "log.db"
    QueryLogStore(str(path), 100)

    for message, code in (
        ("database is locked", sqlite3.SQLITE_BUSY),
        ("database or disk is full", sqlite3.SQLITE_FULL),
        ("disk I/O error", sqlite3.SQLITE_IOERR),
    ):
        failure = sqlite3.OperationalError(message)
        failure.sqlite_errorcode = code  # type: ignore[misc]

        def refuse(failure: Exception = failure) -> QueryLogStore:
            raise failure

        with pytest.raises(sqlite3.OperationalError, match=message):
            sqlite_store.open_or_set_aside("QUERY_LOG_PATH", str(path), refuse)
    assert path.is_file() and notices == []


def test_a_healthy_archive_is_opened_as_it_is(
    tmp_path: Path, notices: list[tuple[str, str]]
) -> None:
    path = str(tmp_path / "traces.db")
    for _ in range(2):
        sqlite_store.open_or_set_aside("TRACE_STORE_PATH", path, lambda: TraceArchive(path, 10))
    assert notices == [] and not list(tmp_path.glob("*damaged*"))


def test_a_deleted_chat_is_gone_from_the_file(tmp_path: Path) -> None:
    path = tmp_path / "chats.db"
    store = ChatHistoryStore(str(path), max_conversations=100)
    secret = "the merger closes on Friday"
    chat = {
        "id": "chat-1",
        "title": "t",
        "turns": [{"content": secret + " x" * 9000 + secret}],
        "updatedAt": 1.0,
    }
    store.save("me", "chat-1", "", chat, 0)
    store.delete("me", "chat-1", 2.0)
    held = b"".join(p.read_bytes() for p in tmp_path.iterdir())
    assert secret.encode() not in held


def test_the_shares_folder_is_checked_at_startup_too(tmp_path: Path) -> None:
    settings = make_test_settings(
        shares_enabled=True, share_store_path=str(tmp_path / "s" / "shares.db")
    )
    assert ("SHARE_STORE_PATH", tmp_path / "s") in enabled_store_directories(settings)

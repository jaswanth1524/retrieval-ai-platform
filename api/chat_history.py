"""Chat history kept on the server (CHAT_HISTORY_ENABLED), so a person finds their
conversations again on another device.

Each conversation belongs to an owner: the name of the key it was saved with
(API_KEYS_FILE), or the user a proxy signed in. A server with one shared key, or none,
has one owner, and everyone who uses it sees the same history; ``shared_owner`` says so
and the clients pass it on.

The conversation is the browser's own record (``Conversation`` in
``frontend/src/hooks/chat/model.ts``), kept as it came. Every save and delete gives it
the owner's next revision: a client asks for what changed since the last one it saw, and
a save names the revision it was made from, so an edit made elsewhere meanwhile is a
refusal (``StaleRevision``) and never overwritten unseen. A delete leaves a tombstone
for TOMBSTONE_DAYS, without the text. One sqlite file; not part of backups.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from api.keys import KeyGrant
from api.sqlite_store import enable_wal, sqlite_transaction
from api.whole_text import whole_text

CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOMBSTONE_DAYS = 180
# As far as a browser counts exactly, and well within sqlite's integers.
MAX_REVISION = 2**53 - 1
# Changes are read in pages of about this much text.
PAGE_BYTES = 4 * 1024 * 1024
_PAGE_ROWS = 200
# Grant names that no one person holds: no key at all, API_KEY, API_READ_KEY.
_SHARED_NAMES = frozenset({"open", "full", "read"})

_CREATE = """
CREATE TABLE IF NOT EXISTS chats (
    owner TEXT NOT NULL,
    id TEXT NOT NULL,
    workspace TEXT NOT NULL,
    revision INTEGER NOT NULL,
    edited_at REAL NOT NULL,
    deleted_at REAL,
    saved_at REAL NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (owner, id)
);
CREATE INDEX IF NOT EXISTS chats_owner_revision ON chats (owner, revision);
CREATE TABLE IF NOT EXISTS chat_owners (
    owner TEXT PRIMARY KEY, revision INTEGER NOT NULL, history TEXT NOT NULL
);
"""
_SELECT = (
    "SELECT id, workspace, revision, edited_at, deleted_at, payload_json FROM chats WHERE owner = ?"
)


class StaleRevision(Exception):
    """The conversation changed on the server since the revision a save names."""

    def __init__(self, revision: int) -> None:
        super().__init__(revision)
        self.revision = revision


class ChatLimitError(Exception):
    """The owner already has CHAT_HISTORY_MAX_CONVERSATIONS conversations."""


@dataclass(frozen=True)
class StoredChat:
    id: str
    workspace: str
    revision: int
    # Both in the client's milliseconds, as the conversation's own times are.
    edited_at: float
    deleted_at: float | None
    conversation: dict[str, Any] | None


@dataclass(frozen=True)
class Changes:
    """A page of what changed in one owner's history."""

    chats: list[StoredChat]
    # Ask again from here. Below the revision asked from: the store went back in time
    # (an older copy of the file was restored), and the client must start over.
    revision: int
    more: bool
    # Names this history: another one (the file was lost, another key) has another.
    history: str


def _encoded(conversation: Mapping[str, Any]) -> str:
    """The conversation as it is stored; ``ValueError`` for one holding NaN or Infinity.

    Half an emoji (text the browser cut by length) becomes U+FFFD: neither sqlite nor an
    answer can hold it, and the failed save stopped the browser's sync at that chat."""

    return whole_text(json.dumps(conversation, ensure_ascii=False, allow_nan=False))


def shared_owner(grant: KeyGrant) -> bool:
    """Whether everyone who uses this server's one key (or no key) shares a history."""

    return grant.name in _SHARED_NAMES


def last_edit(conversation: Mapping[str, Any]) -> float:
    """When a conversation last changed (``lastEdit`` in the UI), in milliseconds."""

    times = [conversation.get("updatedAt"), conversation.get("editedAt")]
    return max((float(at) for at in times if isinstance(at, int | float)), default=0.0)


class ChatHistoryStore:
    """Sqlite-backed; a short-lived connection per call, under one lock (as
    ``ShareStore``). ``clock`` is for tests."""

    def __init__(
        self, path: str, *, max_conversations: int, clock: Callable[[], float] = time.time
    ) -> None:
        self._path = path
        self._max = max_conversations
        self._clock = clock
        self._lock = Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        enable_wal(path)
        with self._connect() as conn:
            for statement in _CREATE.split(";"):
                conn.execute(statement)

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return sqlite_transaction(self._path)

    def _next_revision(self, conn: sqlite3.Connection, owner: str) -> int:
        # Kept apart from the rows: a forgotten tombstone's number is never given again.
        revision = self._owner(conn, owner)[0] + 1
        conn.execute("UPDATE chat_owners SET revision = ? WHERE owner = ?", (revision, owner))
        return revision

    def _owner(self, conn: sqlite3.Connection, owner: str) -> tuple[int, str]:
        """The owner's last revision and their history's name, given on first use."""

        conn.execute(
            "INSERT OR IGNORE INTO chat_owners VALUES (?, 0, ?)", (owner, secrets.token_hex(8))
        )
        revision, history = conn.execute(
            "SELECT revision, history FROM chat_owners WHERE owner = ?", (owner,)
        ).fetchone()
        return int(revision), str(history)

    def changes(self, owner: str, since: int, may_see: Callable[[str], bool]) -> Changes:
        """What changed after revision ``since``, oldest change first, a page at a time.
        Those of a workspace ``may_see`` refuses are left out."""

        with self._lock, self._connect() as conn:
            latest, history = self._owner(conn, owner)
            found: list[StoredChat] = []
            size = 0
            rows = 0
            for row in conn.execute(
                _SELECT + " AND revision > ? ORDER BY revision",
                (owner, since),
            ):
                if rows and (rows >= _PAGE_ROWS or size + len(row[5]) > PAGE_BYTES):
                    return Changes(found, since, True, history)
                rows += 1
                since = int(row[2])
                if may_see(str(row[1])):
                    size += len(row[5])
                    found.append(_chat(row))
        return Changes(found, latest, False, history)

    def get(self, owner: str, chat_id: str) -> StoredChat | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(_SELECT + " AND id = ?", (owner, chat_id)).fetchone()
        return None if row is None else _chat(row)

    def save(
        self,
        owner: str,
        chat_id: str,
        workspace: str,
        conversation: Mapping[str, Any],
        base_revision: int,
        *,
        capped: bool = True,
    ) -> int:
        """Store ``conversation`` over the copy of ``base_revision`` (0: none was known);
        its new revision. ``ValueError``: it can't be stored as JSON. ``capped=False``: past
        the limit too."""

        payload = _encoded(conversation)
        with self._lock, self._connect() as conn:
            self._forget_old_tombstones(conn)
            row = conn.execute(
                "SELECT revision, deleted_at FROM chats WHERE owner = ? AND id = ?",
                (owner, chat_id),
            ).fetchone()
            if row is not None and int(row[0]) != base_revision:
                raise StaleRevision(int(row[0]))
            if row is None or row[1] is not None:
                (count,) = conn.execute(
                    "SELECT COUNT(*) FROM chats WHERE owner = ? AND deleted_at IS NULL", (owner,)
                ).fetchone()
                if capped and count >= self._max:
                    raise ChatLimitError
            revision = self._next_revision(conn, owner)
            conn.execute(
                "INSERT OR REPLACE INTO chats VALUES (?, ?, ?, ?, ?, NULL, ?, ?)",
                (
                    owner,
                    chat_id,
                    workspace,
                    revision,
                    last_edit(conversation),
                    self._clock(),
                    payload,
                ),
            )
            return revision

    def delete(self, owner: str, chat_id: str, deleted_at: float) -> int | None:
        """Delete a conversation as of ``deleted_at`` (the client's milliseconds): its
        tombstone's revision, None when there is none. One edited after that moment is
        kept (``StaleRevision``), as when two tabs disagree."""

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT revision, edited_at, deleted_at FROM chats WHERE owner = ? AND id = ?",
                (owner, chat_id),
            ).fetchone()
            if row is None:
                return None
            if row[2] is not None:
                return int(row[0])
            if float(row[1]) > deleted_at:
                raise StaleRevision(int(row[0]))
            revision = self._next_revision(conn, owner)
            conn.execute(
                "UPDATE chats SET revision = ?, deleted_at = ?, saved_at = ?, payload_json = '' "
                "WHERE owner = ? AND id = ?",
                (revision, deleted_at, self._clock(), owner, chat_id),
            )
            return revision

    def _forget_old_tombstones(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "DELETE FROM chats WHERE deleted_at IS NOT NULL AND saved_at < ?",
            (self._clock() - TOMBSTONE_DAYS * 86400.0,),
        )

    def delete_workspace(self, workspace: str) -> int:
        """Forget every owner's conversations of a deleted workspace. No tombstones: the
        copies in people's browsers are theirs."""

        with self._lock, self._connect() as conn:
            return conn.execute("DELETE FROM chats WHERE workspace = ?", (workspace,)).rowcount

    def export_lines(self) -> Iterator[str]:
        """Every conversation, one JSON line each (a migration bundle's)."""

        with self._lock, self._connect() as conn:
            keys = conn.execute(
                "SELECT owner, id FROM chats WHERE deleted_at IS NULL ORDER BY owner, revision"
            ).fetchall()
        for owner, chat_id in keys:
            chat = self.get(owner, chat_id)
            if chat is not None and chat.conversation is not None:
                yield json.dumps(
                    {
                        "owner": owner,
                        "workspace": chat.workspace,
                        "conversation": chat.conversation,
                    },
                    ensure_ascii=False,
                )

    def import_row(self, row: Mapping[str, Any]) -> bool:
        """A conversation from another server's bundle, past the limit here if need be (the
        newest were dropped, and nobody told); False when its owner has one of that id
        here, or it isn't one."""

        owner, workspace, conversation = (
            row.get("owner"),
            row.get("workspace"),
            row.get("conversation"),
        )
        if not isinstance(owner, str) or not 0 < len(owner) <= 256:
            return False
        if not isinstance(workspace, str) or not is_conversation(conversation):
            return False
        assert isinstance(conversation, dict)
        if self.get(owner, conversation["id"]) is not None:
            return False
        try:
            self.save(owner, conversation["id"], workspace, conversation, 0, capped=False)
        except (StaleRevision, ValueError, OverflowError):
            return False
        return True


def is_conversation(value: object) -> bool:
    """Whether ``value`` has what the UI needs to show it (it checks each turn itself)."""

    return (
        isinstance(value, dict)
        and isinstance(value.get("id"), str)
        and CHAT_ID_RE.fullmatch(value["id"]) is not None
        and isinstance(value.get("title"), str)
        and isinstance(value.get("turns"), list)
        and all(isinstance(turn, dict) for turn in value["turns"])
        and isinstance(value.get("updatedAt"), int | float)
        and isinstance(value.get("workspace", ""), str)
    )


def _chat(row: tuple[Any, ...]) -> StoredChat:
    conversation = json.loads(row[5]) if row[4] is None else None
    return StoredChat(
        id=str(row[0]),
        workspace=str(row[1]),
        revision=int(row[2]),
        edited_at=float(row[3]),
        deleted_at=None if row[4] is None else float(row[4]),
        conversation=conversation,
    )

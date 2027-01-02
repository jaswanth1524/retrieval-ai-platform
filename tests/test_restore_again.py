"""Restoring a backup a second time finishes what the first one couldn't."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.chat_history import ChatHistoryStore, ChatLimitError
from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    return tmp_path / "raw"


@pytest.fixture
def client(raw: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(raw), raw_document_versions=3)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as test_client:
        yield test_client
    monkeypatch.undo()
    clear_dependency_caches()


def _import(client: TestClient, backup: bytes) -> dict[str, object]:
    files = {"file": ("backup.zip", backup, "application/zip")}
    body = client.post("/import", files=files).json()
    assert isinstance(body, dict)
    return body


def test_an_original_missing_here_comes_back_with_its_versions(
    client: TestClient, raw: Path
) -> None:
    for text in (b"Intro\nfirst", b"Intro\nsecond"):
        assert upload_and_wait(client, "p.txt", text)["state"] == "done"
    backup = client.get("/export?include_versions=true").content
    # Originals were off, or the disk was full, when it was restored: indexed all the same.
    (raw / "p.txt").unlink()
    for version in (raw / ".versions" / "p.txt").iterdir():
        version.unlink()

    again = _import(client, backup)

    assert (again["jobs"], again["skipped"], again["originals_added"]) == ([], ["p.txt"], 1)
    assert (raw / "p.txt").read_bytes() == b"Intro\nsecond"
    assert again["versions_restored"] == 1
    assert _import(client, backup)["originals_added"] == 0


def test_a_document_changed_since_never_gets_the_backups_original(
    client: TestClient, raw: Path
) -> None:
    assert upload_and_wait(client, "p.txt", b"Intro\nold")["state"] == "done"
    backup = client.get("/export").content
    assert upload_and_wait(client, "p.txt", b"Intro\nnew")["state"] == "done"

    assert _import(client, backup)["originals_added"] == 0
    assert (raw / "p.txt").read_bytes() == b"Intro\nnew"
    (raw / "p.txt").unlink()
    assert _import(client, backup)["originals_added"] == 0
    assert not (raw / "p.txt").exists()


def test_a_moved_chat_history_is_whole_whatever_the_limit_here(tmp_path: Path) -> None:
    old = ChatHistoryStore(str(tmp_path / "old.db"), max_conversations=10)
    new = ChatHistoryStore(str(tmp_path / "new.db"), max_conversations=3)
    chats = [{"id": f"c{n}", "title": "t", "turns": [], "updatedAt": float(n)} for n in range(5)]
    for chat in chats:
        old.save("me", str(chat["id"]), "", chat, 0)

    lines = list(old.export_lines())
    assert [new.import_row(json.loads(line)) for line in lines] == [True] * 5
    assert all(new.get("me", f"c{n}") is not None for n in range(5))
    # A chat started here still meets the limit.
    with pytest.raises(ChatLimitError):
        new.save("me", "another", "", {**chats[0], "id": "another"}, 0)

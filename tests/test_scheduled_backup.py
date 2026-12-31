"""BACKUP_DIR: the export zip written on a timer, per workspace, the newest few kept."""

from __future__ import annotations

import io
import json
import os
import threading
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.ingest_service import IngestService
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.restore import BackupCheck
from api.scheduled_backup import ScheduledBackup, backups_in
from api.workspace_target import WorkspaceTarget
from tests.routes_http.support import FakeEmbeddingProvider, hermetic_app, make_settings


class Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now


def _setup(tmp_path: Path) -> tuple[ScheduledBackup, Clock, threading.Lock]:
    settings = make_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_interval_hours=1,
        backup_keep=2,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    store = RawDocumentStore(str(tmp_path / "raw"), 0)
    IngestService(repository, FakeEmbeddingProvider(), settings).ingest(
        "guide.txt",
        b"Intro\nalpha beta",
        on_indexed=lambda: store.save("guide.txt", b"Intro\nalpha beta"),
    )
    clock = Clock()
    lock = threading.Lock()
    backup = ScheduledBackup(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, store)],
        None,
        lock,
        clock=clock,
    )
    return backup, clock, lock


def test_a_backup_is_written_restorable_once_per_interval_and_pruned(tmp_path: Path) -> None:
    backup, clock, _ = _setup(tmp_path)
    directory = tmp_path / "backups" / "default"

    (first,) = backup.run_once()
    with zipfile.ZipFile(io.BytesIO(first.read_bytes())) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert [doc["filename"] for doc in manifest["documents"]] == ["guide.txt"]
        assert archive.read("originals/guide.txt") == b"Intro\nalpha beta"
    assert backup.last is not None and backup.last.ok and backup.last.file == first.name
    # Within the interval: nothing new (by the file's own time, so a restart adds none).
    assert backup.run_once() == []

    for _ in range(3):
        clock.now += 3601
        # The newest file's mtime is what's compared: make it look an interval old.
        newest = backups_in(directory)[-1]
        os.utime(newest, (clock.now - 3601, clock.now - 3601))
        assert len(backup.run_once()) == 1
    assert len(backups_in(directory)) == 2  # BACKUP_KEEP
    assert not list(directory.glob(".*.part"))


def test_a_running_export_is_not_raced(tmp_path: Path) -> None:
    backup, _, lock = _setup(tmp_path)
    with lock:  # GET /export streaming
        assert backup.run_once() == []
    assert len(backup.run_once()) == 1


def test_the_last_backup_says_how_many_documents_it_cannot_restore(tmp_path: Path) -> None:
    backup, _, _ = _setup(tmp_path)
    (tmp_path / "raw" / "guide.txt").unlink()  # indexed, its original gone

    backup.run_once()

    assert backup.last is not None and backup.last.originals_missing == 1


def test_after_a_restart_the_newest_backup_on_disk_is_the_last_success(tmp_path: Path) -> None:
    from api.metrics import backup_last_success_timestamp

    backup, clock, _ = _setup(tmp_path)
    (first,) = backup.run_once()
    written_at = os.stat(first).st_mtime
    backup_last_success_timestamp.clear()  # a new process: no gauge yet

    restarted, _, _ = _setup(tmp_path)
    restarted._clock = clock  # the same moment, within the interval
    assert restarted.run_once() == []
    gauge = backup_last_success_timestamp.labels(workspace="default")
    assert gauge._value.get() == written_at


def test_a_backup_that_cannot_fit_is_refused_before_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It filled the disk, and tried again every hour."""

    backup, _, _ = _setup(tmp_path)
    monkeypatch.setattr("api.scheduled_backup.free_bytes", lambda directory: 10)

    assert backup.run_once() == []

    assert backup.last is not None and not backup.last.ok
    assert "needs about" in str(backup.last.error)
    assert not list((tmp_path / "backups" / "default").glob("*.zip*"))
    monkeypatch.setattr("api.scheduled_backup.free_bytes", lambda directory: 10**9)
    assert len(backup.run_once()) == 1


def _with_originals(count: int) -> BackupCheck:
    return BackupCheck(
        documents=count,
        originals=count,
        originals_missing=0,
        versions=0,
        feedback=False,
        problems=[],
    )


def _pruned(backup: ScheduledBackup, directory: Path, counts: list[int]) -> list[int]:
    """Write a backup of each count in turn, pruning after each; the counts kept."""

    held: dict[Path, int] = {}
    directory.mkdir(parents=True, exist_ok=True)
    for index, count in enumerate(counts):
        path = directory / f"docrag-20260101-{index:06d}.zip"
        path.write_bytes(b"zip")
        backup.record_check(path, _with_originals(count))
        held[path] = count
        backup._prune(directory)
    return [held[path] for path in backups_in(directory)]


def test_the_last_full_backup_outlives_a_sudden_drop(tmp_path: Path) -> None:
    backup, _, _ = _setup(tmp_path)  # BACKUP_KEEP=2
    root = tmp_path / "pruning"

    # 1,000 documents fall to 5: the last full one stays, however long that lasts.
    assert _pruned(backup, root / "a", [998, 999, 1000, 5, 5, 6, 6, 7]) == [1000, 6, 7]
    # The documents came back: it goes in its turn.
    assert _pruned(backup, root / "b", [1000, 5, 5, 900, 950]) == [900, 950]
    # Deleted a few at a time, or a handful of documents to begin with: nothing extra.
    assert _pruned(backup, root / "c", [1000, 800, 600, 400, 300]) == [400, 300]
    assert _pruned(backup, root / "d", [8, 2, 2, 2]) == [2, 2]


def test_a_backup_carries_the_word_list_and_the_workspaces_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def server(folder: str) -> TestClient:
        monkeypatch.undo()
        clear_dependency_caches()
        settings = make_settings(raw_document_dir=str(tmp_path / folder), workspaces_enabled=True)
        monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
        monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
        return TestClient(hermetic_app(settings, QdrantClient(":memory:")))

    words = {"entries": [{"term": "PTO", "meaning": "paid time off"}]}
    own = {"answer_language": "German", "max_context_chunks": 3}
    with server("old") as old:
        assert old.put("/workspaces/default/glossary", json=words).status_code == 200
        assert old.put("/workspaces/default/settings", json=own).status_code == 200
        backup = old.get("/export").content
    files = {"file": ("b.zip", backup, "application/zip")}
    with server("new") as new:
        done = new.post("/import", files=files).json()
        assert (done["glossary_restored"], done["settings_restored"]) == (1, True)
        assert new.get("/workspaces/default/glossary").json()["entries"] == words["entries"]
        held = new.get("/workspaces/default/settings").json()
        assert {key: held["settings"][key] for key in own} == own
    with server("other") as other:
        # What is here already is never overwritten.
        theirs = {"entries": [{"term": "PTO", "meaning": "please turn over"}]}
        other.put("/workspaces/default/glossary", json=theirs)
        done = other.post("/import", files=files).json()
        assert (done["glossary_restored"], done["settings_restored"]) == (0, True)
        assert other.get("/workspaces/default/glossary").json()["entries"] == theirs["entries"]
    monkeypatch.undo()
    clear_dependency_caches()

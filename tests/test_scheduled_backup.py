"""BACKUP_DIR: the export zip written on a timer, per workspace, the newest few kept."""

from __future__ import annotations

import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.ingest_service import IngestService
from api.metrics import backup_last_ok, backup_last_success_timestamp
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.restore import BackupCheck
from api.scheduled_backup import BackupStatus, ScheduledBackup, backups_in, load_check, save_check
from api.settings import AppSettings
from api.startup import loops
from api.workspace_target import WorkspaceTarget
from tests.factories import make_test_settings
from tests.helpers.servers import no_models_yet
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


def _backup(tmp_path: Path, clock: list[float]) -> ScheduledBackup:
    settings = make_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_interval_hours=1,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, FakeEmbeddingProvider(), settings).ingest("g.txt", b"Intro\nalpha")
    store = RawDocumentStore(str(tmp_path / "raw"), 0)
    return ScheduledBackup(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, store)],
        None,
        threading.Lock(),
        clock=lambda: clock[0],
    )


def test_a_partial_backup_left_by_a_killed_process_is_removed_later(tmp_path: Path) -> None:
    clock = [time.time()]
    backup = _backup(tmp_path, clock)
    directory = tmp_path / "backups" / "default"
    directory.mkdir(parents=True)
    old = directory / ".docrag-20200101-000000.zip.part"
    young = directory / ".docrag-20200101-000001.zip.part"
    other = directory / "notes.part"
    for path in (old, young, other):
        path.write_bytes(b"x")
    os.utime(old, (clock[0] - 7200, clock[0] - 7200))

    backup.run_once()

    assert not old.exists() and young.exists() and other.exists()


def test_each_workspace_keeps_its_own_status_and_failing_ones_are_named(tmp_path: Path) -> None:
    backup = _backup(tmp_path, [time.time()])
    backup._note(BackupStatus(1.0, "legal", False, error="disk full"))  # noqa: SLF001
    backup._note(BackupStatus(2.0, "default", True, file="x.zip"))  # noqa: SLF001

    assert backup.last is not None and backup.last.ok
    assert backup.failing() == ["legal"]


def test_readiness_hides_backup_details_when_a_key_is_set() -> None:
    from fastapi import FastAPI

    from api.routes.ops import _backups_failing, _last_backup

    app = FastAPI()

    class Backup:
        last = BackupStatus(5.0, "legal", False, error="/srv/backups: permission denied")

        def failing(self) -> list[str]:
            return ["legal"]

    app.state.backup = Backup()
    open_settings = make_settings()
    keyed = make_settings(api_key="secret")

    shown = _last_backup(app, open_settings)
    assert shown is not None and shown.workspace == "legal" and "permission" in str(shown.error)
    hidden = _last_backup(app, keyed)
    assert hidden is not None and hidden.workspace == "" and hidden.file is None
    assert hidden.error == "The backup failed; see the server log."
    assert _backups_failing(app, open_settings) == ["legal"]
    assert _backups_failing(app, keyed) == ["(hidden)"]


def test_pruning_keeps_the_newest_backup_that_passed_its_check(tmp_path: object) -> None:
    import threading
    from pathlib import Path

    from api.restore import BackupCheck
    from api.scheduled_backup import ScheduledBackup
    from tests.factories import make_test_settings

    root = Path(str(tmp_path))
    settings = make_test_settings(backup_dir=str(root), backup_keep=1)
    loop = ScheduledBackup(settings, None, lambda: [], None, threading.Lock())  # type: ignore[arg-type]
    directory = root / "default"
    directory.mkdir()
    names = [
        "docrag-20260101-000000.zip",
        "docrag-20260102-000000.zip",
        "docrag-20260103-000000.zip",
    ]
    for name in names:
        (directory / name).write_bytes(b"zip")
    loop.record_check(directory / names[0], BackupCheck())
    loop.record_check(directory / names[1], BackupCheck(problems=["damaged"]))
    loop.record_check(directory / names[2], BackupCheck(problems=["damaged"]))
    loop._prune(directory)
    assert sorted(p.name for p in directory.glob("docrag-*.zip")) == [names[0], names[2]]

    loop.by_workspace["gone"] = object()  # type: ignore[assignment]
    loop.forget_workspace("gone")
    assert "gone" not in loop.by_workspace


def test_a_backup_pass_that_cannot_list_workspaces_is_recorded_as_failed(tmp_path: Path) -> None:
    import threading

    from api.repository import VectorRepository
    from api.scheduled_backup import ScheduledBackup

    def unreachable() -> list:  # type: ignore[type-arg]
        raise ConnectionError("Qdrant is down")

    settings = make_settings(backup_dir=str(tmp_path / "b"), raw_document_dir=str(tmp_path / "r"))
    backup = ScheduledBackup(
        settings, VectorRepository(QdrantClient(":memory:")), unreachable, None, threading.Lock()
    )
    assert backup.run_once() == []
    assert backup.last is not None and not backup.last.ok and backup.failing() == ["default"]


def test_two_backups_in_one_second_both_survive(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.scheduled_backup as module

    class _Stream(list[bytes]):
        originals_missing = 0

        def close(self) -> None:
            pass

    class _Written(Exception):
        pass

    def stop(*_: Any, **__: Any) -> None:
        raise _Written  # the backup is in place: the rest of the run isn't the test's

    monkeypatch.setattr(module, "build_export", lambda *a, **k: _Stream([b"zip"]))
    monkeypatch.setattr(module, "low_on_space", lambda *a: None)
    monkeypatch.setattr(module, "audit", lambda *a, **k: None)
    monkeypatch.setattr(module, "verify_backup", stop)
    holder = SimpleNamespace(
        _clock=lambda: 1_700_000_000.0,
        _repository=SimpleNamespace(forget_listing=lambda settings: None),
        _feedback_store=None,
        _own_settings=None,
    )
    target = SimpleNamespace(settings=make_test_settings(), raw_store=None)
    for _ in range(2):
        with pytest.raises(_Written):
            module.ScheduledBackup._write(holder, target, tmp_path, "w")  # type: ignore[arg-type]
    names = sorted(path.name for path in tmp_path.glob("docrag-*.zip"))
    assert len(set(names)) == 2 and all((tmp_path / name).exists() for name in names)
    assert all(module.BACKUP_NAME_RE.fullmatch(name) for name in names)


def test_a_legacy_default_workspace_keeps_its_backups_apart() -> None:
    from api.workspaces import storage_label

    assert storage_label("") == "default"
    assert storage_label("legal") == "legal"
    assert storage_label("default") not in ("default", "")


def test_a_manual_check_sets_the_next_scheduled_one() -> None:
    from api.repository import DocumentMetadata
    from api.url_refresh import record_check
    from api.url_refresh_state import MemoryRefreshStateStore

    store = MemoryRefreshStateStore()
    settings = make_test_settings(url_refresh_interval_minutes=60)
    fields = {name: None for name in DocumentMetadata.__dataclass_fields__}
    meta = DocumentMetadata(  # type: ignore[arg-type]
        **{
            **fields,
            "chunk_count": 1,
            "page_count": 1,
            "uploaded_at": 0.0,
            "source_url": "https://docs.example.com/a",
            "source_refresh_minutes": None,
            "tags": (),
        }
    )
    record_check(store, settings, "a.html", meta, "unchanged", clock=lambda: 1000.0)
    state = store.get_all(str(settings.qdrant_collection))["a.html"]
    assert (state.last_checked, state.last_outcome, state.failures) == (1000.0, "unchanged", 0)
    assert state.next_due == 1000.0 + 3600.0


def _loop_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ScheduledBackup, list[Any]]:
    from tests.test_scheduled_backup import _setup

    backup, clock, _ = _setup(tmp_path)
    directory = tmp_path / "backups" / "default"
    directory.mkdir(parents=True)
    import os

    for name, at, problems in (
        ("docrag-20260101-000000.zip", 7200.0, []),
        ("docrag-20260102-000000.zip", 60.0, ["originals/a.txt is damaged"]),
    ):
        path = directory / name
        path.write_bytes(b"zip")
        os.utime(path, (clock.now - at, clock.now - at))
        save_check(path, BackupCheck(documents=1, originals=1, problems=problems))
    sent: list[Any] = []
    monkeypatch.setattr("api.scheduled_backup.notify", lambda *args: sent.append(args))
    return backup, sent


def test_a_restart_keeps_the_alarm_of_a_failed_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup, sent = _loop_over(tmp_path, monkeypatch)

    assert backup.run_once() == []  # not due: the newest file is a minute old

    assert backup.failing() == ["default"]
    assert backup.last is not None and "damaged" in str(backup.last.error)
    # The last success is the older, good one, and nobody is told twice.
    value = backup_last_success_timestamp.labels(workspace="default")._value.get()
    assert value == pytest.approx(1_700_000_000.0 - 7200)
    assert sent == []


def test_a_verify_keeps_what_the_drill_and_the_copy_found(tmp_path: Path) -> None:
    backup, _, _ = _setup(tmp_path)
    (path,) = backup.run_once()
    save_check(path, BackupCheck(documents=1, originals=1, drill_ok=False, copied=False))
    clear_dependency_caches()
    settings = make_settings(backup_dir=str(tmp_path / "backups"))
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as http:
        answer = http.post(f"/backups/{path.name}/verify").json()
        (listed,) = http.get("/backups").json()["backups"]
    clear_dependency_caches()

    assert answer["ok"] and "copied" not in answer
    kept = load_check(path)
    assert kept is not None and (kept.drill_ok, kept.copied) == (False, False)
    assert not kept.restorable
    assert listed["problems"] == ["its restore drill failed"]


def _copying(tmp_path: Path, command: str) -> ScheduledBackup:
    backup, clock, lock = _setup(tmp_path)
    settings = backup._targets()[0].settings.model_copy(update={"backup_copy_command": command})
    targets = [
        type(target)(settings, target.raw_store, target.queue) for target in backup._targets()
    ]
    return ScheduledBackup(settings, backup._repository, lambda: targets, None, lock, clock=clock)


def test_a_backup_whose_copy_failed_is_copied_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied: list[str] = []
    outcome: list[str | None] = ["the disk is full"]

    def copy(settings: AppSettings, path: Path) -> str | None:
        copied.append(path.name)
        return outcome[0]

    monkeypatch.setattr("api.scheduled_backup.copy_backup", copy)
    before = _copying(tmp_path, "cp {file} /elsewhere/")
    (path,) = before.run_once()
    assert before.failing() == ["default"]
    copied.clear()

    restarted = _copying(tmp_path, "cp {file} /elsewhere/")
    outcome[0] = None
    assert restarted.run_once() == []  # not due yet

    assert copied == [path.name]
    assert restarted.failing() == []
    check = load_check(path)
    assert check is not None and check.copied is True


def test_one_failed_listing_does_not_leave_backups_failing(tmp_path: Path) -> None:
    backup, _, _ = _setup(tmp_path)
    backup.run_once()
    good, last = backup._targets, backup.last

    def down() -> Any:
        raise ConnectionError("qdrant")

    backup._targets = down
    backup.run_once()
    backup.run_once()
    assert backup.failing() == ["default"]
    backup._targets = good
    assert backup.run_once() == []  # nothing due

    assert backup.failing() == [] and backup.last == last
    assert backup_last_ok.labels(workspace="default")._value.get() == 1


def test_backups_go_on_while_the_model_cant_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    no_models_yet(monkeypatch)
    monkeypatch.setattr(ScheduledBackup, "start", lambda self: None)
    backup = loops.start_scheduled_backup(
        make_settings(backup_dir=str(tmp_path / "backups"), backup_interval_hours=1)
    )

    assert len(backup.run_once()) == 1
    assert len(backups_in(tmp_path / "backups" / "default")) == 1
    clear_dependency_caches()

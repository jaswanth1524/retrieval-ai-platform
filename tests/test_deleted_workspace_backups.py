"""The backups of a deleted workspace: set aside, and removed after their days."""

from __future__ import annotations

import threading
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from qdrant_client import QdrantClient

from tests.factories import make_test_settings
from tests.routes_http.support import make_settings


def test_a_deleted_workspaces_backups_are_set_aside(tmp_path: Path) -> None:
    import threading

    from api.repository import VectorRepository
    from api.scheduled_backup import DELETED_DIRECTORY, ScheduledBackup

    root = tmp_path / "backups"
    (root / "team").mkdir(parents=True)
    (root / "team" / "docrag-20260101-000000.zip").write_bytes(b"old workspace's backup")
    settings = make_settings(backup_dir=str(root), raw_document_dir=str(tmp_path / "raw"))
    backup = ScheduledBackup(
        settings, VectorRepository(QdrantClient(":memory:")), lambda: [], None, threading.Lock()
    )
    backup.forget_workspace("team")
    assert not (root / "team").exists()
    (kept,) = (root / DELETED_DIRECTORY).iterdir()
    assert kept.name.startswith("team-")
    assert [p.name for p in kept.iterdir()] == ["docrag-20260101-000000.zip"]


def _scheduler(tmp_path: Path, keep_days: int, clock: list[float]):  # type: ignore[no-untyped-def]
    import threading
    from types import SimpleNamespace

    from api.scheduled_backup import ScheduledBackup

    settings = make_test_settings(backup_dir=str(tmp_path), backup_deleted_keep_days=keep_days)
    return ScheduledBackup(
        settings,
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda: [],
        None,
        threading.Lock(),
        clock=lambda: clock[0],
    )


def test_deleted_workspace_backups_are_removed_after_their_days(tmp_path: Path) -> None:
    now = [time.time()]
    (tmp_path / "team").mkdir()
    (tmp_path / "team" / "docrag-20200101-000000.zip").write_bytes(b"zip")
    scheduler = _scheduler(tmp_path, 2, now)
    scheduler.forget_workspace("team")
    aside = list((tmp_path / ".deleted").iterdir())
    assert len(aside) == 1
    scheduler.run_once()  # set aside just now: kept
    assert aside[0].exists()
    now[0] += 3 * 86400
    scheduler.run_once()
    assert not aside[0].exists()


def test_deleted_workspace_backups_are_kept_by_default_and_doctor_says_so(
    tmp_path: Path,
) -> None:
    from api.doctor import diagnose

    now = [time.time() + 365 * 86400]
    (tmp_path / "team").mkdir()
    scheduler = _scheduler(tmp_path, 0, now)
    scheduler.forget_workspace("team")
    scheduler.run_once()
    assert len(list((tmp_path / ".deleted").iterdir())) == 1
    Usage = namedtuple("Usage", "total used free")
    found = diagnose(
        make_test_settings(backup_dir=str(tmp_path)),
        memory_limit=lambda: None,
        disk_usage=lambda path: Usage(100 * 1024**3, 0, 90 * 1024**3),
        environ={},
        cpu_count=8,
    )
    assert any(f.subject == "BACKUP_DELETED_KEEP_DAYS" for f in found)


def test_a_deleted_workspace_is_not_brought_back_by_a_backup_pass(tmp_path: Path) -> None:
    from api.scheduled_backup import BackupStatus, ScheduledBackup

    backup = ScheduledBackup(
        make_test_settings(backup_dir=str(tmp_path)),
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda: [],
        None,
        threading.Lock(),
    )
    backup._note(BackupStatus(1.0, "hr", False, error="disk"))
    assert backup.failing() == ["hr"]
    backup.forget_workspace("hr")
    backup._note(BackupStatus(2.0, "hr", False, error="gone"))  # the pass that listed it
    assert backup.failing() == []

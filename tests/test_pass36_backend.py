"""Pass 36: backend fixes (waiting imports, migrate vs delete, refusals, backups, ...)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.startup import recovery
from tests.factories import make_test_settings
from tests.routes_http.support import wait_until


def test_a_migration_unpacking_keeps_workspaces_from_being_deleted() -> None:
    from api import imports

    imports.reopen()
    release = threading.Event()
    started = imports.start(
        "migrate", "bundle.zip", "", "docrag_documents", lambda s: release.wait(10)
    )
    try:
        wait_until(lambda: started.state == "running")
        assert imports.migrating()
    finally:
        release.set()
        wait_until(lambda: started.finished_at is not None)
        imports.shutdown()
        imports.reopen()
    assert not imports.migrating()


def test_a_document_indexed_during_a_rebuild_is_a_refusal_not_a_failure(tmp_path: Path) -> None:
    from api.ingestion import IngestRefusedError
    from api.routes.backup import _still_absent

    repository = SimpleNamespace(content_identity=lambda settings, name: ("sha", 1))
    with pytest.raises(IngestRefusedError):
        _still_absent(repository, make_test_settings(), "a.pdf")  # type: ignore[arg-type]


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


def test_the_lost_index_watch_ends_when_stopped_during_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    checked: list[int] = []
    monkeypatch.setattr(recovery, "check_for_lost_index", lambda *a: checked.append(1))
    stop, resumed = threading.Event(), threading.Event()
    stop.set()
    started = time.monotonic()
    recovery.watch_for_lost_index(make_test_settings(), stop, resumed)
    assert checked == [] and time.monotonic() - started < 5

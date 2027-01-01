"""Pass 15 ingest/ops fixes: retries that would overwrite, versions kept on a failed
save, parse timeouts as transient, validator-only refreshes, backup leftovers and
status, gzip completeness, evicted jobs, re-import, stale documents without originals."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.ingest_service import IngestService
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.scheduled_backup import BackupStatus, ScheduledBackup
from api.workspace_target import WorkspaceTarget
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
)

# --- URL retry ---------------------------------------------------------------------


# --- versions survive a failed save -------------------------------------------------


# --- parse timeouts are transient ---------------------------------------------------


# --- validator-only refresh ---------------------------------------------------------


# --- scheduled backups --------------------------------------------------------------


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


# --- gzip completeness --------------------------------------------------------------


# --- evicted jobs -------------------------------------------------------------------


# --- re-import and stale documents without originals --------------------------------


def test_importing_while_a_document_is_being_indexed_skips_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json
    import zipfile

    from api.ingestion import ingest_sequencer

    manifest = {
        "manifest_version": 1,
        "documents": [{"filename": "a.txt", "original": "originals/a.txt"}],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("originals/a.txt", b"Intro\nalpha")
    clear_dependency_caches()
    settings = make_settings()
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        sequence = ingest_sequencer.admit("a.txt")  # a first import's job, still running
        try:
            response = client.post(
                "/import", files={"file": ("b.zip", buffer.getvalue(), "application/zip")}
            )
        finally:
            ingest_sequencer.release("a.txt")
        assert response.is_success, response.text
        assert response.json()["jobs"] == [] and response.json()["skipped"] == ["a.txt"]
        assert sequence is not None
    clear_dependency_caches()

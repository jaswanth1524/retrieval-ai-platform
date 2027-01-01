"""A server with scheduled backups, and a clock the test moves."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.scheduled_backup import ScheduledBackup
from api.workspace_target import WorkspaceTarget
from tests.routes_http.support import hermetic_app, make_settings


class Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, ScheduledBackup, Clock, Path]]:
    clear_dependency_caches()
    raw = tmp_path / "raw"
    settings = make_settings(
        raw_document_dir=str(raw),
        raw_document_versions=2,
        backup_dir=str(tmp_path / "backups"),
        backup_interval_hours=24,
        backup_keep=3,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    # The test drives its own loop (below), one pass at a time.
    monkeypatch.setattr("api.main.start_scheduled_backup", lambda _settings: None)
    qdrant = QdrantClient(":memory:")
    app = hermetic_app(settings, qdrant)
    clock = Clock()
    with TestClient(app) as client:
        backup = ScheduledBackup(
            settings,
            VectorRepository(qdrant),
            lambda: [WorkspaceTarget(settings, RawDocumentStore(str(raw), 2))],
            None,
            threading.Lock(),
            clock=clock,
        )
        app.state.backup = backup
        yield client, backup, clock, raw
    monkeypatch.undo()
    clear_dependency_caches()

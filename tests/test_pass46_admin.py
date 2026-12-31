"""Pass 46: moving a server, backups and restarts (each test fails on the code before)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import imports
from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches
from api.metrics import backup_last_success_timestamp
from api.restore import BackupCheck, DrillDocument, drill_backup
from api.routes import migrate as migrate_routes
from api.scheduled_backup import ScheduledBackup, save_check
from api.startup import recovery, targets
from tests.factories import make_test_settings, wait_until
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    upload_and_wait,
)
from tests.test_pass18_migrate import _packed, _server


def _finished(client: Any, import_id: str) -> dict[str, Any]:
    wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
    status: dict[str, Any] = client.get(f"/documents/imports/{import_id}").json()
    return status


# ---- C1 and C7: moving a server -----------------------------------------------------------


def test_a_move_names_and_counts_the_documents_it_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _server(monkeypatch, raw_document_dir=str(tmp_path / "old")) as old:
        upload_and_wait(old, "small.txt", b"Intro\nalpha")
        upload_and_wait(old, "big.txt", b"Intro\n" + b"beta " * 400)
        upload_and_wait(old, "lost.txt", b"Intro\ngamma")
        (tmp_path / "old" / "lost.txt").unlink()
        bundle = old.get("/admin/migrate/export").content

    with _server(monkeypatch, raw_document_dir=str(tmp_path / "new"), max_upload_bytes=1000) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        status = _finished(new, started.json()["import_id"])

    assert status["queued"] == 1
    # A move that leaves documents behind isn't a success.
    assert status["failed"] == 2
    notes = "\n".join(status["problems"])
    assert "default: big.txt: refused" in notes
    assert "default: lost.txt: the backup holds no original of it" in notes


def test_a_move_keeps_the_settings_a_workspace_already_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _packed(tmp_path, monkeypatch)
    with _server(
        monkeypatch, raw_document_dir=str(tmp_path / "new"), workspaces_enabled=True
    ) as new:
        assert new.post("/workspaces", json={"name": "legal"}).status_code in (200, 201)
        new.put("/workspaces/legal/settings", json={"rerank_min_score": 0.9}).raise_for_status()
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        status = _finished(new, started.json()["import_id"])
        own = new.get("/workspaces/legal/settings").json()["settings"]

    assert own["rerank_min_score"] == 0.9
    assert any("legal: kept the settings" in note for note in status["problems"])


# ---- C2: Qdrant not up yet at a restart ---------------------------------------------------


@pytest.mark.parametrize("kind", ["restore", "archive"])
def test_an_interrupted_import_is_kept_while_qdrant_is_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:

    clear_dependency_caches()
    settings = make_settings(import_spool_dir=str(tmp_path))
    down = QdrantClient(url="http://127.0.0.1:9", timeout=1, check_compatibility=False)
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: down)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: down)
    monkeypatch.setattr(recovery, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr("api.startup.recovery.QDRANT_WAIT_SECONDS", 0.0, raising=False)
    spool = imports.spool_upload(io.BytesIO(_backup({"a.txt": b"x"})), "docrag-import-", tmp_path)
    record = imports.remember(tmp_path, {"kind": kind, "name": "corpus.zip"}, spool)

    assert recovery.resume_imports(settings) == []

    assert spool.exists() and record.exists()
    clear_dependency_caches()


# ---- C3: a drill of a damaged backup ------------------------------------------------------


def _backup(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        documents = [{"filename": name, "original": f"originals/{name}"} for name in files]
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        for name, content in files.items():
            archive.writestr(f"originals/{name}", content)
    return buffer.getvalue()


def test_a_drill_reports_a_damaged_original_and_goes_on() -> None:
    content = _backup({"a.txt": b"Intro\nalpha", "b.txt": b"Intro\nbravo"})
    damaged = content.replace(b"Intro\nalpha", b"Intro\nalphX")

    report = drill_backup(
        io.BytesIO(damaged),
        lambda name, data: 1,
        sample=None,
        max_original_bytes=1 << 20,
        stored=False,
    )

    assert report.documents == [
        DrillDocument("a.txt", False, error="its original is damaged or too large"),
        DrillDocument("b.txt", True, chunks=1),
    ]


# ---- C4: a restart and a failed backup ----------------------------------------------------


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


# ---- C5 and C6 ----------------------------------------------------------------------------


def test_a_bundle_s_temporary_files_are_ones_the_startup_sweep_knows(
    tmp_path: Path,
) -> None:
    from api.migrate import _extract

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("workspaces/default/index.snapshot", b"points")
    with zipfile.ZipFile(buffer) as bundle:
        path = _extract(bundle, "workspaces/default/index.snapshot", tmp_path)

    assert path in set(tmp_path.glob("docrag-*.zip"))


def test_doctor_says_keys_can_be_guessed_only_when_nothing_limits_it() -> None:
    from api.doctor import diagnose

    def guessed(**limits: int) -> bool:
        settings = make_test_settings(api_key="k" * 40, **limits)
        return any(
            "guessed at full speed" in found.message
            for found in diagnose(settings, environ={}, ollama_models=lambda _: None)
        )

    assert not guessed()  # FAILED_KEY_ATTEMPTS_PER_MINUTE is on by default
    assert not guessed(failed_key_attempts_per_minute=0, rate_limit_per_minute=60)
    assert guessed(failed_key_attempts_per_minute=0)


def test_a_background_export_is_not_left_on_disk_when_the_server_stops(tmp_path: Path) -> None:
    """Its id is only remembered in memory: after a restart nothing could download it."""

    bundle = tmp_path / "docrag-migrate-x.zip"
    bundle.write_bytes(b"the whole server")
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))):
        migrate_routes._keep_export("x", bundle)
        assert bundle.exists()
    try:
        assert not bundle.exists()
        assert migrate_routes._background_exports == {}
    finally:
        migrate_routes._forget_export("x")

"""Background imports that survive a restart (IMPORT_SPOOL_DIR), and what is left in the spool."""

from __future__ import annotations

import io
import os
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import imports
from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches
from api.jobs import SqliteIngestJobStore
from api.startup import recovery, targets
from tests.helpers.files import backup_of, zip_of
from tests.helpers.servers import no_models_yet
from tests.routes_http.support import FakeEmbeddingProvider, hermetic_app, make_settings, wait_until
from tests.test_url_fetch import ok


def test_an_import_stopped_by_shutdown_keeps_its_file_and_one_cancelled_does_not(
    tmp_path: Path,
) -> None:
    kept, removed = tmp_path / "kept.zip", tmp_path / "removed.zip"
    kept.write_bytes(b"x")
    removed.write_bytes(b"x")

    def until_stopped(status: imports.BackgroundImport) -> None:
        while not status.cancel.is_set():
            time.sleep(0.01)

    first = imports.start(
        "archive", "kept.zip", "", "c", until_stopped, cleanup=kept.unlink, resumable=True
    )
    wait_until(lambda: first.state == "running")
    imports.shutdown()
    wait_until(lambda: first.finished_at is not None)
    assert first.interrupted and kept.exists()
    # The next start (pass 27: a shut-down pool refuses new imports until reopened).
    imports.reopen()

    second = imports.start(
        "archive", "removed.zip", "", "c", until_stopped, cleanup=removed.unlink, resumable=True
    )
    second.cancel.set()  # someone asked: this one is over
    wait_until(lambda: second.finished_at is not None)
    assert not removed.exists()
    imports.shutdown()


def test_leftovers_are_listed_and_strays_swept(tmp_path: Path) -> None:
    good = imports.spool_upload(io.BytesIO(b"zip bytes"), "docrag-import-", tmp_path)
    record = imports.remember(tmp_path, {"kind": "archive", "name": "a.zip"}, good)
    lone = imports.remember(tmp_path, {"kind": "restore", "stored": "docrag-1.zip"})
    orphan = tmp_path / "docrag-import-gone.zip.import.json"
    orphan.write_text('{"kind": "archive", "spool": "docrag-import-gone.zip"}')
    broken = tmp_path / "x.import.json"
    broken.write_text("not json")
    stale = tmp_path / "docrag-restore-old.zip"
    stale.write_bytes(b"old")
    os.utime(stale, (time.time() - 7200, time.time() - 7200))
    fresh = tmp_path / "docrag-restore-new.zip"
    fresh.write_bytes(b"still being copied")

    found = imports.leftover(tmp_path)

    assert sorted(path.name for path, _, _ in found) == sorted([record.name, lone.name])
    assert {spool.name if spool else None for _, _, spool in found} == {good.name, None}
    assert not orphan.exists() and not broken.exists() and not stale.exists()
    assert fresh.exists() and good.exists()


def test_an_import_a_restart_cut_off_runs_again_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    clear_dependency_caches()
    spool_dir = tmp_path / "imports"
    settings = make_settings(import_spool_dir=str(spool_dir))
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    qdrant = QdrantClient(":memory:")
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: qdrant)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: qdrant)
    monkeypatch.setattr(recovery, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    try:
        with TestClient(hermetic_app(settings, qdrant)) as client:
            # Sent in the background: kept under IMPORT_SPOOL_DIR while it runs, gone after.
            sent = client.post(
                "/documents/archive",
                files={"file": ("first.zip", zip_of({"a.txt": b"Intro\nalpha"}))},
                data={"background": "true"},
            )
            assert sent.status_code == 202, sent.text
            first_id = sent.json()["import_id"]
            wait_until(lambda: client.get(f"/documents/imports/{first_id}").json()["finished_at"])
            assert list(spool_dir.iterdir()) == []

            # What a restart mid-import leaves: the spooled zip and its record.
            spool = imports.spool_upload(
                io.BytesIO(zip_of({"b.txt": b"Intro\nbeta", "c.txt": b"Intro\ngamma"})),
                "docrag-import-",
                spool_dir,
            )
            imports.remember(
                spool_dir,
                {"kind": "archive", "name": "second.zip", "workspace": "", "tags": ["hr"]},
                spool,
            )
            (resumed_id,) = recovery.resume_imports(settings)
            status = lambda: client.get(f"/documents/imports/{resumed_id}").json()  # noqa: E731
            wait_until(lambda: status()["finished_at"])
            assert status()["resumed"] is True and status()["queued"] == 2
            wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 3)
            assert client.get("/documents").json()["tags"] == {"b.txt": ["hr"], "c.txt": ["hr"]}
            assert list(spool_dir.iterdir()) == []

            # A leftover that isn't a zip is dropped, not retried at every start.
            bad = imports.spool_upload(io.BytesIO(b"not a zip"), "docrag-import-", spool_dir)
            imports.remember(spool_dir, {"kind": "archive", "name": "bad.zip"}, bad)
            assert recovery.resume_imports(settings) == []
            assert list(spool_dir.iterdir()) == []
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def test_a_background_archive_whose_record_cant_be_written_leaves_no_spool_file(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import io
    import zipfile

    from qdrant_client import QdrantClient

    import api.routes.documents_write as documents_write
    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, make_settings

    spool = tmp_path / "spool"
    spool.mkdir()

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(documents_write, "remember", full_disk)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", "Intro\nalpha")
    clear_dependency_caches()
    app = hermetic_app(make_settings(import_spool_dir=str(spool)), QdrantClient(":memory:"))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/documents/archive",
            data={"background": "true"},
            files={"file": ("d.zip", buffer.getvalue(), "application/zip")},
        )
        assert response.status_code == 500
    assert not [p for p in spool.rglob("*") if p.is_file()]
    clear_dependency_caches()


def test_an_import_started_after_shutdown_is_refused_and_cleaned_up() -> None:
    from api import imports

    imports.shutdown()
    cleaned: list[bool] = []
    ran: list[bool] = []
    status = imports.start(
        "archive",
        "late.zip",
        "default",
        "c",
        lambda s: ran.append(True),
        lambda: cleaned.append(True),
    )
    assert status.finished_at is not None and cleaned == [True] and ran == []
    assert imports._pool is None  # no pool built that nothing would shut down
    imports.reopen()


def test_a_resumable_import_refused_at_shutdown_keeps_its_spooled_file() -> None:
    from api import imports

    imports.shutdown()
    try:
        cleaned: list[bool] = []
        status = imports.start(
            "archive",
            "big.zip",
            "default",
            "c",
            lambda s: None,
            lambda: cleaned.append(True),
            resumable=True,
        )
        # Kept for the next start, as one the shutdown found waiting is.
        assert cleaned == [] and status.interrupted and status.finished_at is not None
        plain: list[bool] = []
        imports.start(
            "archive", "small.zip", "default", "c", lambda s: None, lambda: plain.append(True)
        )
        assert plain == [True]
    finally:
        imports.reopen()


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
    spool = imports.spool_upload(io.BytesIO(backup_of({"a.txt": b"x"})), "docrag-import-", tmp_path)
    record = imports.remember(tmp_path, {"kind": kind, "name": "corpus.zip"}, spool)

    assert recovery.resume_imports(settings) == []

    assert spool.exists() and record.exists()
    clear_dependency_caches()


@pytest.mark.usefixtures("fresh_caches")
@pytest.mark.parametrize("from_url", [False, True])
def test_a_zip_that_cannot_be_recorded_is_not_left_in_the_spool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, from_url: bool
) -> None:
    import functools

    from qdrant_client import QdrantClient

    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app, make_settings
    from tests.test_url_fetch import resolver, transport

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", b"Intro\nfirst")

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    fake: Callable[..., Any] = functools.partial(
        fetch_document,
        resolve=resolver({}),
        transport=transport(ok(buffer.getvalue(), "application/zip")),
    )
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    monkeypatch.setattr("api.routes.documents_write.remember", full_disk)
    spool = tmp_path / "spool"
    app = hermetic_app(
        make_settings(url_ingest_enabled=True, import_spool_dir=str(spool)),
        QdrantClient(":memory:"),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        if from_url:
            response = client.post(
                "/documents/archive-from-url", json={"url": "https://x.example/d.zip"}
            )
        else:
            response = client.post(
                "/documents/archive",
                files={"file": ("d.zip", buffer.getvalue(), "application/zip")},
                data={"background": "true"},
            )
    assert response.status_code == 500
    assert [path for path in spool.rglob("*") if path.is_file()] == []


def test_an_interrupted_import_is_kept_while_the_model_cant_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    no_models_yet(monkeypatch)
    spool = imports.spool_upload(io.BytesIO(b"zip"), "docrag-import-", tmp_path)
    record = imports.remember(tmp_path, {"kind": "archive", "name": "corpus.zip"}, spool)

    assert recovery.resume_imports(make_settings(import_spool_dir=str(tmp_path))) == []

    assert spool.exists() and record.exists()
    clear_dependency_caches()


def test_interrupted_jobs_wait_for_a_qdrant_still_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "jobs.db")
    before = SqliteIngestJobStore(path, max_retained=10)
    job = before.create("guide.txt", kind="reindex")
    before.update(job.id, state="embedding")
    restarted = SqliteIngestJobStore(path, max_retained=10)
    tries: list[int] = []

    class Starting:
        def get_collections(self) -> list[str]:
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionError("still starting")
            return []

    def reindex_from_original(filename: str, *args: Any) -> Any:
        if len(tries) < 3:
            raise ConnectionError("still starting")
        return type("Accepted", (), {"job_id": "new"})()

    monkeypatch.setattr(recovery, "get_ingest_job_store", lambda: restarted)
    monkeypatch.setattr(targets, "get_ingest_job_store", lambda: restarted)
    monkeypatch.setattr(recovery, "reindex_from_original", reindex_from_original)
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: Starting())
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: Starting())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(recovery, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: self.is_set())

    assert recovery.requeue_interrupted_jobs(make_settings(job_store_backend="sqlite")) == ["new"]

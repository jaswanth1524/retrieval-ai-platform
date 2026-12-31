"""Pass 36: backend fixes (waiting imports, migrate vs delete, refusals, backups, ...)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api.startup import recovery
from tests.factories import make_test_settings
from tests.routes_http.support import wait_until


def test_cancelling_a_waiting_import_ends_it_at_once(tmp_path: Path) -> None:
    from api import imports

    imports.reopen()
    spooled = tmp_path / "queued.zip"
    spooled.write_bytes(b"x")
    release = threading.Event()
    ran: list[str] = []

    def hold(status: imports.BackgroundImport) -> None:
        release.wait(10)

    first = imports.start("archive", "first.zip", "", "c1", hold)
    wait_until(lambda: first.state == "running")
    second = imports.start(
        "archive", "queued.zip", "w", "c2", lambda s: ran.append("ran"), cleanup=spooled.unlink
    )
    assert second.state == "waiting" and imports.importing_into("c2")
    try:
        imports.cancel(second)
        assert second.finished_at is not None and second.state == "cancelled"
        assert not spooled.exists() and not imports.importing_into("c2")
        assert imports.waiting_imports() == 0
    finally:
        release.set()
        wait_until(lambda: first.finished_at is not None)
        imports.shutdown()
        imports.reopen()
    assert ran == []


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


def test_a_job_cancelled_while_queued_says_so() -> None:
    from api.ingest_jobs import finish_ingest_future

    updates: list[dict[str, Any]] = []
    store = SimpleNamespace(update=lambda job_id, **fields: updates.append(fields))
    future: Future[None] = Future()
    future.cancel()
    finish_ingest_future(future, lambda: None, store, "j1", cancelled=True)  # type: ignore[arg-type]
    assert updates[0]["error_type"] == "cancelled"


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


def test_a_document_outline_lists_a_capped_number_of_pages() -> None:
    from api.routes.documents_read import OUTLINE_MAX_SECTIONS, document_outline

    rows = [
        {"section": "", "page": page, "chunk_id": f"c{page}"}
        for page in range(1, OUTLINE_MAX_SECTIONS + 50)
    ]
    repository = SimpleNamespace(passage_index=lambda settings, filename: rows)
    outline = document_outline("big.pdf", repository, make_test_settings())  # type: ignore[arg-type]
    assert len(outline.pages) == OUTLINE_MAX_SECTIONS and outline.truncated


def test_a_reindex_is_refused_while_the_document_is_in_flight() -> None:
    from fastapi import HTTPException

    from api.ingest_jobs import IngestRequest, enqueue_ingest
    from api.ingestion import ingest_sequencer
    from api.workspaces import document_key

    settings = make_test_settings()
    key = document_key(settings, "busy.md")
    ingest_sequencer.admit(key)
    backlog = SimpleNamespace(try_reserve=lambda size: True, release=lambda size: None)
    try:
        with pytest.raises(HTTPException) as busy:
            enqueue_ingest(
                job_store=None,  # type: ignore[arg-type]
                executor=None,  # type: ignore[arg-type]
                backlog=backlog,  # type: ignore[arg-type]
                ingest_service=SimpleNamespace(settings=settings),  # type: ignore[arg-type]
                request=IngestRequest(
                    filename="busy.md", content=b"x", raw_store=None, kind="reindex", alone=True
                ),
            )
        assert busy.value.status_code == 409 and "already being indexed" in str(busy.value.detail)
    finally:
        ingest_sequencer.release(key)

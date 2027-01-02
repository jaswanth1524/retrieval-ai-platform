"""Uploads accepted but not indexed yet survive a restart (IMPORT_SPOOL_DIR)."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import imports, ingest_jobs, waiting_uploads
from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches, get_ingest_executor
from api.ingestion import IngestSequencer
from api.jobs import IngestJob, IngestJobStore, SqliteIngestJobStore
from api.parse_isolation import ParseStoppedError, parse_with_limit
from api.startup import targets, uploads
from api.waiting_uploads import KeptUpload
from tests.factories import make_test_settings
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    upload_and_wait,
    wait_for_job,
    wait_until,
)


@contextmanager
def server(
    spool: Path | str,
    qdrant: QdrantClient | None = None,
    *,
    asked: Callable[[], QdrantClient] | None = None,
    **overrides: Any,
) -> Iterator[TestClient]:
    """A whole app, started and stopped. ``asked``: what the resuming thread asks for Qdrant."""

    client = qdrant or QdrantClient(":memory:")
    settings = make_settings(import_spool_dir=str(spool), **overrides)
    clear_dependency_caches()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api.main.get_app_settings", lambda: settings)
        patch.setattr("api.dependencies.get_app_settings", lambda: settings)
        patch.setattr(uploads, "get_qdrant_client", asked or (lambda: client))
        patch.setattr(targets, "get_qdrant_client", lambda: client)
        patch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
        patch.setattr(uploads, "get_token_counter", lambda: HeuristicTokenCounter())
        patch.setattr(uploads, "RETRY_SECONDS", 0.02)
        with TestClient(hermetic_app(settings, client)) as http:
            yield http
    clear_dependency_caches()


@contextmanager
def busy_worker(http: TestClient) -> Iterator[None]:
    """Its one indexing worker is busy: what is uploaded waits."""

    single, free = ThreadPoolExecutor(max_workers=1), threading.Event()
    single.submit(free.wait, 30)
    http.app.dependency_overrides[get_ingest_executor] = lambda: single  # type: ignore[attr-defined]
    try:
        yield
    finally:
        free.set()
        single.shutdown(wait=True)


def send(http: TestClient, name: str, content: bytes, **form: Any) -> str:
    sent = http.post("/documents", files={"file": (name, content)}, data=form)
    assert sent.status_code == 202, sent.text
    return str(sent.json()["job_id"])


def killed_while_waiting(tmp_path: Path, *sent: tuple[str, bytes]) -> tuple[Path, list[str]]:
    """What ``kill -9`` leaves on the disk while ``sent`` wait their turn, and their jobs."""

    spool, left = tmp_path / "before", tmp_path / "after"
    with server(spool) as http, busy_worker(http):
        jobs = [send(http, name, content, tags=["hr"]) for name, content in sent]
        shutil.copytree(spool, left)
    return left, jobs


def text_of(http: TestClient, name: str) -> str:
    return str(http.get(f"/documents/{name}/content").json())


def kept_files(spool: Path) -> list[Path]:
    return sorted(spool.iterdir()) if spool.exists() else []


class SlowQdrant:
    """Qdrant as a server that starts with it finds it: away until told otherwise."""

    def __init__(self, client: QdrantClient) -> None:
        self.client, self.up = client, threading.Event()

    def __getattr__(self, name: str) -> Any:
        if not self.up.is_set():
            raise ConnectionError("connection refused")
        return getattr(self.client, name)


def test_an_upload_is_kept_until_it_is_indexed(tmp_path: Path) -> None:
    with server(tmp_path) as http:
        with busy_worker(http):
            job = send(http, "a.txt", b"Intro\nalpha")
            assert {path.name for path in kept_files(tmp_path)} == {
                f"{job}.upload",
                f"{job}.upload.json",
            }
        wait_until(lambda: kept_files(tmp_path) == [])
        assert http.get(f"/documents/jobs/{job}").json()["state"] == "done"


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_a_restart_goes_on_under_the_same_job(tmp_path: Path, backend: str) -> None:
    left, (first, second) = killed_while_waiting(
        tmp_path, ("a.txt", b"Intro\nalpha"), ("b.txt", b"Intro\nbeta")
    )
    store = str(tmp_path / "jobs.db")
    if backend == "sqlite":  # its row, which opening the file marks as interrupted
        SqliteIngestJobStore(store, max_retained=10).put_back(IngestJob(first, "a.txt"))
    with server(left, job_store_backend=backend, job_store_path=store) as http:
        for job in (first, second):
            assert wait_for_job(http, job)["state"] == "done"
        listed = http.get("/documents").json()
        assert sorted(listed["filenames"]) == ["a.txt", "b.txt"]
        assert listed["tags"] == {"a.txt": ["hr"], "b.txt": ["hr"]}
        wait_until(lambda: kept_files(left) == [])


def test_what_is_sent_before_qdrant_is_back_is_newer(tmp_path: Path) -> None:
    left, (old, gone) = killed_while_waiting(
        tmp_path, ("plan.txt", b"Intro\nthe old plan"), ("gone.txt", b"Intro\ndeleted since")
    )
    qdrant = QdrantClient(":memory:")
    slow = SlowQdrant(qdrant)
    with server(left, qdrant, asked=lambda: slow) as http:  # type: ignore[arg-type,return-value]
        assert http.get(f"/documents/jobs/{old}").json()["state"] == "queued"
        assert upload_and_wait(http, "plan.txt", b"Intro\nthe new plan")["state"] == "done"
        # Not indexed yet, but on its way: a delete answers for it.
        assert http.delete("/documents/gone.txt").status_code == 200
        slow.up.set()
        for job in (old, gone):
            ended = wait_for_job(http, job)
            assert ended["state"] == "failed" and "while this one was waiting" in ended["error"]
        assert http.get("/documents").json()["filenames"] == ["plan.txt"]
        assert "the new plan" in text_of(http, "plan.txt")
        assert kept_files(left) == []


def test_an_older_upload_is_not_kept_past_a_newer_one(tmp_path: Path) -> None:
    """The newer of two was indexed and the older still waited: a restart brought it back."""

    with server(tmp_path) as http:
        with busy_worker(http):
            send(http, "plan.txt", b"Intro\nthe old plan")
            pool = http.app.dependency_overrides.pop(get_ingest_executor)  # type: ignore[attr-defined]
            assert upload_and_wait(http, "plan.txt", b"Intro\nthe new plan")["state"] == "done"
            wait_until(lambda: kept_files(tmp_path) == [])
            http.app.dependency_overrides[get_ingest_executor] = pool  # type: ignore[attr-defined]
            send(http, "other.txt", b"Intro\nsent, then deleted")
            assert http.delete("/documents/other.txt").status_code == 200
            assert kept_files(tmp_path) == []


def test_cancelling_removes_it_and_a_shutdown_does_not(tmp_path: Path) -> None:
    store = str(tmp_path / "jobs.db")
    spool = tmp_path / "spool"
    with server(spool, job_store_backend="sqlite", job_store_path=store) as http:
        # Left to the shutdown: the lifespan stops the pool it built itself.
        from api.dependencies import get_ingest_executor as pool_of

        free = threading.Event()
        for _ in range(2):
            pool_of().submit(free.wait, 30)
        cancelled = send(http, "a.txt", b"Intro\nalpha")
        waiting = send(http, "b.txt", b"Intro\nbeta")
        assert http.delete(f"/documents/jobs/{cancelled}").status_code == 202
        assert {path.name.partition(".")[0] for path in kept_files(spool)} == {waiting}
    free.set()
    assert {path.name.partition(".")[0] for path in kept_files(spool)} == {waiting}
    with server(spool, job_store_backend="sqlite", job_store_path=store) as http:
        assert wait_for_job(http, waiting)["state"] == "done"
        assert http.get(f"/documents/jobs/{cancelled}").json()["state"] == "failed"


def test_one_waiting_for_qdrant_after_a_restart_can_be_cancelled(tmp_path: Path) -> None:
    left, (job,) = killed_while_waiting(tmp_path, ("a.txt", b"Intro\nalpha"))
    slow = SlowQdrant(QdrantClient(":memory:"))
    with server(left, slow.client, asked=lambda: slow) as http:  # type: ignore[arg-type,return-value]
        assert http.delete(f"/documents/jobs/{job}").json()["state"] == "failed"
        assert kept_files(left) == []
        slow.up.set()
    # Stopped before its turn: still there for the next start.
    left, (job,) = killed_while_waiting(tmp_path / "again", ("a.txt", b"Intro\nalpha"))
    slow = SlowQdrant(QdrantClient(":memory:"))
    with server(left, slow.client, asked=lambda: slow):  # type: ignore[arg-type,return-value]
        pass
    with server(left) as http:
        assert wait_for_job(http, job)["state"] == "done"


def test_an_upload_that_takes_the_server_down_is_tried_once_more(tmp_path: Path) -> None:
    left, (bad, good) = killed_while_waiting(
        tmp_path, ("bad.txt", b"Intro\nalpha"), ("good.txt", b"Intro\nbeta")
    )
    (kept,) = [k for k in waiting_uploads.leftover(left) if k.record.job_id == bad]
    kept.begin()
    assert _tries(left, bad) == 1  # before anything was read
    shutil.copytree(left, tmp_path / "twice")
    with server(left) as http:
        assert wait_for_job(http, bad)["state"] == "done"

    twice = tmp_path / "twice"
    (kept,) = [k for k in waiting_uploads.leftover(twice) if k.record.job_id == bad]
    kept.begin()
    with server(twice) as http:
        ended = http.get(f"/documents/jobs/{bad}").json()
        assert ended["state"] == "failed" and "each time it began" in ended["error"]
        assert wait_for_job(http, good)["state"] == "done"
        assert http.get("/documents").json()["filenames"] == ["good.txt"]


def _tries(spool: Path, job_id: str) -> int:
    return next(
        kept.record.tries
        for kept in waiting_uploads.leftover(spool)
        if kept.record.job_id == job_id
    )


def _kept(spool: Path, job_id: str = "j1", **record: Any) -> KeptUpload:
    spool.mkdir(exist_ok=True)
    fields: dict[str, Any] = {
        "job_id": job_id,
        "filename": "a.txt",
        "workspace": "",
        "tags": None,
        "created_at": 1.0,
        "sequence": 1,
        "content": b"Intro\nalpha",
    }
    kept = waiting_uploads.keep(spool, **{**fields, **record})
    assert kept is not None
    return kept


def test_an_orderly_stop_is_no_try(tmp_path: Path) -> None:
    """Two deploys while a long scan was being read must not cost the upload."""

    waiting_uploads.leftover(tmp_path)
    kept, early = _kept(tmp_path), _kept(tmp_path, "j2")
    kept.begin()
    early.begin()
    early.leave()  # Ctrl-C ended its parse before the server knew it was stopping
    waiting_uploads.stop()
    late = _kept(tmp_path, "j3")
    late.begin()
    assert {each.record.tries for each in waiting_uploads.leftover(tmp_path)} == {0}


def test_a_job_the_stop_cut_short_stays_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(ingest_jobs, "notify", lambda event, text: told.append(event))

    def stopped(*args: Any, **kwargs: Any) -> Any:
        raise ParseStoppedError("Reading 'a.txt' was stopped along with the server.")

    with server(tmp_path) as http:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("api.ingest_service.parse_with_limit", stopped)
            job = send(http, "a.txt", b"Intro\nalpha")
            wait_until(lambda: not ingest_jobs._handles)
        assert http.get(f"/documents/jobs/{job}").json()["state"] == "queued"
        assert told == []
    assert _tries(tmp_path, job) == 0


def _stopped_by_ctrl_c(connection: object, *args: object) -> None:
    import os
    import signal

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGINT)


def test_ctrl_c_on_the_parser_process_is_told_from_a_bad_file() -> None:
    with pytest.raises(ParseStoppedError):
        parse_with_limit(
            "notes.txt",
            b"Intro\nalpha",
            make_test_settings(parse_timeout_seconds=60),
            _target=_stopped_by_ctrl_c,
        )


@pytest.mark.parametrize("why", ["write", "floor"])
def test_a_full_disk_costs_only_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    def full(self: KeptUpload, path: Path, content: bytes) -> None:
        (self.directory / f"{path.name}.upload.part").write_bytes(b"ha")
        raise OSError(28, "No space left on device")

    if why == "write":
        monkeypatch.setattr(KeptUpload, "_replace", full)
    else:
        monkeypatch.setattr(waiting_uploads, "low_on_space", lambda *args: "Only 1 MB are free")
    with server(tmp_path) as http:
        with busy_worker(http):
            job = send(http, "a.txt", b"Intro\nalpha")
            assert kept_files(tmp_path) == []
        assert wait_for_job(http, job)["state"] == "done"


def test_a_damaged_copy_and_a_lost_workspace_are_said(tmp_path: Path) -> None:
    left, (damaged, fine) = killed_while_waiting(
        tmp_path, ("a.txt", b"Intro\nalpha"), ("b.txt", b"Intro\nbeta")
    )
    (left / f"{damaged}.upload").write_bytes(b"Intro\nal")  # the power went
    (left / "torn.upload.json").write_text('{"filename": "c.t')
    (left / "no-record.upload").write_bytes(b"x")
    _kept(left, "elsewhere", workspace="legal", sequence=9)
    with server(left, workspaces_enabled=True) as http:
        assert "copy is damaged" in wait_for_job(http, damaged)["error"]
        assert wait_for_job(http, fine)["state"] == "done"
        wait_until(lambda: kept_files(left) == [])
        # Never created for it.
        assert "legal" not in str(http.get("/workspaces").json())


def test_an_older_version_leaves_them_alone(tmp_path: Path) -> None:
    """It drops an import's record it doesn't know, together with its file."""

    kept = _kept(tmp_path)
    assert imports.leftover(tmp_path) == []
    assert kept.bytes_path.exists() and kept.record_path.exists()


def test_their_order_needs_no_clock(tmp_path: Path) -> None:
    waiting_uploads.leftover(tmp_path)
    _kept(tmp_path, "b", sequence=12, created_at=5.0)
    _kept(tmp_path, "a", sequence=3, created_at=9.0)  # admitted first, the clock set back since
    assert [k.record.job_id for k in waiting_uploads.leftover(tmp_path)] == ["a", "b"]
    _kept(tmp_path, "c", sequence=1, created_at=1.0)  # of the next start
    assert [k.record.job_id for k in waiting_uploads.leftover(tmp_path)] == ["a", "b", "c"]


def test_the_sequencer_tells_of_what_is_superseded() -> None:
    sequencer = IngestSequencer()
    told: list[str] = []
    first, second, third = (sequencer.admit("a.txt") for _ in range(3))
    sequencer.when_superseded("a.txt", first, lambda: told.append("first"))
    sequencer.when_superseded("a.txt", third, lambda: told.append("third"))
    sequencer.mark_applied("a.txt", second)
    assert told == ["first"]
    sequencer.when_superseded("a.txt", first, lambda: told.append("late"))
    assert told == ["first", "late"]
    sequencer.not_superseded("a.txt", third)
    sequencer.mark_applied("a.txt", sequencer.admit("a.txt"))
    assert told == ["first", "late"]


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_a_job_put_back_replaces_its_old_row(tmp_path: Path, backend: str) -> None:
    store: IngestJobStore | SqliteIngestJobStore = (
        IngestJobStore(max_retained=5)
        if backend == "memory"
        else SqliteIngestJobStore(str(tmp_path / "jobs.db"), max_retained=5)
    )
    job = replace(store.create("a.txt"), tags=("hr",))
    store.update(job.id, state="failed", error="interrupted")
    store.put_back(job)
    assert [each.id for each in store.list_active("")] == [job.id]
    found = store.get(job.id)
    assert found is not None and (found.error, found.tags) == (None, ("hr",))

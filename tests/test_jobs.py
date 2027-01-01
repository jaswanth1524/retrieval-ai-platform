from __future__ import annotations

import functools
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.background import OwnedJobs
from api.dependencies import clear_dependency_caches
from api.jobs import (
    INTERRUPTED_JOB_ERROR,
    IngestBacklog,
    IngestJobStore,
    SqliteIngestJobStore,
)
from api.metrics import ingest_jobs_evicted_total
from api.url_fetch import fetch_document
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_for_job
from tests.test_url_fetch import resolver, transport
from tests.test_watch import Clock, JobRecorder, retrying_watcher, write


def test_ingest_job_store_create_returns_queued_job() -> None:
    store = IngestJobStore(max_retained=50)

    job = store.create("guide.txt")

    assert job.filename == "guide.txt"
    assert job.state == "queued"
    assert job.chunks_done == 0
    assert job.chunks_total == 0
    assert job.error is None
    assert job.result is None


def test_ingest_job_store_get_returns_none_for_unknown_id() -> None:
    store = IngestJobStore(max_retained=50)

    assert store.get("missing") is None


def test_ingest_job_store_update_mutates_tracked_fields() -> None:
    store = IngestJobStore(max_retained=50)
    job = store.create("guide.txt")

    store.update(job.id, state="embedding", chunks_done=3, chunks_total=10)

    fetched = store.get(job.id)
    assert fetched is not None
    assert fetched.state == "embedding"
    assert fetched.chunks_done == 3
    assert fetched.chunks_total == 10


def test_ingest_job_store_update_is_a_noop_for_unknown_id() -> None:
    store = IngestJobStore(max_retained=50)

    store.update("missing", state="done")  # must not raise


def test_ingest_job_store_get_returns_a_snapshot_not_the_live_object() -> None:
    """Mutating the store after a `get()` must not retroactively change the
    already-returned snapshot — callers should see a point-in-time status."""

    store = IngestJobStore(max_retained=50)
    job = store.create("guide.txt")

    snapshot = store.get(job.id)
    store.update(job.id, state="done", chunks_done=5)

    assert snapshot is not None
    assert snapshot.state == "queued"
    assert snapshot.chunks_done == 0


def test_ingest_job_store_prunes_oldest_finished_jobs_beyond_retention_limit() -> None:
    store = IngestJobStore(max_retained=50)
    # Create one more finished job than the retention limit.
    job_ids = []
    for i in range(51):
        job = store.create(f"doc-{i}.txt")
        store.update(job.id, state="done")
        job_ids.append(job.id)

    # The oldest finished job should have been pruned; the newest must survive.
    assert store.get(job_ids[0]) is None
    assert store.get(job_ids[-1]) is not None


def test_ingest_job_store_respects_a_custom_max_retained() -> None:
    store = IngestJobStore(max_retained=2)
    job_ids = []
    for i in range(3):
        job = store.create(f"doc-{i}.txt")
        store.update(job.id, state="done")
        job_ids.append(job.id)

    assert store.get(job_ids[0]) is None
    assert store.get(job_ids[1]) is not None
    assert store.get(job_ids[2]) is not None


def test_ingest_job_store_evicts_unfinished_jobs_past_the_cap() -> None:
    """The cap must hold even when nothing has finished.

    Only two executor workers run, so a burst of uploads leaves a long queue of
    non-terminal jobs. Pruning finished jobs alone left that queue unbounded — a client
    could grow the store without limit just by uploading. A client polling an evicted
    job gets the same 404 it already gets for one pruned after completion.
    """

    store = IngestJobStore(max_retained=3)
    job_ids = [store.create(f"doc-{i}.txt").id for i in range(6)]

    assert store.get(job_ids[0]) is None
    assert store.get(job_ids[2]) is None
    # Oldest-first eviction, so the three most recent survive.
    assert store.get(job_ids[3]) is not None
    assert store.get(job_ids[5]) is not None


def test_ingest_job_store_prefers_evicting_finished_jobs_over_running_ones() -> None:
    store = IngestJobStore(max_retained=2)
    finished = store.create("done.txt")
    store.update(finished.id, state="done")
    running = store.create("running.txt")
    store.update(running.id, state="embedding")
    newest = store.create("newest.txt")

    # The finished job is the one nobody is polling, so it goes first.
    assert store.get(finished.id) is None
    assert store.get(running.id) is not None
    assert store.get(newest.id) is not None


def test_ingest_job_store_eviction_increments_the_metric() -> None:
    """Eviction was previously silent — an operator had no way to see job history
    vanishing at the retention cap. Guards docrag_ingest_jobs_evicted_total."""

    before = ingest_jobs_evicted_total._value.get()
    store = IngestJobStore(max_retained=2)
    for i in range(5):
        store.create(f"doc-{i}.txt")

    after = ingest_jobs_evicted_total._value.get()
    assert after - before == 3


def test_sqlite_job_store_create_returns_queued_job(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)

    job = store.create("guide.txt")

    assert job.filename == "guide.txt"
    assert job.state == "queued"
    assert job.chunks_done == 0
    assert job.chunks_total == 0
    assert job.error is None
    assert job.result is None


def test_sqlite_job_store_get_returns_none_for_unknown_id(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)
    assert store.get("does-not-exist") is None


def test_sqlite_job_store_update_mutates_tracked_fields(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)
    job = store.create("guide.txt")

    store.update(job.id, state="embedding", chunks_done=3, chunks_total=10)

    updated = store.get(job.id)
    assert updated is not None
    assert updated.state == "embedding"
    assert updated.chunks_done == 3
    assert updated.chunks_total == 10


def test_sqlite_job_store_round_trips_a_result_dict(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)
    job = store.create("guide.txt")
    result = {
        "filename": "guide.txt",
        "sections_parsed": 2,
        "chunks_ingested": 5,
        "collection_name": "docs",
    }

    store.update(job.id, state="done", result=result)

    assert store.get(job.id).result == result  # type: ignore[union-attr]


def test_sqlite_job_store_round_trips_an_error_message(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)
    job = store.create("guide.txt")

    store.update(job.id, state="failed", error="Document has no extractable text.")

    updated = store.get(job.id)
    assert updated is not None
    assert updated.state == "failed"
    assert updated.error == "Document has no extractable text."


def test_sqlite_job_store_prunes_oldest_finished_jobs_beyond_retention_limit(
    tmp_path: Path,
) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=50)
    job_ids = []
    for i in range(51):
        job = store.create(f"doc-{i}.txt")
        store.update(job.id, state="done")
        job_ids.append(job.id)

    assert store.get(job_ids[0]) is None
    assert store.get(job_ids[-1]) is not None


def test_sqlite_job_store_evicts_unfinished_jobs_past_the_cap(tmp_path: Path) -> None:
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=3)
    job_ids = [store.create(f"doc-{i}.txt").id for i in range(6)]

    assert store.get(job_ids[0]) is None
    assert store.get(job_ids[2]) is None
    assert store.get(job_ids[3]) is not None
    assert store.get(job_ids[5]) is not None


def test_sqlite_job_store_survives_a_process_restart(tmp_path: Path) -> None:
    """The whole point of this backend: a job created and finished by one store
    instance must still be readable by a brand-new instance pointed at the same file
    — simulating the process restarting between the ingest completing and the client's
    next poll, which is exactly the scenario that 404s under the in-memory store."""

    result = {
        "filename": "guide.txt",
        "sections_parsed": 1,
        "chunks_ingested": 5,
        "collection_name": "docs",
    }
    db_path = str(tmp_path / "jobs.db")
    first_process_store = SqliteIngestJobStore(path=db_path, max_retained=50)
    job = first_process_store.create("guide.txt")
    first_process_store.update(job.id, state="done", chunks_done=5, chunks_total=5, result=result)
    del first_process_store  # the process would have exited here

    second_process_store = SqliteIngestJobStore(path=db_path, max_retained=50)
    reloaded = second_process_store.get(job.id)

    assert reloaded is not None
    assert reloaded.state == "done"
    assert reloaded.chunks_done == 5
    assert reloaded.result == result


def test_sqlite_job_store_eviction_increments_the_metric(tmp_path: Path) -> None:
    before = ingest_jobs_evicted_total._value.get()
    store = SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=2)
    for i in range(5):
        store.create(f"doc-{i}.txt")

    after = ingest_jobs_evicted_total._value.get()
    assert after - before == 3


def test_a_rename_a_restart_interrupted_says_to_rename_again(tmp_path: Path) -> None:
    """It said to upload the document again, which is there under one name or both."""

    path = tmp_path / "jobs.db"
    job = SqliteIngestJobStore(path, max_retained=10).create("old.md", kind="rename")

    interrupted = SqliteIngestJobStore(path, max_retained=10).get(job.id)

    assert interrupted is not None and interrupted.state == "failed"
    assert interrupted.error is not None
    assert "Rename it again" in interrupted.error and "Upload" not in interrupted.error


def test_sqlite_job_store_fails_jobs_a_restart_interrupted(tmp_path: Path) -> None:
    path = str(tmp_path / "jobs.db")
    store = SqliteIngestJobStore(path, max_retained=10)
    running = store.create("a.txt")
    store.update(running.id, state="embedding", chunks_done=1, chunks_total=4)
    finished = store.create("b.txt")
    store.update(finished.id, state="done")

    restarted = SqliteIngestJobStore(path, max_retained=10)

    interrupted = restarted.get(running.id)
    assert interrupted is not None
    assert interrupted.state == "failed"
    assert interrupted.error == INTERRUPTED_JOB_ERROR
    untouched = restarted.get(finished.id)
    assert untouched is not None and untouched.state == "done"


def test_sqlite_job_store_uses_wal(tmp_path: Path) -> None:
    import sqlite3

    path = str(tmp_path / "jobs.db")
    SqliteIngestJobStore(path, max_retained=10)

    connection = sqlite3.connect(path)
    try:
        (mode,) = connection.execute("PRAGMA journal_mode").fetchone()
    finally:
        connection.close()
    assert mode == "wal"


def test_ingest_backlog_admits_within_budget_and_always_when_empty() -> None:
    backlog = IngestBacklog(max_bytes=100)

    assert backlog.try_reserve(150)  # empty: admits even an oversized upload
    assert not backlog.try_reserve(1)
    backlog.release(150)
    assert backlog.try_reserve(60)
    assert backlog.try_reserve(40)
    assert not backlog.try_reserve(1)
    assert backlog.pending_bytes == 100


def test_backlog_has_room_peeks_without_reserving() -> None:
    backlog = IngestBacklog(max_bytes=10, max_jobs=2)

    assert backlog.has_room(10)
    assert backlog.try_reserve(6)
    assert backlog.has_room(4) and not backlog.has_room(5)
    assert backlog.pending_bytes == 6  # peeking reserved nothing
    assert backlog.try_reserve(4)
    assert not backlog.has_room(0)  # the job cap is reached too


def test_jobs_keep_their_workspace_and_an_old_file_is_migrated(tmp_path: Path) -> None:
    import sqlite3

    path = str(tmp_path / "jobs.db")
    connection = sqlite3.connect(path)
    with connection:
        # The table as it was before workspaces.
        connection.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, filename TEXT NOT NULL, state TEXT NOT "
            "NULL, chunks_total INTEGER NOT NULL, chunks_done INTEGER NOT NULL, error TEXT, "
            "result_json TEXT, created_at_wall REAL NOT NULL)"
        )
        connection.execute(
            "INSERT INTO jobs VALUES ('old', 'a.txt', 'done', 1, 1, NULL, NULL, 1.0)"
        )
    connection.close()

    store = SqliteIngestJobStore(path, max_retained=10)
    old = store.get("old")
    assert old is not None and old.workspace == "" and old.state == "done"
    legal = store.create("b.txt", "legal")
    store.update(legal.id, state="done")
    reopened = SqliteIngestJobStore(path, max_retained=10).get(legal.id)
    assert reopened is not None and reopened.workspace == "legal"

    memory = IngestJobStore(max_retained=10)
    assert memory.create("c.txt", "legal").workspace == "legal"
    assert memory.create("d.txt").workspace == ""


def test_sqlite_jobs_keep_their_error_type_and_older_files_gain_the_column(
    tmp_path: Path,
) -> None:
    import sqlite3

    path = tmp_path / "jobs.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, filename TEXT NOT NULL, state TEXT NOT "
            "NULL, chunks_total INTEGER NOT NULL, chunks_done INTEGER NOT NULL, error TEXT, "
            "result_json TEXT, created_at_wall REAL NOT NULL, workspace TEXT NOT NULL "
            "DEFAULT '')"
        )
        conn.execute("INSERT INTO jobs VALUES ('old', 'a.pdf', 'done', 1, 1, NULL, NULL, 1.0, '')")
    store = SqliteIngestJobStore(path=str(path), max_retained=50)
    old = store.get("old")
    assert old is not None and old.error_type is None

    job = store.create("b.pdf")
    store.update(job.id, state="failed", error="Could not parse", error_type="document")
    reopened = SqliteIngestJobStore(path=str(path), max_retained=50).get(job.id)
    assert reopened is not None and reopened.error_type == "document"


def test_jobs_keep_what_started_them_and_older_files_read_as_uploads(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "jobs.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, filename TEXT NOT NULL, state TEXT NOT "
            "NULL, chunks_total INTEGER NOT NULL, chunks_done INTEGER NOT NULL, error TEXT, "
            "result_json TEXT, created_at_wall REAL NOT NULL, workspace TEXT NOT NULL "
            "DEFAULT '', error_type TEXT)"
        )
        conn.execute(
            "INSERT INTO jobs VALUES ('old', 'a.pdf', 'failed', 1, 1, 'x', NULL, 1.0, '', NULL)"
        )
    store = SqliteIngestJobStore(path=str(path), max_retained=50)
    old = store.get("old")
    assert old is not None and (old.kind, old.source_url, old.tags) == ("upload", None, None)

    job = store.create("p.html", kind="url", source_url="https://example.com/p", tags=("hr",))
    reopened = SqliteIngestJobStore(path=str(path), max_retained=50).get(job.id)
    assert reopened is not None
    assert (reopened.kind, reopened.source_url, reopened.tags) == (
        "url",
        "https://example.com/p",
        ("hr",),
    )
    memory = IngestJobStore(max_retained=10).create("r.txt", kind="reindex")
    assert memory.kind == "reindex" and memory.tags is None


def test_a_deleted_workspaces_finished_jobs_are_forgotten(tmp_path: Path) -> None:
    for store in (
        IngestJobStore(max_retained=10),
        SqliteIngestJobStore(path=str(tmp_path / "jobs.db"), max_retained=10),
    ):
        done = store.create("a.txt", "legal")
        store.update(done.id, state="done")
        running = store.create("b.txt", "legal")
        kept = store.create("c.txt", "")
        store.update(kept.id, state="done")

        assert store.delete_finished("legal") == 1
        assert store.get(done.id) is None
        # Running work is never dropped (the delete route refuses while there is any).
        assert store.get(running.id) is not None
        assert store.get(kept.id) is not None


def _finished(client: TestClient, job_id: str) -> dict[str, Any]:
    return wait_for_job(client, job_id)


def test_a_retry_never_replaces_an_upload_made_since_the_job_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_dependency_caches()
    app = hermetic_app(make_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    serving = {"body": b""}  # empty first: the job fails

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=serving["body"], headers={"content-type": "text/plain"})

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    monkeypatch.setattr("api.routes.documents_jobs.fetch_document", fake)
    with TestClient(app) as client:
        accepted = client.post(
            "/documents/from-url", json={"url": "https://example.com/page.txt"}
        ).json()
        assert _finished(client, accepted["job_id"])["state"] == "failed"
        # Someone uploads their own page.txt; then the old job's Retry is clicked.
        assert upload_and_wait(client, "page.txt", b"Intro\nmine")["state"] == "done"
        serving["body"] = b"Intro\nthe URL's"
        retried = client.post(f"/documents/jobs/{accepted['job_id']}/retry")

        assert retried.status_code == 409 and "replaced since" in retried.json()["detail"]
        text = client.get("/documents/page.txt/content").json()["chunks"][0]["text"]
        assert "mine" in text
    clear_dependency_caches()


def test_a_job_the_store_let_go_is_reported_as_forgotten() -> None:
    store = IngestJobStore(100)
    job = store.create("a.txt")
    owned: OwnedJobs[str] = OwnedJobs()
    owned.add(store, job.id, "a")
    forgotten: list[str] = []
    store._jobs.clear()  # noqa: SLF001 - evicted

    assert owned.running(on_forgotten=forgotten.append) == 0
    assert forgotten == ["a"]


def test_the_ingest_pool_has_ingest_workers_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import dependencies

    monkeypatch.setenv("INGEST_WORKERS", "5")
    dependencies.clear_dependency_caches()
    try:
        assert dependencies.get_ingest_executor()._max_workers == 5
    finally:
        dependencies.get_ingest_executor().shutdown(wait=False)
        dependencies.clear_dependency_caches()


def test_a_failed_job_is_counted_by_what_started_it() -> None:
    from prometheus_client import REGISTRY

    def failures(kind: str) -> float:
        value = REGISTRY.get_sample_value("docrag_ingest_job_failures_total", {"kind": kind})
        return value or 0.0

    before = failures("upload")
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as client:
        assert upload_and_wait(client, "empty.txt", b"   ")["state"] == "failed"
    assert failures("upload") == before + 1


def test_the_sqlite_job_store_keeps_its_cap_without_counting_each_insert(tmp_path: Any) -> None:
    from api.jobs import SqliteIngestJobStore

    store = SqliteIngestJobStore(str(tmp_path / "jobs.db"), 3)
    ids = []
    for index in range(6):
        job = store.create(f"f{index}.md")
        store.update(job.id, state="done")
        ids.append(job.id)
    kept = [job_id for job_id in ids if store.get(job_id) is not None]
    assert kept == ids[-3:] and store._rows == 3


def test_a_job_cancelled_while_queued_says_so() -> None:
    from api.ingest_jobs import finish_ingest_future

    updates: list[dict[str, Any]] = []
    store = SimpleNamespace(update=lambda job_id, **fields: updates.append(fields))
    future: Future[None] = Future()
    future.cancel()
    finish_ingest_future(future, lambda: None, store, "j1", cancelled=True)  # type: ignore[arg-type]
    assert updates[0]["error_type"] == "cancelled"


def test_a_cancelled_retry_is_no_longer_listed_as_retrying(tmp_path: Path) -> None:
    write(tmp_path / "a.txt", "A")
    recorder, clock = JobRecorder(), Clock()
    folder = retrying_watcher(tmp_path, recorder, clock)
    folder.scan_once()
    folder.scan_once()
    recorder.finish("job-1", "failed", "Qdrant is unavailable")
    folder.scan_once()
    clock.now += 10
    assert folder.scan_once()["indexed"] == ["a.txt"]
    recorder.finish("job-2", "failed", "Cancelled", cancelled=True)

    folder.scan_once()

    assert folder.status().retrying == []

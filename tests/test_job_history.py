"""What the job stores still hold once the cap on them (INGEST_JOBS_MAX_RETAINED) is met."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from api.jobs import IngestJobStore, JobStore, SqliteIngestJobStore

Make = Callable[[int], JobStore]


@pytest.fixture(params=["memory", "sqlite"])
def make(request: pytest.FixtureRequest, tmp_path: Path) -> Make:
    if request.param == "memory":
        return lambda cap: IngestJobStore(max_retained=cap)
    return lambda cap: SqliteIngestJobStore(str(tmp_path / "jobs.db"), max_retained=cap)


def _finished(store: JobStore, name: str, state: str) -> str:
    job = store.create(name)
    store.update(job.id, state=state)
    return job.id


def test_a_failed_job_is_still_listed_after_fifty_later_uploads(make: Make) -> None:
    store = make(50)
    failed = _finished(store, "broken.pdf", "failed")
    done = [_finished(store, f"ok-{n}.txt", "done") for n in range(60)]
    assert [job.id for job in store.list_finished("", failed_only=True)] == [failed]
    # The finished ones are capped as before (the newest of them kept).
    kept = [job.id for job in store.list_finished("", limit=500) if job.state == "done"]
    assert len(kept) <= 50 and kept[0] == done[-1] and done[0] not in kept


def test_failed_jobs_have_a_cap_of_their_own_and_go_oldest_first(make: Make) -> None:
    store = make(5)
    failed = [_finished(store, f"bad-{n}.pdf", "failed") for n in range(12)]
    done = _finished(store, "ok.txt", "done")
    store.create("next.txt")
    kept = [job.id for job in store.list_finished("", failed_only=True)]
    assert kept == failed[-5:][::-1]
    assert store.get(done) is not None  # not pushed out by the failures


def test_failures_never_push_out_a_job_in_flight(make: Make) -> None:
    store = make(4)
    running = [store.create(f"run-{n}.txt").id for n in range(3)]
    for n in range(20):
        store.update(_finished(store, f"bad-{n}.pdf", "failed"), error="no text")
        assert all(store.get(job_id) is not None for job_id in running), n


def test_the_sqlite_store_keeps_its_failures_over_a_restart(tmp_path: Path) -> None:
    path = str(tmp_path / "jobs.db")
    store = SqliteIngestJobStore(path, max_retained=3)
    failed = _finished(store, "bad.pdf", "failed")
    interrupted = store.create("cut-off.txt").id
    again = SqliteIngestJobStore(path, max_retained=3)
    for n in range(10):
        _finished(again, f"ok-{n}.txt", "done")
    assert {job.id for job in again.list_finished("", failed_only=True)} == {failed, interrupted}
    assert len(again.list_finished("", limit=99)) <= 6

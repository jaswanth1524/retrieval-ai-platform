"""AUTO_REINDEX_STALE (api/auto_reindex.py): stale documents brought up to date in the
background, a few jobs at a time."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api import ingest_service
from api.auto_reindex import StaleReindexer
from api.chunking import HeuristicTokenCounter
from api.document_ops import reindex_stale
from api.documents import DocumentError
from api.ingest_jobs import IngestQueue
from api.ingest_service import IngestService
from api.jobs import IngestBacklog, IngestJobStore
from api.qdrant_schema import CollectionSchemaError
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.settings import AppSettings
from api.workspace_target import WorkspaceTarget
from tests.factories import wait_until
from tests.routes_http.support import FakeEmbeddingProvider, make_settings


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=1)
    yield pool
    pool.shutdown(wait=True)


def _setup(
    tmp_path: Path, executor: ThreadPoolExecutor, **overrides: object
) -> tuple[VectorRepository, AppSettings, RawDocumentStore, IngestJobStore, list[str]]:
    settings = make_settings(raw_document_dir=str(tmp_path), auto_reindex_stale=True, **overrides)
    repository = VectorRepository(QdrantClient(":memory:"))
    store = RawDocumentStore(str(tmp_path), 0)
    counter = HeuristicTokenCounter()
    service = IngestService(repository, FakeEmbeddingProvider(), settings, counter)
    names = ["a.txt", "b.txt", "c.txt"]
    for name in names:
        content = f"Intro\n{name} alpha beta gamma".encode()
        service.ingest(name, content)
        store.save(name, content)
    return repository, settings, store, IngestJobStore(100), names


def _reindexer(
    repository: VectorRepository,
    current: AppSettings,
    store: RawDocumentStore,
    jobs: IngestJobStore,
    executor: ThreadPoolExecutor,
) -> StaleReindexer:
    counter = HeuristicTokenCounter()
    service = IngestService(repository, FakeEmbeddingProvider(), current, counter)
    queue = IngestQueue(jobs, executor, IngestBacklog(10_000_000), service)
    return StaleReindexer(
        current,
        repository,
        lambda: [WorkspaceTarget(current, store, queue)],
        jobs,
        counter,
    )


def _stale(repository: VectorRepository, settings: AppSettings) -> list[str]:
    from api.document_ops import staleness

    is_stale = staleness(settings, HeuristicTokenCounter())
    return sorted(
        name
        for name, meta in repository.filename_metadata(settings).items()
        if is_stale(name, meta)
    )


def test_stale_documents_are_reindexed_a_batch_at_a_time(
    tmp_path: Path, executor: ThreadPoolExecutor, caplog: pytest.LogCaptureFixture
) -> None:
    repository, settings, store, jobs, names = _setup(tmp_path, executor)
    # A chunk-setting change makes every document stale.
    current = settings.model_copy(update={"chunk_size_tokens": 30, "auto_reindex_batch": 2})
    assert _stale(repository, current) == names
    reindexer = _reindexer(repository, current, store, jobs, executor)

    caplog.set_level(logging.INFO, logger="api.audit")
    assert reindexer.run_once() == 2
    # Each background re-index leaves the audit line a user's re-index does, marked.
    audited = [r.audit for r in caplog.records if r.name == "api.audit"]  # type: ignore[attr-defined]
    assert [(a["event"], a["filename"], a["scheduled"]) for a in audited] == [
        ("document.reindex", "a.txt", True),
        ("document.reindex", "b.txt", True),
    ]
    # Its own two jobs are still counted until they finish: nothing more is queued.
    wait_until(lambda: len(_stale(repository, current)) == 1)
    assert reindexer.run_once() == 1
    wait_until(lambda: _stale(repository, current) == [])
    assert reindexer.run_once() == 0


def test_nothing_is_queued_before_the_token_counter_has_loaded(
    tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    repository, settings, store, jobs, _ = _setup(tmp_path, executor)
    current = settings.model_copy(update={"chunk_size_tokens": 30})
    reindexer = _reindexer(repository, current, store, jobs, executor)

    class Loading(HeuristicTokenCounter):
        mode = "unknown"  # type: ignore[assignment]

    reindexer._token_counter = Loading()  # noqa: SLF001
    assert reindexer.run_once() == 0


def test_an_incompatible_workspace_is_skipped_and_named_once(
    tmp_path: Path, executor: ThreadPoolExecutor, caplog: pytest.LogCaptureFixture
) -> None:
    repository, settings, store, jobs, _ = _setup(tmp_path, executor)
    current = settings.model_copy(update={"chunk_size_tokens": 30})
    reindexer = _reindexer(repository, current, store, jobs, executor)

    def refuse(*args: object, **kwargs: object) -> None:
        raise CollectionSchemaError("built for another embedding setup")

    repository.ensure_writable = refuse  # type: ignore[method-assign]
    caplog.set_level(logging.WARNING, logger="api.auto_reindex")

    assert reindexer.run_once() == 0
    assert reindexer.run_once() == 0
    assert sum("Not re-indexing" in record.getMessage() for record in caplog.records) == 1


def test_the_background_loop_runs_a_pass_and_stops(
    tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    repository, settings, store, jobs, _ = _setup(tmp_path, executor)
    current = settings.model_copy(update={"chunk_size_tokens": 30})
    reindexer = _reindexer(repository, current, store, jobs, executor)
    reindexer.start()
    try:
        wait_until(lambda: _stale(repository, current) == [])
    finally:
        reindexer.stop()


def test_an_incomplete_document_is_repaired_from_its_original(
    tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    from qdrant_client import models

    from api.corpus import bump_corpus_generation

    repository, settings, store, jobs, _ = _setup(tmp_path, executor)
    client = repository._client  # noqa: SLF001
    content = b"Intro\n" + " ".join(f"Sentence number {n} is here." for n in range(40)).encode()
    service = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())
    service.ingest("long.txt", content)
    store.save("long.txt", content)
    whole = repository.filename_metadata(settings)["long.txt"].chunk_count
    points, _ = client.scroll(
        settings.qdrant_collection,
        scroll_filter=models.Filter(
            must=[models.FieldCondition(key="filename", match=models.MatchValue(value="long.txt"))]
        ),
        limit=1,
    )
    client.delete(
        settings.qdrant_collection, points_selector=models.PointIdsList(points=[points[0].id])
    )
    bump_corpus_generation(["long.txt"], collection=settings.qdrant_collection)
    assert repository.filename_metadata(settings)["long.txt"].incomplete

    reindexer = _reindexer(repository, settings, store, jobs, executor)
    assert reindexer.run_once() == 1
    wait_until(lambda: not repository.filename_metadata(settings)["long.txt"].incomplete)
    assert repository.filename_metadata(settings)["long.txt"].chunk_count == whole


def test_documents_that_fail_for_good_wait_for_a_new_original(
    tmp_path: Path,
    executor: ThreadPoolExecutor,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository, settings, store, jobs, _ = _setup(tmp_path, executor)
    # The first two (by name) can no longer be parsed.
    unreadable = {"a.txt", "b.txt"}
    parse = ingest_service.parse_with_limit

    def parse_unless_unreadable(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in unreadable:
            raise DocumentError(f"'{name}' can't be read.")
        return parse(name, *args, **kwargs)

    monkeypatch.setattr(ingest_service, "parse_with_limit", parse_unless_unreadable)
    current = settings.model_copy(update={"chunk_size_tokens": 30, "auto_reindex_batch": 2})
    reindexer = _reindexer(repository, current, store, jobs, executor)
    caplog.set_level(logging.WARNING, logger="api.auto_reindex")

    assert reindexer.run_once() == 2
    wait_until(lambda: reindexer._running() == 0)  # noqa: SLF001
    # They failed as documents: passed over, so c.txt gets its turn instead of
    # a.txt and b.txt being queued again every pass.
    assert reindexer.run_once() == 1
    wait_until(lambda: _stale(repository, current) == ["a.txt", "b.txt"])
    assert reindexer.run_once() == 0
    assert sum("until its original changes" in r.getMessage() for r in caplog.records) == 2

    unreadable.clear()
    assert reindexer.run_once() == 0  # the same file: nothing says it reads now
    os.utime(tmp_path / "a.txt", (1, 1))  # put in place again
    assert reindexer.run_once() == 1
    wait_until(lambda: _stale(repository, current) == ["b.txt"])


def test_other_failures_are_retried_after_a_growing_backoff(tmp_path: Path) -> None:
    from api.auto_reindex import (
        FAILURE_BACKOFF_SECONDS,
        MAX_FAILURE_BACKOFF_SECONDS,
        _QueuedJob,
    )

    now = [1000.0]
    store = RawDocumentStore(str(tmp_path), 0)
    store.save("a.txt", b"Intro\nalpha")
    reindexer = StaleReindexer(
        make_settings(raw_document_dir=str(tmp_path)),
        VectorRepository(QdrantClient(":memory:")),
        list,
        IngestJobStore(10),
        HeuristicTokenCounter(),
        clock=lambda: now[0],
    )
    queued = _QueuedJob("", "a.txt", store.identity("a.txt"))
    skip = reindexer._held_back("", store)  # noqa: SLF001

    reindexer._note_outcome(queued, "failed", "server", "Qdrant went away")  # noqa: SLF001
    assert skip("a.txt")
    now[0] += FAILURE_BACKOFF_SECONDS
    assert not skip("a.txt")
    reindexer._note_outcome(queued, "failed", "server", "again")  # noqa: SLF001
    now[0] += FAILURE_BACKOFF_SECONDS
    assert skip("a.txt")  # twice as long the second time
    now[0] += FAILURE_BACKOFF_SECONDS
    assert not skip("a.txt")
    for _ in range(10):
        reindexer._note_outcome(queued, "failed", "server", "again")  # noqa: SLF001
    now[0] += MAX_FAILURE_BACKOFF_SECONDS
    assert not skip("a.txt")  # capped
    # A cancelled job or a success forgets the failures.
    reindexer._note_outcome(queued, "failed", "server", "again")  # noqa: SLF001
    reindexer._note_outcome(queued, "done", None, None)  # noqa: SLF001
    assert not skip("a.txt")


def test_the_reindexer_backs_off_a_document_whose_job_was_evicted(
    tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    settings = make_settings(raw_document_dir=str(tmp_path), auto_reindex_stale=True)
    repository = VectorRepository(QdrantClient(":memory:"))
    store = RawDocumentStore(str(tmp_path), 0)
    counter = HeuristicTokenCounter()
    service = IngestService(repository, FakeEmbeddingProvider(), settings, counter)
    service.ingest("a.txt", b"Intro\nalpha beta")
    store.save("a.txt", b"Intro\nalpha beta")
    current = settings.model_copy(update={"chunk_size_tokens": 30})
    jobs = IngestJobStore(100)
    pool = IngestQueue(
        jobs,
        executor,
        IngestBacklog(10_000_000),
        IngestService(repository, FakeEmbeddingProvider(), current, counter),
    )
    reindexer = StaleReindexer(
        current, repository, lambda: [WorkspaceTarget(current, store, pool)], jobs, counter
    )
    # Never runs: the queue's executor is busy, and its job is evicted before it ends.
    blocker = threading.Event()
    executor.submit(blocker.wait)
    try:
        assert reindexer.run_once() == 1
        jobs._jobs.clear()  # noqa: SLF001
        assert reindexer.run_once() == 0  # held back, not queued again at once
    finally:
        blocker.set()


def test_a_stale_document_with_no_original_is_named(
    tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    settings = make_settings(raw_document_dir=str(tmp_path))
    repository = VectorRepository(QdrantClient(":memory:"))
    counter = HeuristicTokenCounter()
    IngestService(repository, FakeEmbeddingProvider(), settings, counter).ingest(
        "a.txt", b"Intro\nalpha"
    )
    current = settings.model_copy(update={"chunk_size_tokens": 30})
    queue = IngestQueue(
        IngestJobStore(100),
        executor,
        IngestBacklog(10_000_000),
        IngestService(repository, FakeEmbeddingProvider(), current, counter),
    )

    outcome = reindex_stale(repository, current, queue, RawDocumentStore(str(tmp_path), 0), counter)

    assert outcome.jobs == [] and outcome.no_original == ["a.txt"]

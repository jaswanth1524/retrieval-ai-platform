"""AUTO_REINDEX_STALE's pace: the next documents are queued as the ones before finish,
not at the next pass a minute later."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from api.auto_reindex import StaleReindexer
from api.chunking import HeuristicTokenCounter
from api.document_ops import staleness
from api.ingest_jobs import IngestQueue
from api.ingest_service import IngestService
from api.jobs import IngestBacklog, IngestJob, IngestJobStore
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.settings import AppSettings
from api.workspace_target import WorkspaceTarget
from tests.factories import wait_until
from tests.routes_http.support import FakeEmbeddingProvider, make_settings

NAMES = [f"doc{n:02}.txt" for n in range(12)]


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=2)
    yield pool
    pool.shutdown(wait=True)


class Jobs(IngestJobStore):
    """Counts the re-indexes asked for by name, and the most under way at once."""

    def __init__(self) -> None:
        super().__init__(1000)
        self.asked: Counter[str] = Counter()
        self.most = 0

    def create(self, filename: str, workspace: str = "", **details: object) -> IngestJob:
        self.asked[filename] += 1
        job = super().create(filename, workspace, **details)  # type: ignore[arg-type]
        self.most = max(self.most, len(self.list_active(workspace)))
        return job


class Stack:
    def __init__(self, tmp_path: Path, executor: ThreadPoolExecutor) -> None:
        before = make_settings(raw_document_dir=str(tmp_path), auto_reindex_stale=True)
        self.repository = VectorRepository(QdrantClient(":memory:"))
        self.store = RawDocumentStore(str(tmp_path), 0)
        counter = HeuristicTokenCounter()
        service = IngestService(self.repository, FakeEmbeddingProvider(), before, counter)
        for name in NAMES:
            content = f"Intro\n{name} alpha beta gamma".encode()
            service.ingest(name, content)
            self.store.save(name, content)
        # A chunk-setting change: every document is out of date.
        self.settings: AppSettings = before.model_copy(
            update={"chunk_size_tokens": 30, "auto_reindex_batch": 2}
        )
        self.jobs = Jobs()
        self.backlog = IngestBacklog(10_000_000)
        service = IngestService(self.repository, FakeEmbeddingProvider(), self.settings, counter)
        queue = IngestQueue(self.jobs, executor, self.backlog, service)
        self.reindexer = StaleReindexer(
            self.settings,
            self.repository,
            lambda: [WorkspaceTarget(self.settings, self.store, queue)],
            self.jobs,
            counter,
            interval=3600.0,  # one pass in the whole test
        )

    def stale(self) -> list[str]:
        is_stale = staleness(self.settings, HeuristicTokenCounter())
        listed = self.repository.filename_metadata(self.settings)
        return sorted(name for name, meta in listed.items() if is_stale(name, meta))


@pytest.fixture
def stack(tmp_path: Path, executor: ThreadPoolExecutor) -> Iterator[Stack]:
    built = Stack(tmp_path, executor)
    yield built
    built.reindexer.stop()


def test_every_stale_document_is_done_in_one_go_a_batch_at_a_time(stack: Stack) -> None:
    stack.reindexer.start()
    wait_until(lambda: stack.stale() == [])
    assert stack.jobs.asked == Counter(NAMES)
    assert stack.jobs.most <= 2


def test_what_fails_or_is_cancelled_is_not_asked_for_again_in_the_same_go(stack: Stack) -> None:
    stack.store.save(NAMES[0], b"\x00\x01\x02\x03" * 64)  # no longer readable
    create = stack.jobs.create

    def cancel_the_second(filename: str, workspace: str = "", **details: object) -> IngestJob:
        job = create(filename, workspace, **details)
        if filename == NAMES[1]:
            stack.jobs.update(job.id, state="failed", error="Cancelled.", error_type="cancelled")
        return job

    stack.jobs.create = cancel_the_second  # type: ignore[method-assign]
    stack.reindexer.start()
    wait_until(lambda: not set(stack.stale()) & set(NAMES[2:]))
    time.sleep(0.3)
    assert set(stack.jobs.asked.values()) == {1}


def test_an_upload_waiting_goes_first(stack: Stack) -> None:
    assert stack.backlog.try_reserve(10)  # an upload is in the queue ...
    try:
        stack.reindexer.start()
        wait_until(lambda: sum(stack.jobs.asked.values()) == 2)
        time.sleep(0.8)
        # ... so the first two finish and nothing more is put in front of the next one.
        assert sum(stack.jobs.asked.values()) == 2
    finally:
        stack.backlog.release(10)
    wait_until(lambda: stack.stale() == [])


def test_it_stops_at_once_while_documents_remain(stack: Stack) -> None:
    assert stack.backlog.try_reserve(10)
    stack.reindexer.start()
    wait_until(lambda: sum(stack.jobs.asked.values()) == 2)
    started = time.monotonic()
    stack.reindexer.stop()
    assert time.monotonic() - started < 2
    stack.backlog.release(10)
    assert stack.stale() != []

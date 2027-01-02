"""URL_REFRESH_INTERVAL_MINUTES (api/url_refresh.py): fetched documents checked again in
the background, conditionally, a few per pass."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from qdrant_client import QdrantClient

from api.chunking import HeuristicTokenCounter
from api.corpus import bump_corpus_generation, corpus_generation
from api.dependencies import clear_dependency_caches
from api.documents import DocumentSource
from api.ingest_jobs import IngestQueue
from api.ingest_service import IngestService
from api.jobs import IngestBacklog, IngestJobStore
from api.repository import VectorRepository
from api.settings import AppSettings
from api.startup import loops, targets
from api.url_fetch import FetchedDocument, UrlFetchError, fetch_document, fetch_slots
from api.url_refresh import UrlRefresher
from api.workspace_target import WorkspaceTarget
from tests.factories import make_test_settings, nothing_indexing, wait_until
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    wait_for_job,
)
from tests.test_ingestion import FakeEmbeddingProvider as IngestionEmbeddings
from tests.test_ingestion import make_chunk, make_embedding
from tests.test_ingestion import make_settings as ingestion_settings
from tests.test_url_fetch import resolver, transport


class Remote:
    """Fake fetch_document: a page per URL, with an ETag, and what was asked."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[bytes, str]] = {}
        self.asked: list[tuple[str, str | None]] = []
        self.fail: set[str] = set()

    def __call__(self, url: str, settings: AppSettings, **kwargs: Any) -> FetchedDocument:
        self.asked.append((url, kwargs.get("etag")))
        if url in self.fail:
            raise UrlFetchError("The server answered 500.")
        body, etag = self.pages[url]
        if kwargs.get("etag") == etag:
            return FetchedDocument(kwargs["filename"], b"", url, etag=etag, not_modified=True)
        return FetchedDocument(kwargs["filename"], body, url, etag=etag)


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=1)
    yield pool
    pool.shutdown(wait=True)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _setup(
    executor: ThreadPoolExecutor, **overrides: object
) -> tuple[VectorRepository, AppSettings, Remote, UrlRefresher, Clock, IngestJobStore]:
    settings = make_settings(url_ingest_enabled=True, url_refresh_interval_minutes=60, **overrides)
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())
    remote = Remote()
    for name in ("a.txt", "b.txt", "c.txt"):
        url = f"https://example.com/{name}"
        remote.pages[url] = (f"Intro\n{name} first".encode(), '"v1"')
        service.ingest(
            name,
            remote.pages[url][0],
            uploaded_at=1000.0,
            source=DocumentSource(url, '"v1"'),
        )
    service.ingest("uploaded.txt", b"Intro\nnot fetched", uploaded_at=1000.0)
    jobs = IngestJobStore(100)
    queue = IngestQueue(jobs, executor, IngestBacklog(10_000_000), service)
    clock = Clock(1000.0)
    refresher = UrlRefresher(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, None, queue)],
        fetch=remote,
        clock=clock,
    )
    return repository, settings, remote, refresher, clock, jobs


def _text(repository: VectorRepository, settings: AppSettings, name: str) -> str:
    return " ".join(str(chunk["text"]) for chunk in repository.chunks_for_filename(settings, name))


def test_nothing_is_fetched_before_the_interval_has_passed(executor: ThreadPoolExecutor) -> None:
    _, _, remote, refresher, clock, _ = _setup(executor)
    clock.now = 1000.0 + 59 * 60
    assert sum(refresher.run_once().values()) == 0
    assert remote.asked == []


def test_due_documents_are_asked_conditionally_a_batch_at_a_time(
    executor: ThreadPoolExecutor,
) -> None:
    repository, settings, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=2)
    remote.pages["https://example.com/b.txt"] = (b"Intro\nb.txt edited", '"v2"')
    clock.now = 1000.0 + 61 * 60

    first = refresher.run_once()
    # Unchanged checks cost no indexing: they don't use up the batch of 2.
    assert first == {"unchanged": 2, "queued": 1, "failed": 0, "deferred": 0}
    # The etag stored with each document went with the request; the upload wasn't asked.
    assert remote.asked == [
        ("https://example.com/a.txt", '"v1"'),
        ("https://example.com/b.txt", '"v1"'),
        ("https://example.com/c.txt", '"v1"'),
    ]
    wait_until(lambda: "edited" in _text(repository, settings, "b.txt"))
    wait_until(nothing_indexing)

    # Everything was checked this hour: nothing more until the next.
    assert sum(refresher.run_once().values()) == 0
    clock.now += 61 * 60
    assert sum(refresher.run_once().values()) == 3


def test_changed_documents_still_stop_at_the_batch(executor: ThreadPoolExecutor) -> None:
    _, _, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=1)
    for name in ("a.txt", "b.txt", "c.txt"):
        remote.pages[f"https://example.com/{name}"] = (f"Intro\n{name} edited".encode(), '"v2"')
    clock.now = 1000.0 + 61 * 60
    assert refresher.run_once()["queued"] == 1
    # The two left for a later pass are what the overdue gauge reports.
    assert REGISTRY.get_sample_value("docrag_url_refresh_overdue") == 2


def test_a_failed_fetch_waits_for_the_next_interval(
    executor: ThreadPoolExecutor, caplog: pytest.LogCaptureFixture
) -> None:
    _, _, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=10)
    remote.fail.add("https://example.com/a.txt")
    clock.now = 1000.0 + 61 * 60
    caplog.set_level(logging.WARNING, logger="api.url_refresh")

    assert refresher.run_once()["failed"] == 1
    assert "Scheduled refresh of a.txt failed" in caplog.text
    assert sum(refresher.run_once().values()) == 0


def test_busy_fetch_slots_defer_the_check_to_the_next_pass(executor: ThreadPoolExecutor) -> None:
    _, _, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=10)
    clock.now = 1000.0 + 61 * 60
    held = 0
    while fetch_slots.acquire(blocking=False):
        held += 1
    try:
        # The first deferral ends the pass: the others would wait for the same slot.
        assert refresher.run_once() == {"unchanged": 0, "queued": 0, "failed": 0, "deferred": 1}
    finally:
        for _ in range(held):
            fetch_slots.release()
    assert remote.asked == []
    assert refresher.run_once()["unchanged"] == 3


def test_the_loop_starts_and_stops(executor: ThreadPoolExecutor) -> None:
    _, settings, remote, _, _, _ = _setup(executor)
    repository = VectorRepository(QdrantClient(":memory:"))
    refresher = UrlRefresher(settings, repository, lambda: [], fetch=remote, interval=0.01)
    refresher.start()
    refresher.stop()
    assert remote.asked == []


def test_the_app_starts_the_refresher_only_when_url_ingest_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import api.main
    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app

    started: list[AppSettings] = []

    class Recorded:
        def request_stop(self) -> None:
            pass

        def stop(self) -> None:
            started.append(None)  # type: ignore[arg-type]

    def fake_start(settings: AppSettings) -> Recorded:
        started.append(settings)
        return Recorded()

    monkeypatch.setattr(api.main, "start_url_refresher", fake_start)
    for enabled, expected in ((False, 0), (True, 2)):
        clear_dependency_caches()
        settings = make_settings(url_ingest_enabled=enabled, url_refresh_interval_minutes=5)
        monkeypatch.setattr(api.main, "get_app_settings", lambda s=settings: s)
        started.clear()
        with TestClient(hermetic_app(settings, QdrantClient(":memory:"))):
            pass
        assert len(started) == expected
    clear_dependency_caches()


def test_start_url_refresher_covers_every_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.main
    from api.dependencies import clear_dependency_caches

    clear_dependency_caches()
    settings = make_settings(url_ingest_enabled=True, url_refresh_interval_minutes=5)
    monkeypatch.setattr(api.main, "get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    monkeypatch.setattr(UrlRefresher, "start", lambda self: None)
    monkeypatch.setattr(loops, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(loops, "get_token_counter", HeuristicTokenCounter)
    monkeypatch.setattr(loops, "get_embedding_provider", FakeEmbeddingProvider)
    monkeypatch.setattr(targets, "get_embedding_provider", FakeEmbeddingProvider)
    refresher = loops.start_url_refresher(settings)
    refreshed = refresher._targets()  # noqa: SLF001
    assert [target.settings.qdrant_collection for target in refreshed] == [
        settings.qdrant_collection
    ]
    monkeypatch.undo()
    clear_dependency_caches()


def _finished(jobs: IngestJobStore, count: int) -> list[Any]:
    wait_until(lambda: len(jobs.list_finished("")) >= count)
    return jobs.list_finished("")


def test_a_document_deleted_while_its_refresh_was_fetched_stays_deleted(
    executor: ThreadPoolExecutor,
) -> None:
    repository, settings, remote, refresher, clock, jobs = _setup(executor, url_refresh_batch=1)
    remote.pages["https://example.com/a.txt"] = (b"Intro\na.txt edited", '"v2"')

    def fetch_then_delete(url: str, given: AppSettings, **kwargs: Any) -> FetchedDocument:
        fetched = remote(url, given, **kwargs)
        repository.delete_filename(settings, "a.txt")  # the user's DELETE lands meanwhile
        return fetched

    refresher._fetch = fetch_then_delete
    clock.now = 1000.0 + 61 * 60
    assert refresher.run_once()["queued"] == 1
    # The two left for a later pass are what the overdue gauge reports.
    assert REGISTRY.get_sample_value("docrag_url_refresh_overdue") == 2
    (job,) = _finished(jobs, 1)
    assert job.state == "failed"
    assert "changed or deleted while its refresh was being fetched" in str(job.error)
    assert repository.document_metadata(settings, "a.txt") is None


def test_an_upload_landing_during_the_fetch_is_not_overwritten(
    executor: ThreadPoolExecutor,
) -> None:
    repository, settings, remote, refresher, clock, jobs = _setup(executor, url_refresh_batch=1)
    remote.pages["https://example.com/a.txt"] = (b"Intro\na.txt from the url", '"v2"')
    uploader = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())

    def fetch_then_upload(url: str, given: AppSettings, **kwargs: Any) -> FetchedDocument:
        fetched = remote(url, given, **kwargs)
        uploader.ingest("a.txt", b"Intro\na.txt uploaded by hand")
        return fetched

    refresher._fetch = fetch_then_upload
    clock.now = 1000.0 + 61 * 60
    refresher.run_once()
    (job,) = _finished(jobs, 1)
    assert job.state == "failed"
    assert "uploaded by hand" in _text(repository, settings, "a.txt")


def test_new_validators_on_the_same_bytes_are_stored_without_reindexing(
    executor: ThreadPoolExecutor,
) -> None:
    repository, settings, remote, refresher, clock, jobs = _setup(executor, url_refresh_batch=1)
    url = "https://example.com/a.txt"
    remote.pages[url] = (remote.pages[url][0], '"v2"')  # a CDN re-stamping the same page
    clock.now = 1000.0 + 61 * 60

    assert refresher.run_once()["queued"] == 1
    (job,) = _finished(jobs, 1)
    assert job.state == "done" and job.result is not None and job.result["unchanged"] is True
    meta = repository.document_metadata(settings, "a.txt")
    assert meta is not None and meta.source_etag == '"v2"' and meta.source_url == url
    # The next check sends the new ETag, so it is a 304 (b and c were checked
    # alongside: unchanged checks don't use up the batch).
    clock.now += 61 * 60
    assert refresher.run_once() == {"unchanged": 3, "queued": 0, "failed": 0, "deferred": 0}
    assert (url, '"v2"') in remote.asked[-3:]


def test_no_fetch_while_a_batch_of_its_own_jobs_is_still_indexing(
    executor: ThreadPoolExecutor,
) -> None:
    import threading

    _, _, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=1)
    for name in ("a.txt", "b.txt"):
        remote.pages[f"https://example.com/{name}"] = (f"Intro\n{name} edited".encode(), '"v2"')
    release = threading.Event()
    executor.submit(release.wait, 10)  # the one worker is busy: the job stays queued
    clock.now = 1000.0 + 61 * 60
    try:
        assert refresher.run_once()["queued"] == 1
        assert sum(refresher.run_once().values()) == 0
        assert len(remote.asked) == 1
    finally:
        release.set()


def _metadata(repository: VectorRepository, settings: AppSettings, name: str) -> Any:
    meta = repository.document_metadata(settings, name)
    assert meta is not None
    return meta


def test_a_failing_document_waits_twice_as_long_after_each_failure(
    executor: ThreadPoolExecutor,
) -> None:
    from api.url_refresh_state import MemoryRefreshStateStore

    _, settings, remote, _, clock, jobs = _setup(executor, url_refresh_batch=10)
    repository = VectorRepository(QdrantClient(":memory:"))
    service = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())
    url = "https://example.com/flaky.txt"
    remote.pages[url] = (b"Intro\nflaky", '"v1"')
    service.ingest("flaky.txt", b"Intro\nflaky", uploaded_at=1000.0, source=DocumentSource(url))
    remote.fail.add(url)
    state = MemoryRefreshStateStore()
    queue = IngestQueue(jobs, executor, IngestBacklog(10_000_000), service)
    refresher = UrlRefresher(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, None, queue)],
        fetch=remote,
        clock=clock,
        state=state,
    )
    hour = 60 * 60.0
    clock.now = 1000.0 + hour
    assert refresher.run_once()["failed"] == 1
    # One failure: twice the interval before the next check.
    clock.now += hour
    assert sum(refresher.run_once().values()) == 0
    clock.now += hour
    assert refresher.run_once()["failed"] == 1
    assert state.get_all(settings.qdrant_collection)["flaky.txt"].failures == 2
    # Two in a row: four times. A success resets it.
    clock.now += 3 * hour
    assert sum(refresher.run_once().values()) == 0
    remote.fail.clear()
    clock.now += hour
    assert refresher.run_once()["queued"] == 1
    assert state.get_all(settings.qdrant_collection)["flaky.txt"].failures == 0


def test_a_documents_own_interval_and_never(executor: ThreadPoolExecutor) -> None:
    repository, settings, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=10)
    a = _metadata(repository, settings, "a.txt")
    b = _metadata(repository, settings, "b.txt")
    repository.set_source_details(settings, "a.txt", a.source_etag, None, 0)
    repository.set_source_details(settings, "b.txt", b.source_etag, None, 10)
    # The listing is cached; the route bumps the generation after a change like this.
    bump_corpus_generation(["a.txt", "b.txt"], collection=settings.qdrant_collection)
    # Eleven minutes on: b's own 10 minutes have passed, the server's hour hasn't.
    clock.now = 1000.0 + 11 * 60
    assert refresher.run_once()["unchanged"] == 1
    assert [url for url, _ in remote.asked] == ["https://example.com/b.txt"]
    # A day on: c is due on the server's interval; a (0) never is.
    clock.now += 24 * 60 * 60
    refresher.run_once()
    assert "https://example.com/a.txt" not in [url for url, _ in remote.asked]
    assert "https://example.com/c.txt" in [url for url, _ in remote.asked]


def test_the_check_times_survive_a_restart_in_the_state_file(
    executor: ThreadPoolExecutor, tmp_path: Any
) -> None:
    from api.url_refresh_state import SqliteRefreshStateStore

    repository, settings, remote, _, clock, jobs = _setup(executor, url_refresh_batch=10)
    path = str(tmp_path / "state.db")
    service = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())
    queue = IngestQueue(jobs, executor, IngestBacklog(10_000_000), service)

    def refresher() -> UrlRefresher:
        return UrlRefresher(
            settings,
            repository,
            lambda: [WorkspaceTarget(settings, None, queue)],
            fetch=remote,
            clock=clock,
            state=SqliteRefreshStateStore(path),
        )

    clock.now = 1000.0 + 61 * 60
    assert refresher().run_once()["unchanged"] == 3
    # Restarted ten minutes later: checked ten minutes ago, not an hour past upload.
    clock.now += 10 * 60
    assert sum(refresher().run_once().values()) == 0
    # A deleted document's row goes, and a workspace no longer listed loses all of its.
    repository.delete_filename(settings, "a.txt")
    bump_corpus_generation(["a.txt"], collection=settings.qdrant_collection)
    refresher().run_once()
    assert set(SqliteRefreshStateStore(path).get_all(settings.qdrant_collection)) == {
        "b.txt",
        "c.txt",
    }
    UrlRefresher(settings, repository, lambda: [], state=SqliteRefreshStateStore(path)).run_once()
    assert SqliteRefreshStateStore(path).get_all(settings.qdrant_collection) == {}


def test_a_page_that_changes_into_something_unreadable_backs_off(
    executor: ThreadPoolExecutor,
) -> None:
    from api.url_refresh_state import MemoryRefreshStateStore

    repository, settings, remote, _, clock, jobs = _setup(executor, url_refresh_batch=10)
    service = IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter())
    queue = IngestQueue(jobs, executor, IngestBacklog(10_000_000), service)
    state = MemoryRefreshStateStore()
    refresher = UrlRefresher(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, None, queue)],
        fetch=remote,
        clock=clock,
        state=state,
    )
    url = "https://example.com/a.txt"
    remote.pages[url] = (b"\x00\x01\x02\x03" * 64, '"v2"')  # fetched, then fails to parse
    hour = 60 * 60.0
    clock.now = 1000.0 + hour + 60

    assert refresher.run_once()["queued"] == 1
    wait_until(lambda: refresher._running() == 0)  # noqa: SLF001
    wait_until(nothing_indexing)
    assert state.get_all(settings.qdrant_collection)["a.txt"].failures == 1
    assert state.get_all(settings.qdrant_collection)["a.txt"].last_outcome == "failed"
    # Not fetched (and parsed, and failed) again an hour later: twice the interval.
    asked = len(remote.asked)
    clock.now += hour
    refresher.run_once()
    assert ("https://example.com/a.txt", '"v1"') not in remote.asked[asked:]
    clock.now += hour
    refresher.run_once()
    assert ("https://example.com/a.txt", '"v1"') in remote.asked[asked:]


def test_a_page_that_never_indexes_is_asked_for_less_and_less_and_told_about_once(
    executor: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 47: queuing it reset the count, so it was fetched at every interval for good,
    with a notification each time."""

    _, _, remote, refresher, clock, _ = _setup(executor, url_refresh_batch=10)
    told: list[str] = []
    monkeypatch.setattr("api.url_refresh.notify", lambda event, text: told.append(text))
    url = "https://example.com/a.txt"
    remote.pages[url] = (b"\x00\x01\x02\x03" * 64, '"v2"')
    for _ in range(24):
        clock.now += 60 * 60.0
        refresher.run_once()
        wait_until(lambda: refresher._running() == 0)  # noqa: SLF001
        wait_until(nothing_indexing)

    assert len([asked for asked, _ in remote.asked if asked == url]) == 4  # hours 1, 3, 7, 15
    assert len(told) == 1 and "3 times in a row" in told[0]


def _job_finished(client: TestClient, job_id: str) -> dict[str, Any]:
    return wait_for_job(client, job_id)


def test_the_same_bytes_under_a_new_etag_keep_the_answer_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_dependency_caches()
    settings = make_settings(url_ingest_enabled=True)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    etag = {"value": '"v1"'}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"Intro\nthe same page",
            headers={"content-type": "text/plain", "etag": etag["value"]},
        )

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    with TestClient(app) as client:
        url = {"url": "https://example.com/page.txt"}
        first = client.post("/documents/from-url", json=url).json()
        assert _job_finished(client, first["job_id"])["state"] == "done"
        client.get("/documents")  # the listing is cached now
        before = corpus_generation(settings.qdrant_collection)

        etag["value"] = '"v2"'
        refreshed = client.post("/documents/page.txt/refresh")
        assert refreshed.status_code == 202, refreshed.text
        assert _job_finished(client, refreshed.json()["job_id"])["unchanged"] is True
        assert corpus_generation(settings.qdrant_collection) == before
        settings_change = client.patch(
            "/documents/page.txt/refresh-settings", json={"refresh_minutes": 90}
        )
        assert settings_change.status_code == 200
        assert corpus_generation(settings.qdrant_collection) == before
        # The listing shows the change all the same.
        assert client.get("/documents").json()["url_refresh"]["page.txt"]["refresh_minutes"] == 90
    clear_dependency_caches()


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_a_failed_url_jobs_retry_keeps_its_refresh_interval(
    store_kind: str, tmp_path: object
) -> None:
    from pathlib import Path
    from types import SimpleNamespace
    from typing import Any, cast

    from api.document_ops import enqueue_refetched
    from api.jobs import IngestJobStore, SqliteIngestJobStore
    from api.url_fetch import FetchedDocument

    store = (
        IngestJobStore(10)
        if store_kind == "memory"
        else SqliteIngestJobStore(str(Path(str(tmp_path)) / "jobs.db"), 10)
    )
    created = store.create(
        "page.html", kind="url", source_url="https://example.com/page", refresh_minutes=90
    )
    job = store.get(created.id)
    assert job is not None and job.refresh_minutes == 90

    sent: dict[str, Any] = {}

    def enqueue(**fields: Any) -> object:
        sent.update(fields)
        return object()

    queue = SimpleNamespace(
        enqueue=enqueue, ingest_service=SimpleNamespace(settings=make_test_settings())
    )
    fetched = FetchedDocument("page.html", b"<p>page</p>", "https://example.com/page")
    enqueue_refetched(
        job, cast(Any, None), make_test_settings(), cast(Any, queue), None, fetched, None
    )
    assert sent["source"].refresh_minutes == 90


def _stored_refresh_minutes(client: QdrantClient, collection: str) -> set[object]:
    records, _ = client.scroll(collection_name=collection, with_payload=True, limit=100)
    return {(record.payload or {}).get("source_refresh_minutes") for record in records}


def _ingest(repository, settings, refresh: int | None, carry: bool, text: str) -> None:  # type: ignore[no-untyped-def]
    from api.ingestion import ingest_chunks

    chunk = replace(
        make_chunk(text=text),
        source_url="https://example.com/a",
        source_refresh_minutes=refresh,
    )
    ingest_chunks(
        repository,
        settings,
        [chunk],
        IngestionEmbeddings([make_embedding()]),
        carry_tags=True,
        carry_refresh=carry,
    )


def test_a_refresh_in_flight_keeps_the_interval_stored_now() -> None:
    settings = ingestion_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    _ingest(repository, settings, 60, False, "first")
    # PATCH .../refresh-settings while a refresh that read 60 was fetching.
    repository.set_source_details(settings, "guide.md", None, None, 1440)

    _ingest(repository, settings, 60, True, "second")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {1440}

    # A caller that sets the interval itself still sets it.
    _ingest(repository, settings, 30, False, "third")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {30}


def test_a_carried_interval_from_another_url_is_not_taken() -> None:
    settings = ingestion_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    chunk = replace(make_chunk(), source_url="https://example.com/old", source_refresh_minutes=5)
    from api.ingestion import ingest_chunks

    ingest_chunks(repository, settings, [chunk], IngestionEmbeddings([make_embedding()]))

    _ingest(repository, settings, 60, True, "moved")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {60}


def test_a_refresh_that_downloads_the_bytes_indexed_queues_nothing() -> None:
    from api.repository import DocumentMetadata
    from api.url_fetch import FetchedDocument
    from api.url_refresh import _same_as_indexed

    content = b"same page"
    from api.documents import CHUNKER_VERSION

    meta = DocumentMetadata(
        1,
        1,
        len(content),
        None,
        chunker_version=CHUNKER_VERSION,
        content_sha256=hashlib.sha256(content).hexdigest(),
    )
    fetched = FetchedDocument("a.html", content, "https://example.com/a")
    assert _same_as_indexed(fetched, meta, "fp")
    assert not _same_as_indexed(
        FetchedDocument("a.html", b"new", "https://example.com/a"), meta, "fp"
    )
    # New validators still go through a job, which stores them.
    with_etag = FetchedDocument("a.html", content, "https://example.com/a", etag='"v2"')
    assert not _same_as_indexed(with_etag, meta, "fp")
    # Under an older chunker the job re-indexes it.
    assert not _same_as_indexed(fetched, dataclasses.replace(meta, chunker_version=1), "fp")


def test_a_url_refresh_still_re_indexes_a_page_chunked_under_other_settings() -> None:
    from api.documents import CHUNKER_VERSION
    from api.repository import DocumentMetadata
    from api.url_fetch import FetchedDocument
    from api.url_refresh import _same_as_indexed

    content = b"same page"
    meta = DocumentMetadata(
        1,
        1,
        len(content),
        None,
        chunker_version=CHUNKER_VERSION,
        content_sha256=hashlib.sha256(content).hexdigest(),
        chunking_fingerprints=frozenset({"size-448"}),
    )
    fetched = FetchedDocument("a.html", content, "https://example.com/a")
    assert _same_as_indexed(fetched, meta, "size-448")
    # CHUNK_SIZE_TOKENS changed since: the same bytes still go through the job.
    assert not _same_as_indexed(fetched, meta, "size-256")


def test_a_url_refresh_re_indexes_a_page_the_word_heuristic_sized() -> None:
    # The listing calls such a page stale once the tokenizer works (is_stale), but the
    # refresh compared only the chunker version and fingerprints, called it unchanged,
    # and it was never re-indexed.
    from api.documents import CHUNKER_VERSION
    from api.repository import DocumentMetadata
    from api.url_fetch import FetchedDocument
    from api.url_refresh import _same_as_indexed

    content = b"same page"
    meta = DocumentMetadata(
        1,
        1,
        len(content),
        None,
        chunker_version=CHUNKER_VERSION,
        content_sha256=hashlib.sha256(content).hexdigest(),
        chunking_fingerprints=frozenset({"fp"}),
        heuristic_chunked=True,
    )
    fetched = FetchedDocument("a.html", content, "https://example.com/a")
    assert not _same_as_indexed(fetched, meta, "fp")
    # Still the heuristic now (no tokenizer): re-indexing would change nothing.
    assert _same_as_indexed(fetched, meta, "fp", "heuristic")

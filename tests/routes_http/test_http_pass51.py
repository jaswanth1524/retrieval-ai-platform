"""Pass 51: a job's name is free when it says it is done, and a delete stops the first
upload still waiting for its turn."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from api.dependencies import get_embedding_provider, get_ingest_backlog, get_ingest_executor
from api.dependencies import get_ingest_job_store as job_store_of
from api.embeddings import EmbeddedText, EmbeddingError
from api.ingestion import IngestSequencer, ingest_sequencer
from api.jobs import IngestBacklog, IngestJobStore
from tests.routes_http.support import (
    ApiTestContext,
    raw_storage_client,
    upload_and_wait,
    wait_for_job,
)


class NotingStore(IngestJobStore):
    """Notes what is still held when a job's final state is written."""

    def __init__(self, backlog: IngestBacklog) -> None:
        super().__init__(max_retained=20)
        self.backlog = backlog
        self.held: list[tuple[str, list[str], int]] = []

    def update(self, job_id: str, **fields: Any) -> None:
        if fields.get("state") in ("done", "failed"):
            self.held.append(
                (fields["state"], ingest_sequencer.in_flight(), self.backlog.pending_bytes)
            )
        super().update(job_id, **fields)


class BrokenEmbeddings:
    def embed_texts(self, texts: object) -> list[EmbeddedText]:
        raise EmbeddingError("no model")


@pytest.mark.parametrize("ends", ["done", "failed"])
def test_a_finished_job_no_longer_holds_its_name(api_context: ApiTestContext, ends: str) -> None:
    """A re-index sent the moment a job said "done" was a 409: "already being indexed"."""

    backlog = IngestBacklog(max_bytes=1000)
    store = NotingStore(backlog)
    overrides = api_context.app.dependency_overrides
    overrides[job_store_of] = lambda: store
    overrides[get_ingest_backlog] = lambda: backlog
    if ends == "failed":
        overrides[get_embedding_provider] = BrokenEmbeddings
    job = upload_and_wait(api_context.client, "a.txt", b"alpha beta")
    assert job["state"] == ends
    assert store.held == [(ends, [], 0)]


def test_a_job_gives_its_place_back_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is given back as the job ends and again by the done-callback, which must not
    free the place of the re-index started in between."""

    admitted: list[int] = []

    class NextJobStore(IngestJobStore):
        def update(self, job_id: str, **fields: Any) -> None:
            if fields.get("state") == "done" and not admitted:
                sequence = ingest_sequencer.admit_if_idle("a.txt")
                assert sequence is not None
                admitted.append(sequence)
            super().update(job_id, **fields)

    store = NextJobStore(max_retained=20)
    with raw_storage_client(tmp_path, monkeypatch) as client:
        client.app.dependency_overrides[job_store_of] = lambda: store  # type: ignore[attr-defined]
        single = ThreadPoolExecutor(max_workers=1)
        client.app.dependency_overrides[get_ingest_executor] = lambda: single  # type: ignore[attr-defined]
        files = {"file": ("a.txt", b"alpha beta", "text/plain")}
        client.post("/documents", files=files)
        single.shutdown(wait=True)  # its done-callbacks have run too
        try:
            assert admitted
            assert ingest_sequencer.in_flight() == ["a.txt"]
        finally:
            ingest_sequencer.release("a.txt")


@contextmanager
def _busy_worker(context: ApiTestContext) -> Iterator[threading.Event]:
    """The one ingest worker is busy until the event is set: an upload stays queued."""

    single = ThreadPoolExecutor(max_workers=1)
    busy = threading.Event()
    single.submit(busy.wait, 10)
    context.app.dependency_overrides[get_ingest_executor] = lambda: single
    try:
        yield busy
    finally:
        busy.set()
        single.shutdown(wait=True)


def test_a_delete_stops_the_first_upload_of_a_name_still_queued(
    api_context: ApiTestContext,
) -> None:
    """It answered 404, and the document was then indexed."""

    client = api_context.client
    with _busy_worker(api_context) as busy:
        files = {"file": ("new.txt", b"alpha beta", "text/plain")}
        job_id = client.post("/documents", files=files).json()["job_id"]
        deleted = client.delete("/documents/new.txt")
        assert (deleted.status_code, deleted.json()["points_deleted"]) == (200, 0)
        assert client.delete("/documents/other.txt").status_code == 404
        busy.set()
        job = wait_for_job(client, job_id)
        assert job["state"] == "failed"
        assert "deleted after this upload was queued" in job["error"]
        assert client.get("/documents").json()["filenames"] == []
        assert client.delete("/documents/new.txt").status_code == 404
        assert upload_and_wait(client, "new.txt", b"alpha beta")["state"] == "done"


def test_an_upload_sent_after_the_delete_is_kept(api_context: ApiTestContext) -> None:
    client = api_context.client
    with _busy_worker(api_context) as busy:
        files = {"file": ("new.txt", b"alpha beta", "text/plain")}
        first = client.post("/documents", files=files).json()["job_id"]
        assert client.delete("/documents/new.txt").status_code == 200
        second = client.post("/documents", files=files).json()["job_id"]
        busy.set()
        assert wait_for_job(client, first)["state"] == "failed"
        assert wait_for_job(client, second)["state"] == "done"
    assert client.get("/documents").json()["filenames"] == ["new.txt"]


def test_two_deletes_at_once_are_no_upload() -> None:
    sequencer = IngestSequencer()
    sequencer.admit("a", delete=True)
    sequencer.admit("a", delete=True)
    assert not sequencer.ingest_in_flight("a")
    sequencer.admit("a")
    sequencer.release("a", delete=True)
    assert sequencer.ingest_in_flight("a")
    sequencer.release("a")
    assert not sequencer.ingest_in_flight("a")
    sequencer.release("a", delete=True)
    assert sequencer.in_flight() == [] and not sequencer._deletes  # noqa: SLF001

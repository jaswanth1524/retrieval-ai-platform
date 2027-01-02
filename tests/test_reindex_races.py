"""A re-index beside an upload, another re-index or a change of its original."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.factories import make_test_settings
from tests.routes_http.support import make_settings as route_settings
from tests.test_pipeline import make_settings


def test_a_re_index_that_read_an_original_since_replaced_is_refused(tmp_path: Any) -> None:
    from api.document_ops import original_still_stored
    from api.ingestion import IngestionError
    from api.raw_documents import RawDocumentStore

    store = RawDocumentStore(tmp_path)
    store.save("a.txt", b"old text")
    check = original_still_stored(store, "a.txt", store.identity("a.txt"))
    check()  # unchanged: the re-index goes ahead
    store.save("a.txt", b"the newer upload's text")
    with pytest.raises(IngestionError, match="newer version was kept"):
        check()
    store.remove_current("a.txt")
    with pytest.raises(IngestionError, match="deleted"):
        check()


def test_a_re_index_applied_first_never_makes_an_earlier_admitted_upload_fail() -> None:
    from api.ingest_jobs import IngestRequest, run_ingest_job
    from api.ingest_service import DocumentIngestOutcome
    from api.ingestion import ingest_sequencer
    from api.jobs import IngestJobStore

    settings = make_settings()

    class _Service:
        def __init__(self) -> None:
            self.settings = settings
            self.repository = None

        def ingest(
            self, filename: str, content: bytes, on_progress: Any, on_indexed: Any, **kwargs: Any
        ) -> Any:
            kwargs["precondition"]()
            on_indexed()
            return DocumentIngestOutcome(
                filename=filename, sections_parsed=1, chunks_ingested=1, collection_name="c"
            )

    store = IngestJobStore(max_retained=10)
    name = "race-pass20.txt"
    upload_seq = ingest_sequencer.admit(name)
    reindex_seq = ingest_sequencer.admit(name)
    for request, sequence in (
        (IngestRequest(name, b"old", kind="reindex", ordered=False), reindex_seq),
        (IngestRequest(name, b"new", kind="upload"), upload_seq),
    ):
        job = store.create(name, "")
        run_ingest_job(store, job.id, _Service(), request, sequence)  # type: ignore[arg-type]
        done = store.get(job.id)
        assert done is not None and done.state == "done", done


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


def test_bulk_reindex_admits_a_document_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    import api.document_ops as ops
    from api.jobs import IngestBacklog
    from api.repository import DocumentMetadata

    asked: list[dict[str, Any]] = []

    class Queue:
        backlog = IngestBacklog(10**6)

        def enqueue(self, **kwargs: Any) -> Any:
            asked.append(kwargs)
            raise HTTPException(status_code=409, detail="busy")

    class Store:
        def identity(self, name: str) -> Any:
            return None

        def size(self, name: str) -> int:
            return 1

        def read(self, name: str) -> bytes:
            return b"x"

    class Repository:
        def ensure_writable(self, settings: Any) -> None:
            pass

        def filename_metadata(self, settings: Any) -> dict[str, DocumentMetadata]:
            return {"a.md": DocumentMetadata(1, 1, 1, None, incomplete=True)}

    monkeypatch.setattr(ops, "staleness", lambda settings, counter: lambda name, meta: False)
    monkeypatch.setattr(ops, "indexing_now", lambda settings: set())
    monkeypatch.setattr(ops, "read_within_backlog", lambda queue, size, read: read())
    monkeypatch.setattr(ops, "original_still_stored", lambda store, name, identity: None)
    outcome = ops.reindex_stale(Repository(), route_settings(), Queue(), Store(), None)  # type: ignore[arg-type]
    assert asked[0]["alone"] is True
    # Taken by a job admitted meanwhile: in progress, not failed.
    assert outcome.in_progress == ["a.md"] and outcome.failed == []

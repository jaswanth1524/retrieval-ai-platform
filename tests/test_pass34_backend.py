"""Pass 34: backend bugs and speed (snapshots, widening, sitemap imports, watcher)."""

from __future__ import annotations

import datetime
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

import api.migrate as migrate
from api.context_expansion import expand_with_neighbors
from api.pipeline import RagPipeline
from api.verify import VERIFY_PASSAGES, Widener, check_sentence
from tests.factories import make_test_settings
from tests.test_pass33_backend import _chunk, _leave_corpus

# --- migrate snapshots -------------------------------------------------------------


def _iso(at: float) -> str:
    return datetime.datetime.fromtimestamp(at, datetime.UTC).replace(tzinfo=None).isoformat()


class _Snapshots:
    def __init__(self, listed: list[Any], fail_create: bool = True) -> None:
        self.listed, self.fail_create = listed, fail_create
        self.deleted: list[str] = []

    def create_snapshot(self, collection_name: str, wait: bool) -> Any:
        raise TimeoutError("timed out")

    def list_snapshots(self, collection_name: str) -> list[Any]:
        return self.listed

    def delete_snapshot(self, collection_name: str, snapshot_name: str) -> None:
        self.deleted.append(snapshot_name)


def test_a_failed_snapshot_removes_the_one_qdrant_went_on_to_make() -> None:
    now = time.time()
    client = _Snapshots(
        [
            SimpleNamespace(name="old", creation_time=_iso(now - 3600)),
            SimpleNamespace(name="just-made", creation_time=_iso(now + 1)),
        ]
    )
    settings = make_test_settings(qdrant_url="http://qdrant:6333")
    snapshots = migrate.QdrantSnapshots(client, settings)  # type: ignore[arg-type]
    assert snapshots.write("docs", __import__("io").BytesIO()) is False
    assert client.deleted == ["just-made"]


def test_a_server_snapshot_is_asked_for_with_the_long_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdrant_client.qdrant_remote import QdrantRemote

    asked: list[Any] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        asked.append((url, kwargs["timeout"]))
        return httpx.Response(
            200, json={"result": {"name": "snap-9"}}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(migrate.httpx, "post", post)
    client = SimpleNamespace(_client=object.__new__(QdrantRemote))
    settings = make_test_settings(qdrant_url="http://qdrant:6333/")
    made = migrate.QdrantSnapshots(client, settings)._create("docs")  # type: ignore[arg-type]
    assert made.name == "snap-9"
    assert asked == [("http://qdrant:6333/collections/docs/snapshots", migrate._SNAPSHOT_TIMEOUT)]


def test_an_export_being_sent_outlives_its_removal(tmp_path: Path) -> None:
    from api.routes.migrate import _held_copy

    bundle = tmp_path / "docrag-migrate-1.zip"
    bundle.write_bytes(b"bundle")
    held = _held_copy(bundle)
    assert held is not None and held != bundle
    bundle.unlink()
    assert held.read_bytes() == b"bundle"
    assert _held_copy(bundle) is None
    # A link a download left (the client went away) is swept by a later download.
    bundle.write_bytes(b"again")
    (tmp_path / "docrag-sending-1000-abc.zip").write_bytes(b"old")
    fresh = _held_copy(bundle)
    assert fresh is not None and fresh.exists()
    assert not (tmp_path / "docrag-sending-1000-abc.zip").exists()
    assert held.exists()  # its time is now: still being sent


# --- widening passages together ----------------------------------------------------


def test_widening_separately_matches_widening_each_alone() -> None:
    settings, repository, payloads = _leave_corpus()
    chunks = [_chunk(payload) for payload in payloads]
    alone = [
        expand_with_neighbors([chunk], repository, settings)[0].expanded_text for chunk in chunks
    ]
    together = [
        chunk.expanded_text
        for chunk in expand_with_neighbors(chunks, repository, settings, separately=True)
    ]
    assert together == alone
    # The prompt's own way leaves out a neighbour that is another chunk's: different.
    assert [c.expanded_text for c in expand_with_neighbors(chunks, repository, settings)] != alone


def _pipeline(settings: Any, repository: Any) -> RagPipeline:
    from tests.test_pipeline import StaticEmbeddingProvider, make_embedding

    return RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=SimpleNamespace(),  # type: ignore[arg-type]
        generator=SimpleNamespace(),  # type: ignore[arg-type]
        settings=settings,
    )


def test_neighbour_texts_read_together_equal_each_read_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    settings, repository, payloads = _leave_corpus()
    pipeline = _pipeline(settings, repository)
    # As an answer's sources give them: no position.
    chunks = [replace(_chunk(payload), chunk_ordinal=None) for payload in payloads]
    alone = [pipeline.neighbour_text(chunk) for chunk in chunks]
    fetches: list[str] = []
    reads: list[int] = []
    real_fetch, real_read = repository.fetch_neighbors, repository.passages_by_chunk_id
    monkeypatch.setattr(
        repository,
        "fetch_neighbors",
        lambda s, f, o: fetches.append(f) or real_fetch(s, f, o),
    )
    monkeypatch.setattr(
        repository,
        "passages_by_chunk_id",
        lambda s, ids: reads.append(len(ids)) or real_read(s, ids),
    )
    assert pipeline.neighbour_texts(chunks) == alone
    assert fetches == ["leave.txt"] and reads == [len(chunks)]


def test_a_check_widens_the_passages_it_needs_in_one_read() -> None:
    settings, repository, payloads = _leave_corpus()
    chunks = [_chunk(payload) for payload in payloads]
    one_by_one: list[str] = []
    together: list[int] = []
    widen = Widener(
        lambda chunk: one_by_one.append(chunk.chunk_id) or chunk.text,
        lambda many: together.append(len(many)) or [chunk.text for chunk in many],
    )
    check_sentence("Requests are answered by the finance office.", lambda _: chunks, widen)
    assert together == [min(len(chunks), VERIFY_PASSAGES)] and one_by_one == []


# --- sitemap imports ---------------------------------------------------------------


def test_sitemap_imports_waiting_past_the_limit_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap
    from api.storage import require_import_room

    waiting = [sitemap.ImportStatus(str(n), "u", "", 3, time.time()) for n in range(3)]
    monkeypatch.setattr(sitemap, "_imports", {s.id: s for s in waiting})
    settings = make_test_settings(max_waiting_imports=3)
    with pytest.raises(HTTPException) as refused:
        require_import_room(settings, sitemap=True)
    assert refused.value.status_code == 429
    waiting[0].begun = True
    require_import_room(settings, sitemap=True)
    require_import_room(make_test_settings(max_waiting_imports=0), sitemap=True)


def test_a_sitemap_waiting_for_room_stops_as_soon_as_it_is_cancelled() -> None:
    from api import sitemap
    from api.url_fetch import BacklogFullError

    def fetch(*_: object) -> Any:
        raise BacklogFullError("full")

    job = SimpleNamespace(
        queue=SimpleNamespace(
            ingest_service=SimpleNamespace(settings=make_test_settings()),
            backlog=SimpleNamespace(has_room=lambda size: False),
        ),
        indexed={},
        lastmods={},
        fetch=fetch,
    )
    status = sitemap.ImportStatus("i", "u", "", 2, time.time())
    threading.Timer(0.2, status.cancel.set).start()
    started = time.monotonic()
    sitemap._import_pages(["https://a/1", "https://a/2"], job, status=status)  # type: ignore[arg-type]
    assert time.monotonic() - started < 3
    assert status.cancelled_pages == 2


def test_a_sitemap_import_cancelled_while_queued_ends_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap

    monkeypatch.setattr(sitemap, "_pending", {"c": 2})
    queued = sitemap.ImportStatus("q", "u", "", 4, time.time(), collection="c")
    sitemap.cancel_import(queued)
    assert queued.state == "cancelled" and queued.done == 4
    assert queued.finished_at is not None and sitemap._pending == {"c": 1}
    sitemap.cancel_import(queued)  # twice counts once
    assert sitemap._pending == {"c": 1}
    running = sitemap.ImportStatus("r", "u", "", 4, time.time(), begun=True, collection="c")
    sitemap.cancel_import(running)
    assert running.state == "cancelling" and sitemap._pending == {"c": 1}


def test_a_queued_import_cancelled_never_fetches_when_the_worker_reaches_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap

    fetched: list[str] = []
    monkeypatch.setattr(sitemap, "_pending", {})
    monkeypatch.setattr(sitemap, "_import_pages", lambda pages, job, status: fetched.extend(pages))

    class OneWorker:
        def __init__(self) -> None:
            self.runs: list[Any] = []

        def submit(self, run: Any) -> None:
            self.runs.append(run)

    worker = OneWorker()
    monkeypatch.setattr(sitemap, "_executor", lambda: worker)
    job = SimpleNamespace(
        queue=SimpleNamespace(ingest_service=SimpleNamespace(settings=make_test_settings())),
        reread=None,
    )
    status = sitemap.start_page_import(["https://a/1"], job)  # type: ignore[arg-type]
    assert sitemap.importing_into(status.collection)
    sitemap.cancel_import(status)
    assert not sitemap.importing_into(status.collection) and status.state == "cancelled"
    worker.runs[0]()
    assert fetched == [] and not status.begun and sitemap._pending == {}


def test_a_deleted_workspace_drops_its_change_log_but_never_reuses_a_generation() -> None:
    from api import corpus

    corpus.bump_corpus_generation(["a.txt"], collection="gone_ws")
    before = corpus.corpus_generation("gone_ws")
    corpus.bump_corpus_generation(["b.txt"], collection="gone_ws")
    assert corpus.changed_since(before, "gone_ws") == {"b.txt"}
    corpus.forget_corpus("gone_ws")
    assert "gone_ws" not in corpus._changes
    after = corpus.corpus_generation("gone_ws")
    assert after > before
    # Cached from the old one: not known what changed, so it is never reused.
    assert corpus.changed_since(before, "gone_ws") is None
    assert corpus.changed_since(after, "gone_ws") == frozenset()
    # Created again: its own changes are tracked as before.
    corpus.bump_corpus_generation(["c.txt"], collection="gone_ws")
    assert corpus.changed_since(after, "gone_ws") == {"c.txt"}


# --- reads -------------------------------------------------------------------------


def test_the_what_if_reads_its_traces_in_one_go(tmp_path: Path) -> None:
    from api.trace_archive import TraceArchive
    from api.tracing import TraceStore
    from tests.routes_http.test_http_cost_and_traces import _trace

    archive = TraceArchive(str(tmp_path / "traces.db"), max_rows=100)
    for name in ("a", "b", "c"):
        archive.add(_trace(name))
    store = TraceStore(max_retained=5, archive=archive)
    store.add(_trace("m"))
    reads: list[str] = []
    original = archive.get_many
    archive.get_many = lambda ids: reads.append(",".join(ids)) or original(ids)  # type: ignore[method-assign]
    found = store.get_many(["m", "a", "c", "gone", "a"])
    assert sorted(found) == ["a", "c", "m"]
    assert reads == ["a,c,gone,a"]
    assert found["a"].question == "question a"
    assert store.get_many(["m"]).keys() == {"m"} and reads == ["a,c,gone,a"]


def test_a_limited_document_read_stops_scrolling() -> None:
    settings, repository, payloads = _leave_corpus()
    limited = repository.chunks_for_filename(settings, "leave.txt", limit=2)
    assert len(limited) == 2 and len(payloads) > 2


def test_the_watcher_forgets_files_gone_from_the_folder() -> None:
    from api.watch import FolderWatcher

    state = SimpleNamespace(
        _sent={"a.md": (1, 1.0), "gone.md": (1, 1.0)},
        _gave_up={"gone.md": (1, 1.0)},
        _seen={"a.md", "gone.md"},
        _retry={},
    )
    FolderWatcher._forget_gone(state, ["a.md"])  # type: ignore[arg-type]
    assert state._sent.keys() == {"a.md"} and not state._gave_up and state._seen == {"a.md"}

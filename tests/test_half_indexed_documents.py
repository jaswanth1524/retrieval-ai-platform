"""A half-indexed document is read and indexed again by whoever meets it next."""

from __future__ import annotations

import hashlib
import io
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from api.chunking import HeuristicTokenCounter
from api.corpus import bump_corpus_generation
from api.dependencies import clear_dependency_caches
from api.documents import DocumentSource
from api.ingest_service import IngestService
from api.repository import VectorRepository
from api.routes.documents_url import _names_and_sources
from api.settings import AppSettings
from api.startup import targets, watchers
from cli.__main__ import main as cli_main
from cli.client import DocragClient
from tests.factories import let_indexing_finish
from tests.helpers.servers import client_qdrant_settings
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    upload_and_wait,
)
from tests.test_url_refresh import _setup as refresh_setup


def test_a_partly_indexed_document_is_missing_though_its_hash_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"Intro\n" + " ".join(f"Sentence {n} is here." for n in range(40)).encode()
    for client, qdrant, settings in client_qdrant_settings(monkeypatch):
        assert upload_and_wait(client, "long.txt", content)["state"] == "done"
        asked = {"documents": [{"name": "long.txt", "sha256": hashlib.sha256(content).hexdigest()}]}
        assert client.post("/documents/missing", json=asked).json() == {"missing": []}
        # A write cut off part way: one point gone, the rest carry the same hash.
        points, _ = qdrant.scroll(
            settings.qdrant_collection,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(key="filename", match=models.MatchValue(value="long.txt"))
                ]
            ),
            limit=1,
        )
        qdrant.delete(
            settings.qdrant_collection, points_selector=models.PointIdsList(points=[points[0].id])
        )
        bump_corpus_generation(["long.txt"], collection=settings.qdrant_collection)
        assert client.post("/documents/missing", json=asked).json() == {"missing": ["long.txt"]}


LONG = b"Intro\n" + b"\n\n".join(b"Paragraph %d " % n + b"word " * 60 for n in range(12))


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


def _cut_off(client: QdrantClient, settings: AppSettings, name: str) -> None:
    """Only ``name``'s first passage left: Qdrant went away part way through its write."""

    points, _ = client.scroll(settings.qdrant_collection, limit=10_000, with_payload=True)
    held = [point.id for point in points if (point.payload or {}).get("filename") == name]
    assert len(held) > 1
    client.delete(settings.qdrant_collection, points_selector=held[1:])


def _half_indexed(name: str = "long.txt") -> tuple[QdrantClient, VectorRepository, AppSettings]:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter()).ingest(
        name,
        LONG,
        uploaded_at=1000.0,
        source=DocumentSource(f"https://example.com/{name}", '"v1"', "yesterday"),
    )
    _cut_off(client, settings, name)
    return client, repository, settings


def test_a_half_indexed_page_is_not_asked_for_conditionally() -> None:
    _, repository, settings = _half_indexed()

    meta = repository.document_metadata(settings, "long.txt")

    assert meta is not None and meta.incomplete
    assert (meta.source_etag, meta.source_last_modified) == (None, None)
    _, pages = _names_and_sources(repository, settings)
    assert pages["https://example.com/long.txt"].uploaded_at is None


def test_a_refresh_finishes_a_half_indexed_page(executor: ThreadPoolExecutor) -> None:
    repository, settings, remote, refresher, clock, jobs = refresh_setup(executor)
    url = "https://example.com/a.txt"
    remote.pages[url] = (LONG, '"v2"')
    clock.now += 3600
    refresher.run_once()
    _wait_for_jobs(jobs)
    _cut_off(repository._client, settings, "a.txt")
    clock.now += 3600

    refresher.run_once()
    _wait_for_jobs(jobs)

    meta = repository.document_metadata(settings, "a.txt")
    assert meta is not None and not meta.incomplete


def _wait_for_jobs(jobs: Any) -> None:
    deadline = time.monotonic() + 10
    while jobs.list_active(""):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    let_indexing_finish()


def test_the_folder_watcher_reads_a_half_indexed_file_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = _half_indexed()
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(watchers, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(watchers, "get_token_counter", lambda: HeuristicTokenCounter())
    seen: list[Any] = []

    class Watcher:
        def __init__(self, settings: Any, list_indexed: Any, *args: Any, **kwargs: Any) -> None:
            seen.append(list_indexed)

        def start(self) -> None:
            pass

    monkeypatch.setattr(watchers, "FolderWatcher", Watcher)
    settings = make_settings(watch_dir=str(tmp_path))
    watchers.start_folder_watcher(settings)

    assert seen[0]() == {"long.txt": None}
    # Being written right now is not cut off.
    monkeypatch.setattr(watchers, "indexing_now", lambda _: {"long.txt"})
    assert seen[0]() == {"long.txt": 1000.0}


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, QdrantClient]]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(make_settings(), qdrant)) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None), qdrant
    clear_dependency_caches()


def _run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main(list(argv), client=client, out=out), out.getvalue()


def test_sync_sends_a_half_indexed_file_again(
    server: tuple[DocragClient, QdrantClient], tmp_path: Path
) -> None:
    client, qdrant = server
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "long.txt").write_bytes(LONG)
    assert _run(client, "sync", str(folder))[0] == 0
    _cut_off(qdrant, make_settings(), "long.txt")
    assert client.documents()["incomplete_filenames"] == ["long.txt"]

    code, said = _run(client, "sync", str(folder))

    assert code == 0 and "1 sent, 0 unchanged" in said
    assert client.documents()["incomplete_filenames"] == []

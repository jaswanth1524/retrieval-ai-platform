"""Pages whose site answers "not modified" although this server has something to redo: a
document chunked under older settings, or one whose stored original is gone, is fetched
whole by every kind of refresh. One that is current still costs a single 304."""

from __future__ import annotations

import functools
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches
from api.document_ops import staleness
from api.ingest_jobs import IngestQueue
from api.ingest_service import IngestService
from api.jobs import IngestBacklog, IngestJobStore
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.url_fetch import fetch_document
from api.url_refresh import UrlRefresher
from api.workspace_target import WorkspaceTarget
from tests.factories import nothing_indexing, wait_until
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    wait_for_job,
)
from tests.routes_http.test_http_source_and_dedupe import Remote
from tests.test_url_fetch import resolver, transport

URL = "https://example.com/notes/alpha.txt"
SITEMAP = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<url><loc>{URL}</loc><lastmod>2001-01-01</lastmod></url></urlset>"
).encode()


class Site:
    def __init__(self, tmp_path: Path) -> None:
        self.settings = make_settings(url_ingest_enabled=True, raw_document_dir=str(tmp_path))
        self.qdrant = QdrantClient(":memory:")
        self.repository = VectorRepository(self.qdrant)
        self.store = RawDocumentStore(str(tmp_path), 0)
        self.remote = Remote()
        self.fetch = functools.partial(
            fetch_document, resolve=resolver({}), transport=transport(self.remote.handler)
        )
        self.client: TestClient

    def add(self) -> None:
        job = self.client.post("/documents/from-url", json={"url": URL}).json()
        assert wait_for_job(self.client, job["job_id"])["state"] == "done"

    def age(self) -> None:
        """As if chunked by an older version."""

        records, _ = self.qdrant.scroll(self.settings.qdrant_collection, limit=100)
        self.qdrant.set_payload(
            self.settings.qdrant_collection,
            payload={"chunker_version": 1},
            points=[record.id for record in records],
        )
        self.repository.forget_listing(self.settings)

    def is_stale(self) -> bool:
        meta = self.repository.document_metadata(self.settings, "alpha.txt")
        assert meta is not None
        return staleness(self.settings, HeuristicTokenCounter())("alpha.txt", meta)

    def refresh(self, how: str) -> None:
        if how == "manual":
            self.client.post("/documents/alpha.txt/refresh").raise_for_status()
        elif how == "sitemap":
            url = {"url": "https://example.com/sitemap.xml"}
            started = self.client.post("/documents/from-sitemap", json=url)
            path = f"/documents/sitemap-imports/{started.json()['import_id']}"
            wait_until(lambda: self.client.get(path).json()["state"] == "done")
        else:
            settings = self.settings.model_copy(update={"url_refresh_interval_minutes": 60})
            with ThreadPoolExecutor(max_workers=1) as pool:
                service = IngestService(
                    self.repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter()
                )
                queue = IngestQueue(IngestJobStore(10), pool, IngestBacklog(10_000_000), service)
                UrlRefresher(
                    settings,
                    self.repository,
                    lambda: [WorkspaceTarget(settings, self.store, queue)],
                    fetch=self.fetch,
                    clock=lambda: time.time() + 7200,
                ).run_once()
        wait_until(nothing_indexing)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Generator[Site]:
    clear_dependency_caches()
    monkeypatch.setenv("RAW_DOCUMENT_DIR", str(tmp_path))
    built = Site(tmp_path)
    page = built.remote.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        return page(request)

    built.remote.handler = handler  # type: ignore[method-assign]
    built.fetch = functools.partial(
        fetch_document, resolve=resolver({}), transport=transport(handler)
    )
    monkeypatch.setattr("api.routes.documents_url.fetch_document", built.fetch)
    with TestClient(hermetic_app(built.settings, built.qdrant)) as client:
        built.client = client
        built.add()
        yield built
    clear_dependency_caches()


HOW = pytest.mark.parametrize("how", ["manual", "scheduled", "sitemap"])


@HOW
def test_a_stale_page_is_indexed_again_though_the_site_says_not_modified(
    site: Site, how: str
) -> None:
    site.age()
    assert site.is_stale()
    site.refresh(how)
    assert not site.is_stale()


@HOW
def test_a_missing_original_is_fetched_again(site: Site, how: str) -> None:
    site.store.delete("alpha.txt")
    site.refresh(how)
    assert site.store.read("alpha.txt") == site.remote.body


@pytest.mark.parametrize("how", ["manual", "scheduled"])
def test_a_current_page_still_costs_one_304(site: Site, how: str) -> None:
    asked = len(site.remote.requests)
    site.refresh(how)
    (request,) = site.remote.requests[asked:]
    assert request.headers["if-none-match"] == site.remote.etag

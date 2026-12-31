"""A sitemap page that is still being indexed from the same address is that document,
not another one to be stored beside it under a longer name."""

from __future__ import annotations

import functools
import threading
from collections.abc import Generator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.jobs import IngestJobStore
from api.repository import VectorRepository
from api.routes.documents_url import _names_and_sources
from api.url_fetch import fetch_document
from tests.factories import nothing_indexing, wait_until
from tests.routes_http.support import FakeEmbeddingProvider, hermetic_app, make_settings
from tests.test_url_fetch import resolver, transport

PAGE = "https://example.com/docs/intro"
OTHER = "https://example.com/blog/intro"


def _answer(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/sitemap.xml":
        listed = "".join(f"<url><loc>{url}</loc></url>" for url in (PAGE, OTHER))
        return httpx.Response(200, content=f"<urlset>{listed}</urlset>".encode())
    body = f"<html><body><p>The page at {request.url.path}.</p></body></html>"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/html"})


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Generator[threading.Event]:
    """Indexing waits until this is set."""

    opened = threading.Event()
    real = FakeEmbeddingProvider.embed_texts

    def held(self: Any, texts: Any) -> Any:
        assert opened.wait(20)
        return real(self, texts)

    monkeypatch.setattr(FakeEmbeddingProvider, "embed_texts", held)
    yield opened
    opened.set()


def test_a_page_still_being_indexed_is_not_stored_twice(
    monkeypatch: pytest.MonkeyPatch, gate: threading.Event
) -> None:
    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(_answer))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    clear_dependency_caches()
    app = hermetic_app(make_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert client.post("/documents/from-url", json={"url": PAGE}).status_code == 202
        started = client.post(
            "/documents/from-sitemap", json={"url": "https://example.com/sitemap.xml"}
        ).json()
        path = f"/documents/sitemap-imports/{started['import_id']}"
        wait_until(lambda: client.get(path).json()["state"] == "done")
        gate.set()
        wait_until(nothing_indexing)
        listing = client.get("/documents").json()
    # The other page of the same short name still gets one of its own.
    assert listing["source_urls"] == {
        "intro.html": PAGE,
        "example.com_blog_intro.html": OTHER,
    }
    clear_dependency_caches()


def test_a_name_an_upload_is_also_going_to_has_no_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    jobs = IngestJobStore(100)
    jobs.create("a.html", "", kind="url", source_url=f"{PAGE}#top")
    jobs.create("b.html", "", kind="url", source_url=OTHER)
    jobs.create("b.html", "")
    jobs.create("c.html", "other-workspace", kind="url", source_url=PAGE)
    monkeypatch.setattr(
        "api.routes.documents_url.indexing_now", lambda _: {"a.html", "b.html", "c.html"}
    )
    names, pages = _names_and_sources(repository, settings, jobs=jobs)
    assert names == {"a.html": PAGE, "b.html": None, "c.html": None}
    assert set(pages) == {PAGE} and pages[PAGE].uploaded_at is None

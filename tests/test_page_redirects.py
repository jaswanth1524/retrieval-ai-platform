"""A fetched document whose URL begins to lead to another page (a sign-in page, usually)
keeps what it holds until someone accepts the new address."""

from __future__ import annotations

import functools
import io
import json
import time
import zipfile
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches, get_ingest_job_store
from api.ingest_jobs import IngestQueue
from api.ingest_service import IngestService
from api.jobs import IngestBacklog, IngestJobStore
from api.original_details import record_details
from api.raw_documents import RawDocumentStore
from api.repository import DocumentMetadata, VectorRepository
from api.url_fetch import fetch_document, final_address, redirected_elsewhere
from api.url_refresh import UrlRefresher
from api.workspace_target import WorkspaceTarget
from tests.factories import nothing_indexing, wait_until
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    wait_for_job,
)
from tests.test_url_fetch import resolver, transport

URL = "https://example.com/handbook"
NAME = "handbook.html"
LOGIN = "https://login.example.com/start?next=secret-token"
SITEMAP = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<url><loc>{URL}</loc></url></urlset>"
).encode()


class Site:
    """One page, its server, and what each kind of refresh does with it."""

    def __init__(self, tmp_path: Path) -> None:
        self.settings = make_settings(url_ingest_enabled=True, raw_document_dir=str(tmp_path))
        self.qdrant = QdrantClient(":memory:")
        self.repository = VectorRepository(self.qdrant)
        self.store = RawDocumentStore(str(tmp_path), 0)
        self.redirects: dict[str, str] = {}
        self.pages: dict[str, tuple[str, str]] = {
            URL: ("Holidays are 25 days.", '"v1"'),
            LOGIN: ("Please sign in.", '"login"'),
        }
        self.fetch = functools.partial(
            fetch_document, resolve=resolver({}), transport=transport(self.answer)
        )
        self.jobs = IngestJobStore(100)
        self.pool = ThreadPoolExecutor(max_workers=1)
        service = IngestService(
            self.repository, FakeEmbeddingProvider(), self.settings, HeuristicTokenCounter()
        )
        queue = IngestQueue(self.jobs, self.pool, IngestBacklog(10_000_000), service)
        self.now = time.time()
        self.refresher = UrlRefresher(
            self.settings.model_copy(update={"url_refresh_interval_minutes": 60}),
            self.repository,
            lambda: [WorkspaceTarget(self.settings, self.store, queue)],
            fetch=self.fetch,
            clock=lambda: self.now,
        )
        self.client: TestClient

    def answer(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        url = str(request.url.copy_with(host=host, port=None))
        if url.endswith("/sitemap.xml"):
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        if url in self.redirects:
            return httpx.Response(302, headers={"location": self.redirects[url]})
        if url not in self.pages:
            return httpx.Response(500)
        text, etag = self.pages[url]
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        body = f"<html><body><p>{text}</p></body></html>"
        return httpx.Response(
            200, content=body.encode(), headers={"content-type": "text/html", "etag": etag}
        )

    def add(self) -> None:
        job = self.client.post("/documents/from-url", json={"url": URL}).json()
        assert wait_for_job(self.client, job["job_id"])["state"] == "done"

    def refresh(self, **body: Any) -> httpx.Response:
        sent = {"json": body} if body else {}
        response: httpx.Response = self.client.post(f"/documents/{NAME}/refresh", **sent)
        if response.status_code == 202:
            assert wait_for_job(self.client, response.json()["job_id"])["state"] == "done"
        return response

    def scheduled(self) -> dict[str, int]:
        self.now += 7200
        outcomes = self.refresher.run_once()
        wait_until(nothing_indexing)
        return {name: count for name, count in outcomes.items() if count}

    def text(self) -> str:
        return " ".join(
            str(chunk["text"]) for chunk in self.repository.chunks_for_filename(self.settings, NAME)
        )

    def meta(self) -> DocumentMetadata:
        meta = self.repository.document_metadata(self.settings, NAME)
        assert meta is not None
        return meta

    def forget_final_url(self) -> None:
        """As a document indexed before the address was kept."""

        self.qdrant.delete_payload(
            self.settings.qdrant_collection,
            keys=["source_final_url"],
            points=models.Filter(),
        )
        self.repository.forget_listing(self.settings)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Generator[Site]:
    clear_dependency_caches()
    monkeypatch.setenv("RAW_DOCUMENT_DIR", str(tmp_path))
    built = Site(tmp_path)
    monkeypatch.setattr("api.routes.documents_url.fetch_document", built.fetch)
    monkeypatch.setattr("api.routes.documents_jobs.fetch_document", built.fetch)
    with TestClient(hermetic_app(built.settings, built.qdrant)) as client:
        built.client = client
        built.add()
        yield built
    built.pool.shutdown(wait=True)
    clear_dependency_caches()


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    told: list[tuple[str, str]] = []
    monkeypatch.setattr("api.url_refresh.notify", lambda event, text: told.append((event, text)))
    return told


def test_a_sign_in_page_does_not_replace_the_document_by_hand(site: Site) -> None:
    site.redirects[URL] = LOGIN
    refused = site.refresh()
    assert refused.status_code == 409
    body = refused.json()
    assert body["redirected_to"] == "https://login.example.com/start"
    assert body["redirected_to"] in body["detail"] and "accept_redirect" in body["detail"]
    assert "secret-token" not in refused.text
    assert "25 days" in site.text()
    state = site.client.get("/documents").json()["url_refresh"][NAME]
    assert state["last_outcome"] == "redirected"


def test_accepting_the_new_address_takes_it_and_later_refreshes_follow(site: Site) -> None:
    site.redirects[URL] = "https://new.example.com/handbook"
    # The same ETag there: accepted, the page is still read, not taken as "not modified".
    site.pages["https://new.example.com/handbook"] = ("Holidays are 30 days.", '"v1"')
    assert site.refresh().status_code == 409
    assert site.refresh(accept_redirect=True).status_code == 202
    assert "30 days" in site.text()
    state = site.client.get("/documents").json()["url_refresh"][NAME]
    assert state["last_outcome"] == "queued"
    assert site.meta().source_url == URL
    assert site.meta().source_final_url == "https://new.example.com/handbook"
    assert site.refresh().status_code == 200  # a 304 from there, no question asked
    site.pages["https://new.example.com/handbook"] = ("Holidays are 31 days.", '"v2"')
    assert site.refresh().status_code == 202 and "31 days" in site.text()


def test_the_schedule_holds_it_and_says_so_once(site: Site, notices: list[tuple[str, str]]) -> None:
    assert site.scheduled() == {"unchanged": 1}
    site.redirects[URL] = LOGIN
    assert site.scheduled() == {"redirected": 1}
    assert site.scheduled() == {"redirected": 1}
    del site.pages[LOGIN]  # the sign-in server is down for one check
    assert site.scheduled() == {"failed": 1}
    site.pages[LOGIN] = ("Please sign in.", '"login"')
    site.now += 7200
    assert site.scheduled() == {"redirected": 1}
    ((event, text),) = notices
    assert event == "url_refresh_failed" and "https://login.example.com/start" in text
    assert "secret-token" not in text
    assert "25 days" in site.text()

    # Back, then gone again: that is news.
    del site.redirects[URL]
    assert site.scheduled() == {"unchanged": 1}
    site.redirects[URL] = LOGIN
    assert site.scheduled() == {"redirected": 1}
    assert len(notices) == 2

    # Also when a check failed after it was back.
    del site.redirects[URL]
    assert site.scheduled() == {"unchanged": 1}
    page = site.pages.pop(URL)
    assert site.scheduled() == {"failed": 1}
    site.pages[URL] = page
    site.redirects[URL] = LOGIN
    site.now += 7200
    assert site.scheduled() == {"redirected": 1}
    assert len(notices) == 3


def test_a_not_modified_from_elsewhere_is_held_too(site: Site) -> None:
    site.redirects[URL] = LOGIN
    site.pages[LOGIN] = ("Please sign in.", '"v1"')
    assert site.refresh().status_code == 409


@pytest.mark.parametrize("how", ["manual", "scheduled", "sitemap"])
def test_a_document_from_before_records_its_address_at_the_next_check(site: Site, how: str) -> None:
    site.forget_final_url()
    assert site.meta().source_final_url is None
    if how == "manual":
        assert site.refresh().status_code == 200
    elif how == "scheduled":
        assert site.scheduled() == {"unchanged": 1}
    else:
        assert _import_sitemap(site)["unchanged"] == 1
    # A 304 was enough: the sign-in page that comes next isn't the first thing it sees.
    assert site.meta().source_final_url == URL
    assert (site.store.details(NAME) or {})["source_final_url"] == URL
    site.redirects[URL] = LOGIN
    assert site.refresh().status_code == 409


def _import_sitemap(site: Site) -> dict[str, Any]:
    started = site.client.post(
        "/documents/from-sitemap", json={"url": "https://example.com/sitemap.xml"}
    )
    path = f"/documents/sitemap-imports/{started.json()['import_id']}"
    wait_until(lambda: site.client.get(path).json()["state"] == "done")
    wait_until(nothing_indexing)
    status: dict[str, Any] = site.client.get(path).json()
    return status


def test_a_sitemap_import_holds_it_and_names_it(site: Site) -> None:
    site.redirects[URL] = LOGIN
    status = _import_sitemap(site)
    assert status["skipped"] == 1 and status["queued"] == 0
    assert "https://login.example.com/start" in status["problems"][0]
    assert "25 days" in site.text()


def test_a_failed_refresh_run_again_holds_it(site: Site) -> None:
    store = get_ingest_job_store()
    job = store.create(NAME, "", kind="url", source_url=URL)
    store.update(job.id, state="failed", error="Qdrant went away", error_type="server")
    site.redirects[URL] = LOGIN
    again = site.client.post(f"/documents/jobs/{job.id}/retry")
    assert again.status_code == 409 and again.json()["redirected_to"]
    assert "25 days" in site.text()


def test_adding_the_url_again_takes_what_is_there(site: Site) -> None:
    site.redirects[URL] = "https://example.com/handbook-2027"
    site.pages["https://example.com/handbook-2027"] = ("Holidays are 27 days.", '"x"')
    body = {"url": URL, "filename": NAME}
    job = site.client.post("/documents/from-url", json=body).json()
    assert wait_for_job(site.client, job["job_id"])["state"] == "done"
    assert site.meta().source_final_url == "https://example.com/handbook-2027"


def test_the_address_survives_a_re_index_its_settings_and_a_backup(site: Site) -> None:
    client = site.client
    client.patch(f"/documents/{NAME}/refresh-settings", json={"refresh_minutes": 90})
    job = client.post(f"/documents/{NAME}/reindex").json()
    assert wait_for_job(client, job["job_id"])["state"] == "done"
    assert site.meta().source_final_url == URL

    record_details(site.repository, site.settings, site.store, NAME)
    assert (site.store.details(NAME) or {})["source_final_url"] == URL
    backup = client.get("/export").content
    with zipfile.ZipFile(io.BytesIO(backup)) as archive:
        (document,) = json.loads(archive.read("manifest.json"))["documents"]
    assert document["source_final_url"] == URL
    client.delete(f"/documents/{NAME}").raise_for_status()
    client.post("/import", files={"file": ("b.zip", backup)}).raise_for_status()
    wait_until(lambda: site.repository.document_metadata(site.settings, NAME) is not None)
    wait_until(nothing_indexing)
    assert site.meta().source_final_url == URL


@pytest.mark.parametrize(
    ("known", "now"),
    [
        ("http://example.com/a", "https://example.com/a"),
        ("https://example.com/a", "https://example.com/a/"),
        ("https://example.com/a", "https://EXAMPLE.com/a"),
        ("https://example.com/a", "https://example.com/a#top"),
        ("https://example.com/a", "https://example.com:443/a"),
        ("https://bücher.example/a", "https://xn--bcher-kva.example/a"),
        ("https://other.example/x", "https://example.com/start"),  # where it was asked for
        (
            "https://store.example/f.pdf?X-Amz-Date=1&X-Amz-Signature=a",
            "https://store.example/f.pdf?X-Amz-Date=2&X-Amz-Signature=b",
        ),
        (None, "https://login.example.com/"),  # nothing known yet
    ],
)
def test_what_is_no_redirect_elsewhere(known: str | None, now: str) -> None:
    kept = final_address(known) if known else None
    assert not redirected_elsewhere("https://example.com/start", kept, now)


@pytest.mark.parametrize(
    "now",
    [
        "https://example.com/login?next=/a",
        "https://login.example.com/a",
        "https://example.com/A",
        "https://example.com/a?page=2",
        "https://example.com:8443/a",
        "https://example.com/a?sig=abc",
        "https://example.com/v2/a",
    ],
)
def test_what_is_another_page(now: str) -> None:
    assert redirected_elsewhere("https://example.com/start", "https://example.com/a", now)


def test_a_signed_address_is_kept_without_its_signature() -> None:
    signed = "https://s.example/f.pdf?X-Amz-Date=1&X-Amz-Signature=secret#p"
    assert final_address(signed) == "https://s.example/f.pdf"
    assert final_address("https://e.example/a?id=4#x") == "https://e.example/a?id=4"

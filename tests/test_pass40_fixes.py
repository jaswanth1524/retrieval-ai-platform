"""Pass 40: fixes from a review of the whole codebase."""

from __future__ import annotations

import hashlib
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from qdrant_client import QdrantClient

from tests.factories import make_test_settings
from tests.test_url_fetch import fetch, ok


def test_a_url_with_a_control_character_is_refused_not_a_server_error() -> None:
    # urlsplit keeps it; httpx refused it with InvalidURL, which isn't an HTTPError, so
    # it escaped every handler as a 500.
    from api.url_fetch import UrlFetchError

    for url in ("http://example.com/a\x01b", "https://example.com/x\x7f.xml"):
        with pytest.raises(UrlFetchError, match="control characters"):
            fetch(url, ok())


def test_one_bad_sitemap_named_in_robots_txt_does_not_fail_the_others() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument

    robots = b"Sitemap: https://site.example/bad\x7f.xml\nSitemap: https://site.example/pages.xml\n"
    pages = (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://site.example/a.html</loc></url></urlset>"
    )

    def fetch_listing(url: str) -> FetchedDocument:
        if url.endswith("robots.txt"):
            return FetchedDocument("robots.txt", robots, url)
        if url.endswith("pages.xml"):
            return FetchedDocument("s.xml", pages, url)
        return fetch(url, ok())  # the real checks, for the bad one

    found = read_sitemap("https://site.example/robots.txt", fetch_listing, same_host=True, limit=10)
    assert found.urls == ["https://site.example/a.html"]


def test_a_sitemap_read_stops_starting_child_sitemaps_once_out_of_time() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument

    index = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + b"".join(
            f"<sitemap><loc>https://site.example/p{i}.xml</loc></sitemap>".encode()
            for i in range(5)
        )
        + b"</sitemapindex>"
    )
    fetched: list[str] = []

    def slow(url: str) -> FetchedDocument:
        fetched.append(url)
        if url.endswith("sitemap.xml"):
            return FetchedDocument("s.xml", index, url)
        time.sleep(0.05)
        page = f"<url><loc>{url[:-4]}.html</loc></url>".encode()
        return FetchedDocument(
            "s.xml",
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + page + b"</urlset>",
            url,
        )

    found = read_sitemap(
        "https://site.example/sitemap.xml", slow, same_host=True, limit=100, budget_seconds=0.08
    )
    assert 1 <= len(found.urls) < 5
    assert len(fetched) < 6


def test_a_page_re_encoded_past_the_upload_limit_is_kept_as_downloaded() -> None:
    # Latin-1 re-encoded as UTF-8 doubles every accented byte: the size was checked
    # before, and a page at the limit was stored and queued at twice it.
    settings = make_test_settings(url_ingest_enabled=True, max_upload_bytes=4096)
    body = b"\xe9" * 4000
    kept = fetch(
        "https://example.com/a.txt", ok(body, "text/plain; charset=latin-1"), settings=settings
    )
    assert kept.content == body
    # One that still fits once re-encoded is re-encoded, as before.
    small = fetch(
        "https://example.com/b.txt",
        ok(b"\xe9" * 100, "text/plain; charset=latin-1"),
        settings=settings,
    )
    assert small.content == b"\xef\xbb\xbf" + "é".encode() * 100


def test_a_sitemap_page_refused_for_a_name_taken_meanwhile_is_not_a_failure() -> None:
    # A refusal (another source holds the name) must not notify ingest_failed or count
    # as an ingestion failure, as the other "kept the newer" preconditions don't.
    from api.document_ops import free_or_from
    from api.ingestion import IngestRefusedError
    from api.pipeline import IngestService
    from api.repository import VectorRepository
    from tests.test_pipeline import StaticEmbeddingProvider, make_embedding
    from tests.test_pipeline import make_settings as pipeline_settings

    settings = pipeline_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    check = free_or_from(repository, settings, "intro.html", "https://site.example/intro")
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "intro.html", b"<p>Uploaded by hand.</p>"
    )
    with pytest.raises(IngestRefusedError, match="from elsewhere"):
        check()


def test_a_sitemap_page_the_queue_never_had_room_for_says_why() -> None:
    from api import sitemap
    from api.url_fetch import BacklogFullError

    def full(*_: object) -> Any:
        raise BacklogFullError("full")

    job = SimpleNamespace(
        queue=SimpleNamespace(
            ingest_service=SimpleNamespace(settings=make_test_settings()),
            backlog=SimpleNamespace(has_room=lambda size: False),
        ),
        indexed={},
        lastmods={},
        fetch=full,
    )
    status = sitemap.ImportStatus("i", "u", "", 1, time.time())
    sitemap._import_pages(["https://a/1"], job, sleep=lambda _: None, status=status)  # type: ignore[arg-type]
    assert status.failed == 1
    assert status.problems and "queue stayed full" in status.problems[0]


def test_sitemap_import_status_leaves_out_the_query_string() -> None:
    from api import sitemap
    from api.routes.documents_jobs import _import_response

    status = sitemap.ImportStatus(
        "i", "https://cdn.example/sitemap.xml?X-Amz-Signature=secret", "", 1, time.time()
    )
    assert _import_response(status).url == "https://cdn.example/sitemap.xml"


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


def test_the_cli_waits_out_a_sane_retry_after_only() -> None:
    from cli.client import MAX_RETRY_AFTER_SECONDS, _retry_after

    def waited(value: str) -> float:
        return _retry_after(httpx.Response(429, headers={"Retry-After": value}))

    assert waited("nan") == 5.0 and waited("inf") == 5.0
    assert waited("86400") == MAX_RETRY_AFTER_SECONDS
    assert waited("2") == 2.0

"""Reading sitemaps, feeds and robots.txt: which pages are listed, and what is left out."""

from __future__ import annotations

import functools
import gzip
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.document_ops import held_by_another_source
from api.sitemap import SitemapError, SitemapPages, listed_entries, read_sitemap, select_pages
from api.url_fetch import FetchedDocument, UrlFetchError, fetch_document
from tests.factories import make_test_settings
from tests.helpers.answers import answering_client
from tests.helpers.servers import SITEMAP
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_url_fetch import fetch, ok, resolver, transport


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(url_ingest_enabled=True, max_archive_members=10)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as test_client:
        yield test_client
    clear_dependency_caches()


def _listed(xml: bytes, base_url: str) -> tuple[list[str], list[str]]:
    """The pages and the child sitemaps of a listing, without the dates."""

    entries, children = listed_entries(xml, base_url)
    return [url for url, _ in entries], children


def test_feeds_and_sitemaps_list_their_pages() -> None:
    pages, children = _listed(SITEMAP, "https://example.com/sitemap.xml")
    assert len(pages) == 4 and children == []
    kept, left_out = select_pages(pages, "https://example.com/s.xml", same_host=True, limit=10)
    assert kept == ["https://example.com/a.txt", "https://example.com/b.txt"] and left_out == 2

    rss = b"<rss><channel><item><link>/post-1</link></item></channel></rss>"
    assert _listed(rss, "https://blog.example.com/feed")[0] == ["https://blog.example.com/post-1"]
    atom = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        b'<link rel="enclosure" href="/x.mp3"/><link href="https://example.com/p"/>'
        b"</entry></feed>"
    )
    assert _listed(atom, "https://example.com/atom")[0] == ["https://example.com/p"]
    index = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<sitemap><loc>https://example.com/pages.xml</loc></sitemap></sitemapindex>"
    )
    assert _listed(index, "https://example.com/")[1] == ["https://example.com/pages.xml"]
    with pytest.raises(SitemapError, match="DTD"):
        _listed(b'<!DOCTYPE x [<!ENTITY a "b">]><urlset/>', "https://example.com/")
    with pytest.raises(SitemapError):
        _listed(b"<html/>", "https://example.com/")


def test_a_page_that_is_not_a_sitemap_is_a_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html></html>", headers={"content-type": "text/html"})

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    response = client.post("/documents/from-sitemap", json={"url": "https://example.com/"})
    assert response.status_code == 400


def test_a_latin1_sitemap_keeps_its_accented_urls() -> None:
    from api.url_fetch import _with_declared_charset

    body = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>'
        "<urlset><url><loc>https://example.com/café</loc></url></urlset>"
    ).encode("latin-1")
    recoded = _with_declared_charset(body, "text/xml; charset=ISO-8859-1")
    assert _listed(recoded, "https://example.com/")[0] == ["https://example.com/café"]


def test_a_date_only_lastmod_counts_as_the_end_of_that_day() -> None:
    from datetime import UTC, datetime

    from api.sitemap import _parse_lastmod

    assert _parse_lastmod("2026-11-07") == datetime(2026, 11, 7, 23, 59, 59, tzinfo=UTC).timestamp()
    assert (
        _parse_lastmod("2026-11-07T08:00:00Z") == datetime(2026, 11, 7, 8, tzinfo=UTC).timestamp()
    )
    assert _parse_lastmod("Sat, 07 Nov 2026 08:00:00 GMT") is not None
    assert _parse_lastmod("soon") is None


def test_a_sitemap_index_cannot_send_the_server_to_other_hosts() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument

    index = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<sitemap><loc>https://site.example/pages.xml</loc></sitemap>"
        b"<sitemap><loc>https://internal.example/secret.xml</loc></sitemap>"
        b"</sitemapindex>"
    )
    pages = (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://site.example/a.html</loc></url></urlset>"
    )
    fetched: list[str] = []

    def fetch(url: str) -> FetchedDocument:
        fetched.append(url)
        content = index if url.endswith("sitemap.xml") else pages
        return FetchedDocument("s.xml", content, url)

    found = read_sitemap("https://site.example/sitemap.xml", fetch, same_host=True, limit=10)
    assert found.urls == ["https://site.example/a.html"]
    assert "https://internal.example/secret.xml" not in fetched


def test_a_listing_past_the_protocol_limit_is_read_as_a_stream_and_capped(monkeypatch):
    from api import sitemap

    monkeypatch.setattr(sitemap, "MAX_LISTED_ENTRIES", 3)
    xml = (
        b"<urlset>" + b"".join(b"<url><loc>/p%d</loc></url>" % n for n in range(10)) + b"</urlset>"
    )
    pages, children = _listed(xml, "https://example.com/")
    assert pages == ["https://example.com/p0", "https://example.com/p1", "https://example.com/p2"]
    assert children == []
    # A <url> nested inside another element isn't a top-level entry.
    nested = b"<urlset><x><url><loc>/deep</loc></url></x><url><loc>/top</loc></url></urlset>"
    assert _listed(nested, "https://example.com/")[0] == ["https://example.com/top"]


def test_a_sitemap_dry_run_lists_its_pages_and_fetches_none(monkeypatch: Any) -> None:
    import functools

    import httpx

    from api.url_fetch import fetch_document
    from tests.factories import wait_until
    from tests.helpers.servers import SITEMAP
    from tests.test_url_fetch import resolver, transport

    pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        pages.append(request.url.path)
        return httpx.Response(
            200,
            content=f"Intro\nThe page {request.url.path}".encode(),
            headers={"content-type": "text/plain"},
        )

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    with answering_client("unused", url_ingest_enabled=True) as client:
        body = {"url": "https://example.com/sitemap.xml", "dry_run": True}
        dry = client.post("/documents/from-sitemap", json=body).json()
        assert dry["import_id"] is None and pages == []
        assert [(p["url"], p["state"]) for p in dry["pages"]] == [
            ("https://example.com/a.txt", "new"),
            ("https://example.com/b.txt", "new"),
        ]
        client.post("/documents/from-sitemap", json={"url": body["url"]})
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 2)
        again = client.post("/documents/from-sitemap", json=body).json()
        assert {p["state"] for p in again["pages"]} == {"check"}
    clear_dependency_caches()


def test_the_robots_fallback_reads_a_gzipped_robots_txt() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument

    robots = gzip.compress(b"Sitemap: https://example.com/s.xml\n")
    sitemap = (
        b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/p</loc></url></urlset>"
    )
    pages = {
        "https://example.com/": b"<html>not a sitemap</html>",
        "https://example.com/robots.txt": robots,
        "https://example.com/s.xml": sitemap,
    }
    found = read_sitemap(
        "https://example.com/",
        lambda url: FetchedDocument("x", pages[url], url),
        same_host=True,
        limit=10,
    )
    assert "https://example.com/p" in str(found)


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


def _index(count: int) -> bytes:
    return (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + b"".join(
            f"<sitemap><loc>https://site.example/p{i}.xml</loc></sitemap>".encode()
            for i in range(count)
        )
        + b"</sitemapindex>"
    )


def test_child_sitemaps_not_read_are_reported_not_only_logged() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument, UrlFetchError

    def fetch(url: str) -> FetchedDocument:
        if url.endswith("sitemap.xml"):
            return FetchedDocument("s.xml", _index(5), url)
        if url.endswith("p1.xml"):
            raise UrlFetchError("The site answered 500.")
        time.sleep(0.05)
        page = f"<url><loc>{url[:-4]}.html</loc></url>".encode()
        return FetchedDocument(
            "s.xml",
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + page + b"</urlset>",
            url,
        )

    found = read_sitemap(
        "https://site.example/sitemap.xml", fetch, same_host=True, limit=100, budget_seconds=0.12
    )
    whys = dict(found.problems)
    assert whys["https://site.example/p1.xml"] == "this sitemap could not be read"
    assert "not read: out of time" in whys["https://site.example/sitemap.xml"]


def test_a_sitemap_import_status_lists_what_reading_the_listing_left_out() -> None:
    from api import sitemap

    job = SimpleNamespace(
        queue=SimpleNamespace(ingest_service=SimpleNamespace(settings=make_test_settings()))
    )
    original = sitemap._executor

    class Refusing:
        def submit(self, *_: object) -> None:
            raise RuntimeError("shutting down")

    sitemap._executor = lambda: Refusing()  # type: ignore[assignment,return-value]
    try:
        status = sitemap.start_page_import(
            [],
            job,  # type: ignore[arg-type]
            "https://site.example/sitemap.xml",
            problems=[
                ("https://site.example/p1.xml?token=secret", "this sitemap could not be read")
            ],
        )
    finally:
        sitemap._executor = original
    assert status.problems == ["https://site.example/p1.xml: this sitemap could not be read"]


def test_one_malformed_url_does_not_fail_a_sitemap() -> None:
    def listing(kind: str, entry: str, *urls: str) -> bytes:
        entries = "".join(f"<{entry}><loc>{url}</loc></{entry}>" for url in urls)
        return f"<{kind}>{entries}</{kind}>".encode()

    site = "http://e.com"
    served = {
        f"{site}/index.xml": listing("sitemapindex", "sitemap", "http://[bad", f"{site}/s.xml"),
        f"{site}/s.xml": listing("urlset", "url", "http://[bad", f"{site}/ok"),
    }

    def fetch(url: str) -> FetchedDocument:
        if url not in served:  # as the real fetch refuses it
            raise UrlFetchError("The URL is not valid.")
        return FetchedDocument(filename="s.xml", content=served[url], final_url=url)

    for same_host in (True, False):
        found = read_sitemap(f"{site}/index.xml", fetch, same_host=same_host, limit=10)
        assert found.urls == [f"{site}/ok"]
        assert found.left_out == 1


def _feed(items: str) -> bytes:
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


def _read_feed(content: bytes) -> SitemapPages:
    url = "https://example.com/feed.xml"
    page = FetchedDocument("feed.xml", content, url)
    return read_sitemap(url, lambda _: page, same_host=True, limit=10)


def test_a_page_listed_once_for_each_of_its_parts_is_fetched_once() -> None:
    """A changelog's feed links each release to "/changelog#v2": the same page, which was
    fetched and stored for every one of them."""

    found = _read_feed(
        _feed(
            "<item><link>/changelog#v2</link><pubDate>07 Dec 2026 10:00:00 GMT</pubDate></item>"
            "<item><link>/changelog#v1</link><pubDate>07 Nov 2026 10:00:00 GMT</pubDate></item>"
            "<item><link>/about</link></item>"
        )
    )
    assert found.urls == ["https://example.com/changelog", "https://example.com/about"]
    assert found.left_out == 1
    # The latest change counts, not the last one listed.
    assert found.lastmods == {"https://example.com/changelog": 1796637600.0}


def test_a_page_stored_under_a_link_to_its_part_is_still_its_own() -> None:
    identity = SimpleNamespace(content_identity=lambda *_: ("hash", "https://example.com/a#v1"))
    settings = make_test_settings()
    for url, another in (("https://example.com/a", False), ("https://example.com/b", True)):
        assert held_by_another_source(identity, settings, "a.html", url) is another  # type: ignore[arg-type]


def test_a_feed_item_with_only_a_permalink_is_listed() -> None:
    found = _read_feed(
        _feed(
            "<item><guid>https://example.com/a</guid></item>"
            '<item><guid isPermaLink="false">https://example.com/no</guid></item>'
            "<item><link>/b</link><guid>https://example.com/b?id=1</guid></item>"
            "<item><guid>tag-7</guid></item>"
        )
    )
    assert found.urls == ["https://example.com/a", "https://example.com/b"]

"""What a sitemap import spends its page limit on, and what it says wasn't read."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import api.sitemap as sitemap
from api.dependencies import clear_dependency_caches
from api.url_fetch import FetchedDocument, UrlFetchError
from cli.__main__ import main
from cli.client import DocragClient
from tests.factories import nothing_indexing, wait_until
from tests.helpers.servers import sitemap_client


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(sitemap, "_imports", type(sitemap._imports)())  # noqa: SLF001
    yield
    clear_dependency_caches()


def _urlset(*urls: str, lastmod: str = "") -> bytes:
    dated = f"<lastmod>{lastmod}</lastmod>" if lastmod else ""
    return f"<urlset>{''.join(f'<url><loc>{u}</loc>{dated}</url>' for u in urls)}</urlset>".encode()


def _index(*urls: str) -> bytes:
    listed = "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in urls)
    return f"<sitemapindex>{listed}</sitemapindex>".encode()


class Site:
    def __init__(self, listings: dict[str, bytes]) -> None:
        self.listings = listings
        self.dead: set[str] = set()
        self.fetched: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in self.listings:
            return httpx.Response(200, content=self.listings[path])
        self.fetched.append(path)
        if path in self.dead:
            return httpx.Response(404)
        if request.headers.get("if-none-match") == f'"{path}"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=f"Intro\nThe page at {path}.".encode(),
            headers={"content-type": "text/plain", "etag": f'"{path}"'},
        )


Run = Callable[..., dict[str, Any]]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Site], tuple[TestClient, Run]]]:
    opened: list[TestClient] = []

    def start(site: Site) -> tuple[TestClient, Run]:
        client = sitemap_client(monkeypatch, site)
        assert isinstance(client, TestClient)
        client.__enter__()
        opened.append(client)

        def once(**body: Any) -> dict[str, Any]:
            site.fetched.clear()
            sent = {"url": "https://example.com/sitemap.xml", **body}
            started = client.post("/documents/from-sitemap", json=sent)
            assert started.status_code == 202, started.text
            path = f"/documents/sitemap-imports/{started.json()['import_id']}"
            wait_until(lambda: client.get(path).json()["state"] == "done", timeout=60)
            wait_until(nothing_indexing, timeout=60)
            status: dict[str, Any] = client.get(path).json()
            return status | {"answer": started.json()}

        return client, once

    yield start
    for client in opened:
        client.__exit__(None, None, None)


def _pages(count: int, folder: str = "") -> list[str]:
    return [f"https://example.com{folder}/p{number}.txt" for number in range(count)]


def test_a_site_larger_than_the_limit_is_complete_after_a_few_runs(run: Any) -> None:
    client, once = run(Site({"/sitemap.xml": _urlset(*_pages(25))}))
    for expected in (10, 20, 25):
        once(max_pages=10)
        assert len(client.get("/documents").json()["filenames"]) == expected


def test_pages_that_cannot_be_read_do_not_hold_back_the_others(run: Any) -> None:
    site = Site({"/sitemap.xml": _urlset(*_pages(8))})
    site.dead = {f"/p{number}.txt" for number in range(4)}
    client, once = run(site)
    assert once(max_pages=4)["failed"] == 4
    assert once(max_pages=4)["queued"] == 4
    # All tried: the ones tried longest ago come first, in turn with the indexed ones.
    once(max_pages=4)
    assert site.fetched == [f"/p{number}.txt" for number in range(4)]
    assert once(max_pages=4)["unchanged"] == 4


def test_pages_unchanged_by_the_sitemaps_date_leave_the_limit_to_the_rest(run: Any) -> None:
    old, new = _pages(3), _pages(3, "/new")
    site = Site({"/sitemap.xml": _urlset(*old, lastmod="2001-01-01")})
    client, once = run(site)
    once(max_pages=3)
    dated = _urlset(*old, lastmod="2001-01-01").replace(b"</urlset>", b"")
    site.listings["/sitemap.xml"] = dated + _urlset(*new).replace(b"<urlset>", b"")
    assert once(max_pages=3)["queued"] == 3
    assert site.fetched == ["/new/p0.txt", "/new/p1.txt", "/new/p2.txt"]


def test_pages_an_unfinished_import_will_fetch_are_not_taken_again() -> None:
    first, second = _pages(4)[:2], _pages(4)[2:]
    waiting = sitemap.ImportStatus("i", "", "w", 2, 5.0, pages=first)
    sitemap._remember(waiting)  # noqa: SLF001
    found = _read({"/sitemap.xml": _urlset(*first, *second)}, limit=2, workspace="w")
    assert found.urls == second


def _read(listings: dict[str, bytes], *, limit: int, workspace: str = "") -> sitemap.SitemapPages:
    def fetch(url: str) -> FetchedDocument:
        path = url.removeprefix("https://example.com")
        if path not in listings:
            raise UrlFetchError("The URL answered 404; nothing was fetched.")
        return FetchedDocument("s.xml", listings[path], url)

    return sitemap.read_sitemap(
        "https://example.com/sitemap.xml",
        fetch,
        same_host=True,
        limit=limit,
        tried=sitemap.tried_pages(workspace),
    )


def test_entries_that_cannot_be_used_do_not_use_up_the_limit() -> None:
    bad = [
        "https://elsewhere.example/a",
        "https://user:pw@example.com/a",
        "https://example.com:notaport/a",
        "ftp://example.com/a",
        "https://example.com/" + "a" * 5000,
    ]
    listings = {
        "/sitemap.xml": _index("https://example.com/a.xml", "https://example.com/b.xml"),
        "/a.xml": _urlset(*bad, "https://example.com/one", "https://example.com/one#part"),
        "/b.xml": _urlset("https://example.com/two", "https://example.com/three"),
    }
    found = _read(listings, limit=2)
    assert found.urls == ["https://example.com/one", "https://example.com/two"]
    assert found.left_out == 7 and found.problems == []


def test_the_sitemaps_that_were_not_read_are_said() -> None:
    names = [f"/s{number}.xml" for number in range(12)]
    listings = {name: _urlset(f"https://example.com/{name[1:-4]}") for name in names}
    listings["/s1.xml"] = _index("https://example.com/deeper.xml")
    children = [f"https://example.com{name}" for name in names]
    listings["/sitemap.xml"] = _index(*children, "https://elsewhere.example/s.xml")

    everything = [why for _, why in _read(listings, limit=100).problems]
    assert [why.split(" ")[0] for why in everything] == ["1", "it", "2"]
    assert "another site" in everything[0]
    assert "sitemaps of its own" in everything[1]
    assert "own address" in everything[2]

    limited = [why for _, why in _read(listings, limit=2).problems]
    assert any(why.startswith("7 of its sitemaps not read: the limit of 2") for why in limited)


def test_the_answer_carries_the_notes_also_for_a_dry_run(run: Any) -> None:
    listing = _index("https://example.com/gone.xml", "https://example.com/a.xml")
    listings = {"/sitemap.xml": listing, "/a.xml": _urlset(*_pages(2))}
    site = Site(listings)
    site.dead = {"/gone.xml"}
    client, once = run(site)
    said = "https://example.com/gone.xml: this sitemap could not be read"
    body = {"url": "https://example.com/sitemap.xml", "dry_run": True}
    assert client.post("/documents/from-sitemap", json=body).json()["notes"] == [said]
    result = once()
    assert result["answer"]["notes"] == [said] and result["problems"] == [said]


@pytest.mark.parametrize("extra", [["--dry-run"], []])
def test_the_command_line_prints_them(extra: list[str]) -> None:
    answer = {
        "urls": ["https://example.com/a"],
        "left_out": 0,
        "child_sitemaps": 1,
        "import_id": "i",
        "pages": [{"url": "https://example.com/a", "state": "new"}],
        "notes": ["https://example.com/s.xml: this sitemap could not be read"],
    }
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(202, json=answer)),
        base_url="http://server",
    )
    out = io.StringIO()
    args = ["add-url", "https://example.com/sitemap.xml", "--sitemap", *extra]
    assert main(args, client=DocragClient("http://server", http=http), out=out) == 0
    assert "this sitemap could not be read" in out.getvalue()

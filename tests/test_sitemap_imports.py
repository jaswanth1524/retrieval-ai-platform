"""Importing a site's pages: names, unchanged pages, other imports and how each page ended."""

from __future__ import annotations

import functools
import io
import time
import zipfile
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.url_fetch import fetch_document
from tests.factories import make_test_settings, wait_until
from tests.helpers.servers import SITEMAP, sitemap_client
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_url_fetch import resolver, transport


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(url_ingest_enabled=True, max_archive_members=10)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as test_client:
        yield test_client
    clear_dependency_caches()


def _listed(client: TestClient) -> dict[str, Any]:
    return dict(client.get("/documents").json())


def test_a_sitemaps_pages_are_fetched_and_queued_in_the_background(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        return httpx.Response(
            200,
            content=f"Intro\nThe page {request.url.path}".encode(),
            headers={"content-type": "text/plain"},
        )

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)

    response = client.post(
        "/documents/from-sitemap",
        json={"url": "https://example.com/sitemap.xml", "tags": ["site"], "refresh_minutes": 60},
    )

    assert response.status_code == 202, response.text
    assert {k: v for k, v in response.json().items() if k not in ("import_id", "pages")} == {
        "urls": ["https://example.com/a.txt", "https://example.com/b.txt"],
        "left_out": 2,
        "child_sitemaps": 0,
        "notes": [],
    }
    wait_until(lambda: sorted(_listed(client)["filenames"]) == ["a.txt", "b.txt"])
    listing = _listed(client)
    assert listing["tags"]["a.txt"] == ["site"]
    assert listing["source_urls"]["b.txt"] == "https://example.com/b.txt"


def test_the_cli_ingests_a_zip_and_adds_a_sitemap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from cli.__main__ import main
    from cli.client import DocragClient

    archive = tmp_path / "docs.zip"
    archive.write_bytes(_zip({"a.md": b"# A\nalpha", "b.bin": b"x"}))
    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    out = io.StringIO()
    assert main(["ingest", str(archive)], client=docrag, out=out) == 0
    assert "1 indexed, 0 failed, 1 skipped" in out.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        return httpx.Response(200, content=b"Intro\npage", headers={"content-type": "text/plain"})

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    out = io.StringIO()
    assert (
        main(
            ["add-url", "https://example.com/sitemap.xml", "--sitemap", "--max-pages", "1"],
            client=docrag,
            out=out,
        )
        == 0
    )
    assert "1 page(s) being added in the background (3 left out)" in out.getvalue()


def test_a_sitemap_page_never_takes_another_sources_name() -> None:
    from api.sitemap import page_name

    known: dict[str, str | None] = {"intro.html": "https://example.com/docs/intro/"}
    # Its own document: updated in place.
    assert page_name("https://example.com/docs/intro/", "intro.html", known) == "intro.html"
    # Another page with the same last segment, an upload, a query string.
    assert (
        page_name("https://example.com/blog/intro/", "intro.html", known)
        == "example.com_blog_intro.html"
    )
    known["report.pdf"] = None
    assert (
        page_name("https://example.com/files/report.pdf", "report.pdf", known)
        == "example.com_files_report.pdf"
    )
    assert page_name("https://example.com/p?id=2", "intro.html", known).startswith(
        "example.com_p_id_2"
    )
    # Even the long name taken: a short hash of the URL.
    known["example.com_blog_intro.html"] = "https://example.com/blog/intro"
    renamed = page_name("https://example.com/blog/intro/", "intro.html", known)
    assert renamed.startswith("example.com_blog_intro_") and renamed.endswith(".html")
    long_url = "https://example.com/" + "/".join(["segment"] * 80)
    assert len(page_name(long_url, "intro.html", known).encode()) <= 255


def test_two_pages_with_one_name_are_both_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    import functools
    from collections.abc import Iterator

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from api.url_fetch import fetch_document
    from tests.factories import wait_until
    from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait
    from tests.test_url_fetch import resolver, transport

    sitemap = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://example.com/docs/notes.txt</loc></url>
      <url><loc>https://example.com/blog/notes.txt</loc></url>
    </urlset>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=sitemap, headers={"content-type": "text/xml"})
        body = f"Intro\nThe page {request.url.path}".encode()
        return httpx.Response(200, content=body, headers={"content-type": "text/plain"})

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    clear_dependency_caches()
    app = hermetic_app(make_settings(url_ingest_enabled=True), QdrantClient(":memory:"))

    def listed(client: TestClient) -> list[str]:
        return sorted(client.get("/documents").json()["filenames"])

    with TestClient(app) as client:
        # An upload already holds one of the names.
        assert upload_and_wait(client, "readme.txt", b"Intro\nmine")["state"] == "done"
        response = client.post(
            "/documents/from-sitemap", json={"url": "https://example.com/sitemap.xml"}
        )
        assert response.status_code == 202, response.text
        wait_until(lambda: len(listed(client)) == 3)
        assert listed(client) == ["example.com_blog_notes.txt", "notes.txt", "readme.txt"]
    clear_dependency_caches()
    _ = Iterator


def test_a_workspace_is_not_deleted_under_a_sitemap_import(tmp_path: object) -> None:
    import threading
    from types import SimpleNamespace
    from typing import Any, cast

    from api.sitemap import PageImport, importing_into, start_page_import
    from tests.factories import wait_until

    release = threading.Event()

    def fetch(url: str, *_: Any) -> Any:
        release.wait(5)
        raise RuntimeError("not fetched")

    queue = SimpleNamespace(
        ingest_service=SimpleNamespace(
            settings=make_test_settings().model_copy(update={"qdrant_collection": "docs__ws_x"})
        ),
        backlog=SimpleNamespace(has_room=lambda size: True),
    )
    job = PageImport(
        queue=cast(Any, queue),
        raw_store=None,
        fetch=fetch,
        tags=None,
        refresh_minutes=None,
        known={},
    )
    start_page_import(["https://example.com/a.txt"], job)
    assert importing_into("docs__ws_x") and not importing_into("docs")
    release.set()
    wait_until(lambda: not importing_into("docs__ws_x"))


def test_a_second_import_skips_pages_that_did_not_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gzip

    import httpx

    from tests.factories import wait_until

    fetched: list[str] = []
    child = gzip.compress(
        b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://example.com/a.txt</loc><lastmod>2001-01-01</lastmod></url>
        <url><loc>https://example.com/b.txt</loc></url>
        </urlset>"""
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(
                200, content=b"<html></html>", headers={"content-type": "text/html"}
            )
        if path == "/robots.txt":
            body = b"User-agent: *\nSitemap: https://example.com/pages.xml.gz\n"
            return httpx.Response(200, content=body, headers={"content-type": "text/plain"})
        if path == "/pages.xml.gz":
            return httpx.Response(200, content=child, headers={"content-type": "application/gzip"})
        fetched.append(path)
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=f"Intro\nThe page {path}".encode(),
            headers={"content-type": "text/plain", "etag": '"v1"'},
        )

    from fastapi.testclient import TestClient

    client = sitemap_client(monkeypatch, handler)
    assert isinstance(client, TestClient)
    with client:
        # The site's address: its robots.txt names a gzipped sitemap.
        first = client.post("/documents/from-sitemap", json={"url": "https://example.com/"})
        assert first.status_code == 202, first.text
        assert first.json()["urls"] == ["https://example.com/a.txt", "https://example.com/b.txt"]
        import_id = first.json()["import_id"]
        wait_until(
            lambda: client.get(f"/documents/sitemap-imports/{import_id}").json()["state"] == "done"
        )
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 2)
        status = client.get(f"/documents/sitemap-imports/{import_id}").json()
        assert (status["queued"], status["total"], status["done"]) == (2, 2, 2)
        fetched.clear()

        again = client.post("/documents/from-sitemap", json={"url": "https://example.com/"})
        second_id = again.json()["import_id"]
        wait_until(
            lambda: client.get(f"/documents/sitemap-imports/{second_id}").json()["state"] == "done"
        )
        status = client.get(f"/documents/sitemap-imports/{second_id}").json()
        # a.txt: listed as changed in 2001, before it was indexed — not fetched at all;
        # b.txt: no date, fetched conditionally, and the server said 304.
        assert status["unchanged"] == 2 and status["queued"] == 0
        assert fetched == ["/b.txt"]
        listed = client.get("/documents/sitemap-imports").json()["imports"]
        assert [item["id"] for item in listed][:2] == [second_id, import_id]
        assert client.get("/documents/sitemap-imports/nope").status_code == 404
        assert client.delete(f"/documents/sitemap-imports/{second_id}").status_code == 409


def test_an_import_is_cancelled_before_its_next_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    import httpx
    from fastapi.testclient import TestClient

    from tests.factories import wait_until

    release = threading.Event()
    sitemap = (
        b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">"""
        + b"".join(f"<url><loc>https://example.com/p{n}.txt</loc></url>".encode() for n in range(5))
        + b"</urlset>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=sitemap, headers={"content-type": "text/xml"})
        release.wait(5)
        return httpx.Response(200, content=b"Intro\npage", headers={"content-type": "text/plain"})

    client = sitemap_client(monkeypatch, handler)
    assert isinstance(client, TestClient)
    with client:
        started = client.post(
            "/documents/from-sitemap", json={"url": "https://example.com/sitemap.xml"}
        ).json()
        cancelled = client.delete(f"/documents/sitemap-imports/{started['import_id']}")
        assert cancelled.status_code == 202 and cancelled.json()["state"] == "cancelling"
        release.set()
        wait_until(
            lambda: (
                client.get(f"/documents/sitemap-imports/{started['import_id']}").json()["state"]
                == "cancelled"
            )
        )
        status = client.get(f"/documents/sitemap-imports/{started['import_id']}").json()
        assert status["cancelled_pages"] >= 4 and status["done"] == 5


def test_the_cli_waits_for_a_sitemap_import(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import time

    import httpx
    from fastapi.testclient import TestClient

    from cli.__main__ import main
    from cli.client import DocragClient

    sitemap = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://example.com/a.txt</loc></url></urlset>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=sitemap, headers={"content-type": "text/xml"})
        return httpx.Response(200, content=b"Intro\npage", headers={"content-type": "text/plain"})

    client = sitemap_client(monkeypatch, handler)
    assert isinstance(client, TestClient)
    with client:
        docrag = DocragClient("http://testserver", None, http=client, sleep=time.sleep)
        out = io.StringIO()
        code = main(
            ["add-url", "https://example.com/sitemap.xml", "--sitemap", "--wait"],
            client=docrag,
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "1 queued, 0 unchanged, 0 failed, 0 skipped of 1 page(s)" in out.getvalue()


def test_the_cli_lists_and_cancels_sitemap_imports() -> None:
    import argparse
    import io

    from cli.admin_commands import cmd_imports

    calls: list[tuple[str, str]] = []

    class _Client:
        def sitemap_imports(self) -> list[dict[str, Any]]:
            calls.append(("list", ""))
            item = {"id": "s1", "state": "running", "done": 3, "total": 9, "queued": 2}
            return [{**item, "unchanged": 1, "failed": 0, "url": "https://x/sitemap.xml"}]

        def cancel_sitemap_import(self, import_id: str) -> dict[str, Any]:
            calls.append(("cancel", import_id))
            return {"id": import_id, "state": "cancelling"}

    out = io.StringIO()
    listed = argparse.Namespace(sitemaps=True, cancel=None, json=False)
    assert cmd_imports(_Client(), listed, out) == 0  # type: ignore[arg-type]
    assert "s1  running    3/9 pages: queued 2" in out.getvalue()
    stop = argparse.Namespace(sitemaps=True, cancel="s1", json=False)
    assert cmd_imports(_Client(), stop, io.StringIO()) == 0  # type: ignore[arg-type]
    assert calls == [("list", ""), ("cancel", "s1")]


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

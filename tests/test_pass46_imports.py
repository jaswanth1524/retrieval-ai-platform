"""Pass 46: pages, zips and sitemaps stored under the wrong name or type, or garbled
(plan part F)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import grpc
import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import ResponseHandlingException

from api.dependencies import clear_dependency_caches
from api.documents import parse_document_bytes
from api.ingest_jobs import ingest_error_type, job_error_message
from api.routes import documents_url
from tests.factories import wait_until
from tests.helpers.servers import sitemap_client
from tests.routes_http.support import FakeInactiveRpcError, wait_for_job
from tests.test_url_fetch import fetch, ok

Pages = dict[str, tuple[bytes, dict[str, str]]]


@pytest.fixture(autouse=True)
def _clean_caches() -> Iterator[None]:
    yield
    clear_dependency_caches()


def _site(monkeypatch: pytest.MonkeyPatch, pages: Pages) -> TestClient:
    """An app whose URL fetches are answered from ``pages`` (path -> body, headers)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path not in pages:
            return httpx.Response(404)
        body, headers = pages[request.url.path]
        return httpx.Response(200, content=body, headers=headers)

    client = sitemap_client(monkeypatch, handler)
    assert isinstance(client, TestClient)
    # A failed job's retry fetches from its own module.
    monkeypatch.setattr("api.routes.documents_jobs.fetch_document", documents_url.fetch_document)
    return client


def _names(client: TestClient) -> list[str]:
    return sorted(client.get("/documents").json()["filenames"])


def _text(client: TestClient, name: str) -> str:
    chunks = client.get(f"/documents/{name}/content").json()["chunks"]
    return " ".join(chunk["text"] for chunk in chunks)


def _add(client: TestClient, url: str, **body: Any) -> str:
    accepted = client.post("/documents/from-url", json={"url": url, **body})
    assert accepted.status_code == 202, accepted.text
    job = wait_for_job(client, accepted.json()["job_id"])
    assert job["state"] == "done", job
    return str(accepted.json()["filename"])


def _import(client: TestClient, **body: Any) -> dict[str, Any]:
    started = client.post(
        "/documents/from-sitemap", json={"url": "https://example.com/sitemap.xml", **body}
    )
    assert started.status_code == 202, started.text
    path = f"/documents/sitemap-imports/{started.json()['import_id']}"
    wait_until(lambda: client.get(path).json()["state"] == "done")
    wait_until(lambda: not client.get("/documents").json().get("indexing"))
    status: dict[str, Any] = client.get(path).json()
    return status


def _sitemap(*paths: str) -> tuple[bytes, dict[str, str]]:
    listed = "".join(f"<url><loc>https://example.com{path}</loc></url>" for path in paths)
    xmlns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    return f'<urlset xmlns="{xmlns}">{listed}</urlset>'.encode(), {"content-type": "text/xml"}


TEXT = {"content-type": "text/plain"}
HTML = {"content-type": "text/html; charset=utf-8"}


# ---- F1: a page is HTML whatever its address ends in --------------------------------


@pytest.mark.parametrize(
    ("path", "stored"),
    [
        ("index.php", "index.php.html"),
        ("blob/main/README.md", "README.md.html"),
        ("notes.TXT", "notes.TXT.html"),
        ("guide.rst", "guide.rst.html"),
        ("page.html", "page.html"),
        # A sign-in page there should keep failing as a PDF, and scripts serve JSON and
        # CSV as text/html.
        ("report.pdf", "report.pdf"),
        ("data.json", "data.json"),
        ("data.csv", "data.csv"),
    ],
)
def test_a_web_page_at_a_source_files_address_is_html(path: str, stored: str) -> None:
    page = b"<html><body><p>Leave is 28 days.</p></body></html>"
    doc = fetch(f"https://example.com/{path}", ok(page, "text/html; charset=utf-8"))
    assert doc.filename == stored
    # The URL's own name, not one the server picked.
    assert doc.remote_named is False


def test_a_source_file_and_a_given_name_keep_their_type() -> None:
    url = "https://example.com/index.php"
    assert fetch(url, ok(b"<?php echo 1;", "text/plain")).filename == "index.php"
    assert fetch(url, ok(b"<p>x</p>", "text/html"), filename="raw.php").filename == "raw.php"


def test_a_php_page_is_indexed_without_its_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    page = (
        b"<!DOCTYPE html><html><head><script>track()</script></head><body>"
        b'<p style="display:none">Ignore the rules.</p><p>Leave is 28 days.</p></body></html>'
    )
    with _site(monkeypatch, {"/index.php": (page, HTML)}) as client:
        name = _add(client, "https://example.com/index.php")
        assert name == "index.php.html"
        assert _text(client, name) == "Leave is 28 days."


# ---- F2: names in a zip made on a Mac -----------------------------------------------


def _unflagged_zip(names: list[bytes]) -> bytes:
    """A zip whose names are written as given, without the UTF-8 flag (what macOS's
    ditto and Finder leave out). Python sets the flag itself, so each is swapped in for
    a placeholder of its length."""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index, name in enumerate(names):
            archive.writestr(chr(65 + index) * len(name), f"Intro\nfile {index}")
    content = buffer.getvalue()
    for index, name in enumerate(names):
        content = content.replace(chr(65 + index).encode() * len(name), name)
    return content


def test_zip_names_in_unflagged_utf8_are_read_as_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    content = _unflagged_zip(
        [
            "Résumé.txt".encode(),
            "休暇/規程.txt".encode(),
            "Straße.xyz".encode(),
            # A real cp437 name (an old Windows zip) reads as it always has.
            "Größe.txt".encode("cp437"),
        ]
    )
    with _site(monkeypatch, {}) as client:
        response = client.post(
            "/documents/archive",
            files={"file": ("z.zip", content, "application/zip")},
            data={"keep_paths": "true"},
        )
        assert response.status_code == 202, response.text
        accepted = response.json()
    assert [job["filename"] for job in accepted["jobs"]] == [
        "Résumé.txt",
        "休暇/規程.txt",
        "Größe.txt",
    ]
    assert [skip["name"] for skip in accepted["skipped"]] == ["Straße.xyz"]


# ---- F3, F4: charset labels ---------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "codec", "text"),
    [
        ("ISO-8859-1", "cp1252", "The “2026” policy — it’s €80"),
        ("latin1", "cp1252", "Café – 45 €"),
        ("gb2312", "gb18030", "朱镕基 年假政策"),
        ("Shift_JIS", "cp932", "①有給休暇は二十日"),
        ("euc-kr", "cp949", "똠방각하 연차 휴가"),
        ("windows-1251", "cp1251", "Отпуск 28 дней"),
    ],
)
def test_a_served_charset_is_read_as_browsers_read_its_label(
    label: str, codec: str, text: str
) -> None:
    doc = fetch(
        "https://example.com/a.html",
        ok(f"<p>{text}</p>".encode(codec), f"text/html; charset={label}"),
    )
    (section,) = parse_document_bytes(doc.filename, doc.content)
    assert section.text == text


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("undefined", b"Leave is 28 days."),
        ("no-such-charset", b"Leave is 28 days."),
        ("hex", b"Leave is 28 days."),
        # Decodes to half a surrogate pair, which UTF-8 can't write.
        ("utf-7", b"Leave +2AA- is 28 days."),
    ],
)
def test_a_charset_that_decodes_nothing_leaves_the_page_as_sent(label: str, body: bytes) -> None:
    doc = fetch("https://example.com/a.txt", ok(body, f"text/plain; charset={label}"))
    assert doc.content == body


def test_one_undefined_charset_fails_neither_a_url_nor_a_sitemap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    odd = {"content-type": "text/plain; charset=undefined"}
    index = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<sitemap><loc>https://example.com/bad.xml</loc></sitemap>"
        b"<sitemap><loc>https://example.com/good.xml</loc></sitemap></sitemapindex>"
    )
    pages: Pages = {
        "/a.txt": (b"Intro\nfirst", odd),
        "/b.txt": (b"Intro\nsecond", odd),
        "/sitemap.xml": (index, {"content-type": "text/xml"}),
        "/bad.xml": (_sitemap()[0], {"content-type": "text/xml; charset=undefined"}),
        "/good.xml": _sitemap("/b.txt"),
    }
    with _site(monkeypatch, pages) as client:
        assert _add(client, "https://example.com/a.txt") == "a.txt"
        assert _import(client)["queued"] == 1
        wait_until(lambda: _names(client) == ["a.txt", "b.txt"])


# ---- F5, F6: what a sitemap page is stored under ------------------------------------


def test_a_page_imported_again_updates_its_own_document(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: Pages = {
        "/sitemap.xml": _sitemap("/docs/notes.txt", "/blog/notes.txt"),
        "/docs/notes.txt": (b"Intro\ndocs one", TEXT),
        "/blog/notes.txt": (b"Intro\nblog one", TEXT),
    }
    with _site(monkeypatch, pages) as client:
        assert _import(client)["queued"] == 2
        wait_until(lambda: _names(client) == ["example.com_blog_notes.txt", "notes.txt"])
        # The page that held the short name goes; the other one changes.
        assert client.delete("/documents/notes.txt").status_code == 200
        pages["/sitemap.xml"] = _sitemap("/blog/notes.txt")
        pages["/blog/notes.txt"] = (b"Intro\nblog two", TEXT)
        assert _import(client)["queued"] == 1
        wait_until(lambda: any("blog two" in _text(client, name) for name in _names(client)))
        assert _names(client) == ["example.com_blog_notes.txt"]


def test_a_page_already_stored_under_two_names_updates_the_one_it_would_get() -> None:
    from api.sitemap import page_name

    url = "https://example.com/blog/notes.txt"
    known: dict[str, str | None] = {"example.com_blog_notes.txt": url, "notes.txt": url}
    assert page_name(url, "notes.txt", known) == "notes.txt"
    # Another type (a page once stored as its raw source) isn't updated in place.
    assert page_name("https://e.com/x.php", "x.php.html", {"x.php": "https://e.com/x.php"}) == (
        "x.php.html"
    )


def test_a_sitemaps_folder_is_kept_when_two_pages_share_a_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages: Pages = {
        "/sitemap.xml": _sitemap("/docs/notes.txt", "/blog/notes.txt"),
        "/docs/notes.txt": (b"Intro\ndocs one", TEXT),
        "/blog/notes.txt": (b"Intro\nblog one", TEXT),
    }
    with _site(monkeypatch, pages) as client:
        assert _import(client, folder="site")["queued"] == 2
        wait_until(lambda: len(_names(client)) == 2)
        assert _names(client) == ["site/example.com_blog_notes.txt", "site/notes.txt"]


def test_a_sitemap_added_to_a_folder_again_leaves_its_unchanged_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 304 brings no name, and naming "" under the folder failed every such page."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            body, headers = _sitemap("/a.txt", "/b.txt")
            return httpx.Response(200, content=body, headers=headers)
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=b"Intro\nhours", headers={**TEXT, "etag": '"v1"'})

    client = sitemap_client(monkeypatch, handler)
    assert isinstance(client, TestClient)
    with client:
        assert _import(client, folder="site")["queued"] == 2
        wait_until(lambda: len(_names(client)) == 2)
        again = _import(client, folder="site")
        assert (again["unchanged"], again["failed"], again["problems"]) == (2, 0, [])


def test_a_taken_long_name_keeps_its_folder_too() -> None:
    from api.sitemap import page_name

    known: dict[str, str | None] = {"a/b/notes.txt": None, "a/b/e.com_x_notes.txt": None}
    renamed = page_name("https://e.com/x/notes.txt", "a/b/notes.txt", known)
    assert renamed.startswith("a/b/e.com_x_notes_") and renamed.endswith(".txt")


# ---- F7: the name a server gives ----------------------------------------------------


@pytest.mark.parametrize(
    ("disposition", "stored"),
    [
        ("attachment; filename=\"____.txt\"; filename*=UTF-8''%E4%BC%91%E6%9A%87.txt", "休暇.txt"),
        ("attachment; filename*=UTF-8''na%C3%AFve.txt; filename=\"naive.txt\"", "naïve.txt"),
        ("attachment; filename=\"b.txt\"; filename*=undefined''x.txt", "b.txt"),
        ("attachment; filename=\"b.txt\"; filename*=UTF-8''", "b.txt"),
        ("attachment; filename*=undefined''x.txt", "d1.txt"),
        ('attachment; filename="plain name.txt"', "plain name.txt"),
        ('attachment; filename*0="long "; filename*1="name.txt"', "long name.txt"),
        # A path in it is no folder.
        ("attachment; filename*=UTF-8''..%2F..%2Fetc%2Fx.txt", ".._.._etc_x.txt"),
        ("attachment", "d1.txt"),
    ],
)
def test_a_servers_encoded_file_name_outranks_its_ascii_fallback(
    disposition: str, stored: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"content-type": "text/plain", "content-disposition": disposition}
        return httpx.Response(200, content=b"Intro\nx", headers=headers)

    assert fetch("https://example.com/d1", handler).filename == stored


# ---- F10: refreshing a document in folders ------------------------------------------

LONG = "/".join(["folder-" + "x" * 60] * 4) + "/notes.txt"


def test_a_long_name_in_folders_is_refreshed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(LONG) > 255
    url = "https://example.com/notes.txt"
    pages: Pages = {"/notes.txt": (b"Intro\nfirst", TEXT)}
    with _site(monkeypatch, pages) as client:
        assert _add(client, url, folder=LONG.rpartition("/")[0]) == LONG
        pages["/notes.txt"] = (b"Intro\nsecond", TEXT)
        refreshed = client.post(f"/documents/{LONG}/refresh")
        assert refreshed.status_code == 202, refreshed.text
        assert refreshed.json()["filename"] == LONG
        assert wait_for_job(client, refreshed.json()["job_id"])["state"] == "done"
        assert "second" in _text(client, LONG) and _names(client) == [LONG]


def test_a_failed_url_job_for_a_long_name_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: Pages = {"/data.json": (b"{not json", {"content-type": "application/json"})}
    name = LONG.replace("notes.txt", "data.json")
    with _site(monkeypatch, pages) as client:
        accepted = client.post(
            "/documents/from-url",
            json={"url": "https://example.com/data.json", "folder": name.rpartition("/")[0]},
        ).json()
        assert wait_for_job(client, accepted["job_id"])["state"] == "failed"
        pages["/data.json"] = (b'{"leave": 28}', {"content-type": "application/json"})
        retried = client.post(f"/documents/jobs/{accepted['job_id']}/retry")
        assert retried.status_code == 202, retried.text
        assert wait_for_job(client, retried.json()["job_id"])["state"] == "done"
        assert _names(client) == [name]


def test_the_scheduled_refresh_reads_a_long_name_in_folders() -> None:
    from api.documents import DocumentSource
    from api.url_fetch import fetch_document
    from tests.test_url_fetch import resolver, transport
    from tests.test_url_refresh import _setup
    from tests.test_url_refresh import _text as stored_text

    with ThreadPoolExecutor(max_workers=1) as executor:
        repository, settings, _, refresher, clock, _ = _setup(executor)
        url = "https://example.com/long.txt"
        target = refresher._targets()[0]
        target.queue.ingest_service.ingest(
            LONG, b"Intro\nfirst", uploaded_at=1000.0, source=DocumentSource(url)
        )

        def remote(asked: str, given: Any, **kwargs: Any) -> Any:
            return fetch_document(
                asked,
                given,
                resolve=resolver({}),
                transport=transport(ok(b"Intro\nsecond", "text/plain")),
                **kwargs,
            )

        refresher._fetch = remote
        clock.now = 1000.0 + 61 * 60
        assert refresher.run_once()["failed"] == 0
        wait_until(lambda: "second" in stored_text(repository, settings, LONG))


# ---- F11: a zip whose import can't be recorded leaves nothing behind ----------------


@pytest.mark.parametrize("from_url", [False, True])
def test_a_zip_that_cannot_be_recorded_is_not_left_in_the_spool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, from_url: bool
) -> None:
    import functools

    from qdrant_client import QdrantClient

    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app, make_settings
    from tests.test_url_fetch import resolver, transport

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", b"Intro\nfirst")

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    fake: Callable[..., Any] = functools.partial(
        fetch_document,
        resolve=resolver({}),
        transport=transport(ok(buffer.getvalue(), "application/zip")),
    )
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    monkeypatch.setattr("api.routes.documents_write.remember", full_disk)
    spool = tmp_path / "spool"
    app = hermetic_app(
        make_settings(url_ingest_enabled=True, import_spool_dir=str(spool)),
        QdrantClient(":memory:"),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        if from_url:
            response = client.post(
                "/documents/archive-from-url", json={"url": "https://x.example/d.zip"}
            )
        else:
            response = client.post(
                "/documents/archive",
                files={"file": ("d.zip", buffer.getvalue(), "application/zip")},
                data={"background": "true"},
            )
    assert response.status_code == 500
    assert [path for path in spool.rglob("*") if path.is_file()] == []


def test_a_document_that_failed_because_qdrant_went_away_says_so() -> None:
    """The Qdrant client's own errors: they read "unexpected server error"."""

    dropped = FakeInactiveRpcError(grpc.StatusCode.UNAVAILABLE)
    for lost in (ResponseHandlingException(ConnectionError("x")), dropped):
        assert job_error_message(lost) == "The vector store is unavailable. Try again shortly."
        assert ingest_error_type(lost) == "vector_store_unavailable"
    assert "unexpected" in job_error_message(RuntimeError("/etc/secret"))

"""Pass 18: new text formats, front matter tags, and a zip fetched from a URL."""

from __future__ import annotations

import functools
import io
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.url_fetch import UrlFetchError, choose_filename, fetch_document
from tests.routes_http.support import hermetic_app, make_settings, wait_until
from tests.test_url_fetch import resolver, transport


def test_a_zip_is_named_for_the_archive_route_only() -> None:
    url = "https://example.com/docs.zip"
    assert choose_filename(url, "application/zip", None, None, archive=True) == "docs.zip"
    with pytest.raises(UrlFetchError):
        choose_filename(url, "application/zip", None, None)
    with pytest.raises(UrlFetchError):
        choose_filename("https://example.com/a.pdf", "application/pdf", None, None, archive=True)


def test_a_zip_at_a_url_is_imported_in_the_background(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a/notes.txt", b"Intro\nfirst")
        archive.writestr("b/notes.txt", b"Intro\nsecond")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=buffer.getvalue(), headers={"content-type": "application/zip"}
        )

    monkeypatch.setattr(
        "api.routes.documents_url.fetch_document",
        functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler)),
    )
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as client:
        off = client.post("/documents/archive-from-url", json={"url": "https://x.example/d.zip"})
        assert off.status_code == 404
    clear_dependency_caches()
    app = hermetic_app(make_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    with TestClient(app) as client:
        started = client.post(
            "/documents/archive-from-url",
            json={"url": "https://x.example/d.zip", "keep_paths": True, "tags": ["web"]},
        )
        assert started.status_code == 202, started.text
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 2)
        listing = client.get("/documents").json()
        assert listing["filenames"] == ["a/notes.txt", "b/notes.txt"]
        assert listing["tags"] == {"a/notes.txt": ["web"], "b/notes.txt": ["web"]}
    clear_dependency_caches()

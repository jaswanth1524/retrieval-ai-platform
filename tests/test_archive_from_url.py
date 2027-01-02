"""A zip fetched from a URL and imported."""

from __future__ import annotations

import functools
import io
import zipfile
from pathlib import Path
from typing import Any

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


def test_a_zip_at_a_url_is_accepted_while_the_indexing_queue_is_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import functools

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app, wait_until
    from tests.routes_http.support import make_settings as route_settings
    from tests.test_url_fetch import resolver, transport

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", b"Intro\nfirst")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=buffer.getvalue(), headers={"content-type": "application/zip"}
        )

    monkeypatch.setattr(
        "api.routes.documents_url.fetch_document",
        functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler)),
    )
    clear_dependency_caches()
    app = hermetic_app(route_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    with TestClient(app) as client:
        with monkeypatch.context() as full:
            full.setattr("api.jobs.IngestBacklog.has_room", lambda self, size: False)
            started = client.post(
                "/documents/archive-from-url", json={"url": "https://x.example/d.zip"}
            )
        assert started.status_code == 202, started.text
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
    clear_dependency_caches()


def test_an_archive_from_url_whose_record_cannot_be_written_leaves_no_zip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import functools
    import io
    import zipfile

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings
    from tests.test_url_fetch import resolver, transport

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", b"Intro\nfirst")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=buffer.getvalue(), headers={"content-type": "application/zip"}
        )

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(
        "api.routes.documents_url.fetch_document",
        functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler)),
    )
    monkeypatch.setattr("api.routes.documents_write.remember", full_disk)
    spool = tmp_path / "spool"
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(url_ingest_enabled=True, import_spool_dir=str(spool)),
        QdrantClient(":memory:"),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/documents/archive-from-url", json={"url": "https://x.example/d.zip"}
        )
        assert response.status_code == 500
    assert [p.name for p in spool.rglob("*") if p.is_file()] == []
    clear_dependency_caches()

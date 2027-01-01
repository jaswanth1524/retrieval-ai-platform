"""A whole app on an in-memory Qdrant, as the routes' tests use it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches
from api.embeddings import EmbeddingError
from api.startup import loops, recovery, targets, watchers
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


@contextmanager
def running_server(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(**overrides)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    try:
        with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
            yield client
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def packed_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> bytes:
    with running_server(
        monkeypatch,
        raw_document_dir=str(tmp_path / "old-raw"),
        workspaces_enabled=True,
        feedback_enabled=True,
        feedback_store_path=str(tmp_path / "old-feedback.db"),
    ) as old:
        upload_and_wait(old, "a.txt", b"Intro\nalpha in the default workspace")
        assert old.patch("/documents/a.txt/tags", json={"tags": ["hr"]}).status_code == 200
        assert old.post("/workspaces", json={"name": "legal"}).status_code in (200, 201)
        legal = {"X-Workspace": "legal"}
        upload_and_wait(old, "contract.txt", b"Intro\nthe contract", headers=legal)
        put = old.put("/workspaces/legal/settings", json={"rerank_min_score": 0.3})
        assert put.status_code == 200, put.text
        packed = old.get("/admin/migrate/export")
        assert packed.status_code == 200, packed.text
        return packed.content


def settings_client(**overrides: Any) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(**overrides)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        yield client
    clear_dependency_caches()


def ask_question(client: TestClient, question: str, **body: Any) -> dict[str, Any]:
    response = client.post("/questions", json={"question": question, **body})
    assert response.status_code == 200, response.text
    return dict(response.json())


def sitemap_client(monkeypatch: pytest.MonkeyPatch, handler: object) -> object:
    import functools

    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from api.url_fetch import fetch_document
    from tests.routes_http.support import hermetic_app, make_settings
    from tests.test_url_fetch import resolver, transport

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    clear_dependency_caches()
    return TestClient(
        hermetic_app(make_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    )


SITEMAP = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/a.txt</loc></url>
  <url><loc>https://example.com/b.txt</loc></url>
  <url><loc>https://elsewhere.com/c.txt</loc></url>
  <url><loc>https://example.com/a.txt</loc></url>
</urlset>"""


@contextmanager
def server_and_qdrant(
    monkeypatch: pytest.MonkeyPatch, **overrides: object
) -> Iterator[tuple[TestClient, QdrantClient]]:
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    settings = make_settings(**overrides)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    try:
        with TestClient(hermetic_app(settings, qdrant)) as client:
            yield client, qdrant
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def lose_the_index(qdrant: QdrantClient) -> None:
    # Behind the API's back: its cached listing still shows every document.
    for collection in qdrant.get_collections().collections:
        qdrant.delete_collection(collection.name)


def client_qdrant_settings(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> Iterator[Any]:
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    settings = make_settings(**overrides)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    try:
        with TestClient(hermetic_app(settings, qdrant)) as client:
            yield client, qdrant, settings
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def no_models_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_model() -> Any:
        raise EmbeddingError("could not be loaded")

    monkeypatch.setattr(loops, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(loops, "get_embedding_provider", no_model)
    monkeypatch.setattr(recovery, "get_embedding_provider", no_model)
    monkeypatch.setattr(targets, "get_embedding_provider", no_model)
    monkeypatch.setattr(watchers, "get_embedding_provider", no_model)
    monkeypatch.setattr(loops, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(watchers, "get_token_counter", lambda: HeuristicTokenCounter())

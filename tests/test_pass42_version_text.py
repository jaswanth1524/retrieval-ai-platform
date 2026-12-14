"""Pass 42: a stored version's text, for comparing it with the current original."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(tmp_path / "raw"), raw_document_versions=3)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as test_client:
        yield test_client
    monkeypatch.undo()
    clear_dependency_caches()


def test_a_version_and_the_current_original_come_back_as_text(client: TestClient) -> None:
    assert upload_and_wait(client, "p.md", b"# Leave\nTen days a year.")["state"] == "done"
    assert upload_and_wait(client, "p.md", b"# Leave\nTwelve days a year.")["state"] == "done"
    (version,) = client.get("/documents/p.md/versions").json()["versions"]

    old = client.get(f"/documents/p.md/versions/{version['version']}/text")
    assert old.status_code == 200, old.text
    body = old.json()
    assert body["filename"] == "p.md" and body["truncated"] is False
    assert "Ten days" in " ".join(section["text"] for section in body["sections"])
    current = client.get("/documents/p.md/versions/current/text").json()
    assert "Twelve days" in " ".join(section["text"] for section in current["sections"])

    assert client.get("/documents/p.md/versions/1/text").status_code == 404
    assert client.get("/documents/nope.md/versions/current/text").status_code == 404


def test_it_waits_its_turn_with_previews(client: TestClient) -> None:
    import api.routes.documents_common as common

    assert upload_and_wait(client, "p.md", b"# Leave\nTen days a year.")["state"] == "done"
    taken = [common._preview_slots.acquire(blocking=False) for _ in range(2)]
    try:
        busy = client.get("/documents/p.md/versions/current/text")
        assert busy.status_code == 429 and busy.headers["Retry-After"] == "5"
    finally:
        for held in taken:
            if held:
                common._preview_slots.release()


def test_without_stored_originals_it_is_a_conflict(tmp_path: Path) -> None:
    settings = make_settings()
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert client.get("/documents/p.md/versions/current/text").status_code == 409

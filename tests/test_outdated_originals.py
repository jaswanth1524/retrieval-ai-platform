"""A stored original older than what is indexed (originals were off for a while): a
re-index would bring the old text back."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_for_job


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(tmp_path))
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as opened:
        yield opened
    monkeypatch.undo()
    clear_dependency_caches()


def _text(client: TestClient, name: str) -> str:
    chunks = client.get(f"/documents/{name}/content").json()["chunks"]
    return " ".join(chunk["text"] for chunk in chunks)


def _outdated(client: TestClient, folder: Path, name: str, old: bytes, new: bytes) -> None:
    """``new`` is indexed and ``old`` stored: what an upload made while originals were
    off, or one kept by an older server, leaves."""

    assert upload_and_wait(client, name, new)["state"] == "done"
    (folder / name).write_bytes(old)


def test_a_document_is_not_re_indexed_from_an_older_original(
    client: TestClient, tmp_path: Path
) -> None:
    _outdated(client, tmp_path, "rent.txt", b"Intro\nrent is 900", b"Intro\nrent is 950")
    refused = client.post("/documents/rent.txt/reindex")
    assert refused.status_code == 409
    assert "Upload the current file again" in refused.json()["detail"]
    assert "950" in _text(client, "rent.txt")

    # Doing what it says makes the document re-indexable again.
    upload_and_wait(client, "rent.txt", b"Intro\nrent is 950")
    accepted = client.post("/documents/rent.txt/reindex")
    assert accepted.status_code == 202
    assert wait_for_job(client, accepted.json()["job_id"])["state"] == "done"


def test_the_stale_pass_and_the_check_list_it_apart(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outdated(client, tmp_path, "rent.txt", b"Intro\nrent is 900", b"Intro\nrent is 950")
    _outdated(client, tmp_path, "longer.txt", b"Intro\nan older, longer text", b"Intro\nnew")
    assert upload_and_wait(client, "fine.txt", b"Intro\nfine")["state"] == "done"
    monkeypatch.setattr("api.repository.CHUNKER_VERSION", 999)  # everything is stale
    reindexed = client.post("/documents/reindex").json()
    assert [job["filename"] for job in reindexed["jobs"]] == ["fine.txt"]
    assert reindexed["originals_outdated"] == ["longer.txt", "rent.txt"]
    wait_for_job(client, reindexed["jobs"][0]["job_id"])
    assert "950" in _text(client, "rent.txt")

    report = client.get("/admin/consistency").json()
    assert report["originals_outdated"] == ["longer.txt", "rent.txt"]
    assert report["problems"] == 2


def test_an_incomplete_document_and_one_with_no_hash_still_re_index(
    client: TestClient, tmp_path: Path
) -> None:
    from api.dependencies import get_qdrant_client

    qdrant: QdrantClient = client.app.dependency_overrides[get_qdrant_client]()  # type: ignore[attr-defined]
    text = b"Intro\n" + b" ".join(b"word%d" % n for n in range(120))
    _outdated(client, tmp_path, "cut.txt", b"Intro\nthe kept original", text)
    points = qdrant.scroll("api_documents", limit=100)[0]
    assert len(points) > 1
    qdrant.delete("api_documents", points_selector=[points[0].id])  # a write cut off
    accepted = client.post("/documents/cut.txt/reindex")
    assert accepted.status_code == 202, accepted.text
    assert wait_for_job(client, accepted.json()["job_id"])["state"] == "done"

    _outdated(client, tmp_path, "old.txt", b"Intro\nkept", b"Intro\nindexed long ago")
    ids = [
        point.id
        for point in qdrant.scroll("api_documents", limit=100)[0]
        if (point.payload or {}).get("filename") == "old.txt"
    ]
    qdrant.delete_payload("api_documents", keys=["content_sha256"], points=ids)
    assert client.post("/documents/old.txt/reindex").status_code == 202


def test_an_original_is_read_once_however_often_it_is_checked(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.txt", "b.txt"):
        upload_and_wait(client, name, b"Intro\n" + name.encode())
    _outdated(client, tmp_path, "c.txt", b"Intro\nold", b"Intro\nnew")
    reads: list[str] = []
    real = RawDocumentStore.open

    def counting(self: RawDocumentStore, filename: str) -> object:
        reads.append(filename)
        return real(self, filename)

    monkeypatch.setattr(RawDocumentStore, "open", counting)
    for _ in range(3):
        assert client.get("/admin/consistency").json()["originals_outdated"] == ["c.txt"]
    assert sorted(reads) == ["a.txt", "b.txt", "c.txt"]

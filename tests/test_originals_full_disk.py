"""Originals (RAW_DOCUMENT_DIR) when the disk they are kept on is full."""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

_VERSIONED = "document_versions_enabled"


def _full_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """No new file can be written; renames and links still work, as on a full disk."""

    def refuse(*_args: Any, **_kwargs: Any) -> tuple[int, str]:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("api.raw_documents.tempfile.mkstemp", refuse)


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr("api.ingest_jobs.notify", lambda event, text: sent.append((event, text)))
    return sent


@pytest.fixture(params=[0, 2], ids=["no versions", "two versions"])
def client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(tmp_path), raw_document_versions=request.param)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as opened:
        yield opened
    monkeypatch.undo()
    clear_dependency_caches()


def test_the_same_file_again_on_a_full_disk_keeps_its_original(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, notices: list[tuple[str, str]]
) -> None:
    assert upload_and_wait(client, "p.txt", b"Intro\none")["state"] == "done"
    _full_disk(monkeypatch)
    again = upload_and_wait(client, "p.txt", b"Intro\none")
    assert again["state"] == "done" and again["result"]["warnings"] == []
    assert client.get("/documents/p.txt/original").content == b"Intro\none"
    assert notices == []


def test_new_bytes_that_cant_be_kept_are_said_and_the_old_ones_become_a_version(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notices: list[tuple[str, str]],
) -> None:
    upload_and_wait(client, "p.txt", b"Intro\none")
    kept = len(client.get("/documents/p.txt/versions").json()["versions"])
    _full_disk(monkeypatch)
    job = upload_and_wait(client, "p.txt", b"Intro\ntwo")
    assert job["state"] == "done"
    (warning,) = job["result"]["warnings"]
    assert "original" in warning and "No space left on device" in warning
    assert [event for event, _ in notices] == ["original_not_kept"]
    assert "p.txt" in notices[0][1]
    # Never the old bytes as if they were what is indexed.
    assert client.get("/documents/p.txt/original").status_code == 404
    store = RawDocumentStore(str(tmp_path))
    versions = client.get("/documents/p.txt/versions").json()["versions"]
    assert len(versions) == (kept + 1 if client.get("/config").json()[_VERSIONED] else 0)
    if versions:
        assert store.read_version("p.txt", versions[0]["version"]) == b"Intro\none"


def test_identical_bytes_are_never_written_again(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=2)
    store.save("a.txt", b"one")
    before = store.identity("a.txt")
    store.save("a.txt", b"one")
    assert store.identity("a.txt") == before and store.versions("a.txt") == []
    store.save("a.txt", b"two")  # as long, and different
    assert store.read("a.txt") == b"two"


def test_an_original_set_aside_is_moved_once_and_the_oldest_versions_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=2)
    for content in (b"one", b"two", b"three"):
        store.save("sub/a.txt", content)

    def refuse(*_args: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    # The version was linked already when the new file couldn't take the name.
    with monkeypatch.context() as patched:
        patched.setattr("api.raw_documents.os.replace", refuse)
        with pytest.raises(OSError):
            store.save("sub/a.txt", b"four")
    assert store.set_aside_current("sub/a.txt")
    texts = [store.read_version("sub/a.txt", v.version) for v in store.versions("sub/a.txt")]
    assert texts == [b"three", b"two"] and store.read("sub/a.txt") is None
    assert not store.set_aside_current("sub/a.txt")  # nothing left to move


def _no_new_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not a block free: a folder can't be made either (measured on a full disk image)."""

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("api.raw_documents.Path.mkdir", refuse)


def test_an_original_that_cant_be_moved_stays_and_is_not_served_as_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notices: list[tuple[str, str]]
) -> None:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(tmp_path), raw_document_versions=2)
    with monkeypatch.context() as patched:
        patched.setattr("api.main.get_app_settings", lambda: settings)
        patched.setattr("api.dependencies.get_app_settings", lambda: settings)
        with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
            upload_and_wait(client, "p.txt", b"Intro\none")
            with monkeypatch.context() as full:
                _full_disk(full)
                _no_new_folder(full)
                job = upload_and_wait(client, "p.txt", b"Intro\ntwo")
            assert job["state"] == "done" and len(job["result"]["warnings"]) == 1
            assert (tmp_path / "p.txt").read_bytes() == b"Intro\none"  # the only copy
            answer = client.get("/documents/p.txt/original")
            assert answer.status_code == 404 and "older version" in answer.json()["detail"]
            # Room again: the new file is stored, and the old one is its earlier version.
            upload_and_wait(client, "p.txt", b"Intro\ntwo")
            assert client.get("/documents/p.txt/original").content == b"Intro\ntwo"
            (version,) = client.get("/documents/p.txt/versions").json()["versions"]
            store = RawDocumentStore(str(tmp_path), keep_versions=2)
            assert store.read_version("p.txt", version["version"]) == b"Intro\none"
    clear_dependency_caches()


def test_a_download_does_not_depend_on_asking_the_index(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    upload_and_wait(client, "p.txt", b"Intro\none")

    def away(*_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr("api.repository.VectorRepository.content_sha256_of", away)
    assert client.get("/documents/p.txt/original").content == b"Intro\none"


def test_without_versions_an_original_that_was_replaced_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=0)
    store.save("a.txt", b"one")
    _no_new_folder(monkeypatch)
    assert store.set_aside_current("a.txt")
    assert store.read("a.txt") is None and not os.path.exists(tmp_path / ".versions")


def test_a_refresh_of_an_unchanged_page_stores_an_original_that_was_left_older(
    tmp_path: Path,
) -> None:
    from hashlib import sha256

    from api.repository import DocumentMetadata
    from api.url_refresh import _original_kept

    store = RawDocumentStore(str(tmp_path))
    store.save("page.html", b"old")
    meta = DocumentMetadata(1, 1, 3, None, content_sha256=sha256(b"new").hexdigest())
    assert not _original_kept(store, "page.html", meta)  # its bytes go through a job
    store.save("page.html", b"new")
    assert _original_kept(store, "page.html", meta) and _original_kept(None, "page.html", meta)
    assert not _original_kept(store, "missing.html", meta)

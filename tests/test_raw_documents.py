from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait


def test_save_and_read_round_trips_bytes(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path))

    store.save("guide.pdf", b"pdf-bytes")

    assert store.read("guide.pdf") == b"pdf-bytes"


def test_read_returns_none_for_unknown_filename(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path))
    assert store.read("does-not-exist.pdf") is None


def test_delete_removes_a_stored_file(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path))
    store.save("guide.pdf", b"pdf-bytes")

    store.delete("guide.pdf")

    assert store.read("guide.pdf") is None


def test_delete_is_a_noop_for_an_unknown_filename(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path))
    store.delete("never-existed.pdf")  # must not raise


def test_normalizes_a_path_traversal_attempt_to_a_basename(tmp_path: Path) -> None:
    """save/read/delete all key on normalize_filename, not the raw client-supplied
    string — a filename containing path components must resolve inside the store's
    own directory, never escape it."""

    store = RawDocumentStore(str(tmp_path))

    store.save("../../etc/passwd", b"not actually passwd")

    escaped_path = tmp_path.parent.parent / "etc" / "passwd"
    assert not escaped_path.exists()
    stored_files = list(tmp_path.iterdir())
    assert len(stored_files) == 1
    assert stored_files[0].name == "passwd"
    assert store.read("../../etc/passwd") == b"not actually passwd"


def test_creates_the_directory_if_it_does_not_exist(tmp_path: Path) -> None:
    directory = tmp_path / "nested" / "raw"
    RawDocumentStore(str(directory))
    assert directory.is_dir()


def test_a_name_too_long_for_the_filesystem_reads_as_absent(tmp_path: Path) -> None:
    # Python 3.12's is_file() raises ENAMETOOLONG here (3.13 returns False); either way
    # the store must answer "no original", not raise into the route.
    store = RawDocumentStore(str(tmp_path))
    long_name = "a" * 300 + ".txt"

    assert store.path(long_name) is None
    assert store.read(long_name) is None
    assert store.delete(long_name) is False


def test_temp_files_left_by_an_interrupted_save_are_swept_once_stale(tmp_path: Path) -> None:
    import os
    import time

    stale = tmp_path / ".upload-abc12345"
    fresh = tmp_path / ".upload-def45678"
    for temp in (stale, fresh):
        temp.write_bytes(b"partial")
    an_hour_and_more_ago = time.time() - 3700
    os.utime(stale, (an_hour_and_more_ago, an_hour_and_more_ago))
    (tmp_path / "guide.txt").write_bytes(b"original")

    RawDocumentStore(str(tmp_path))

    assert not stale.exists()
    assert fresh.exists()  # may still be a save in progress
    assert (tmp_path / "guide.txt").read_bytes() == b"original"


def test_the_temp_sweep_never_removes_a_stored_original_named_like_one(tmp_path: Path) -> None:
    """A leading dot is a valid upload name, so ".upload-notes.txt" can be a real
    original; only mkstemp's suffix-less names are swept."""

    import os
    import time

    store = RawDocumentStore(str(tmp_path))
    store.save(".upload-notes.txt", b"mine")
    an_hour_and_more_ago = time.time() - 3700
    os.utime(tmp_path / ".upload-notes.txt", (an_hour_and_more_ago, an_hour_and_more_ago))

    RawDocumentStore(str(tmp_path))

    assert store.read(".upload-notes.txt") == b"mine"


def test_stored_names_lists_originals_only(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path))
    store.save("a.txt", b"a")
    store.save(".upload-x.txt", b"a real name with a leading dot")
    (tmp_path / ".upload-abcd1234").write_bytes(b"a save in progress")
    (tmp_path / "subdir").mkdir()

    assert store.stored_names() == {"a.txt", ".upload-x.txt"}
    store.delete("a.txt")
    assert store.stored_names() == {".upload-x.txt"}


def test_a_failed_save_removes_the_current_original_but_keeps_its_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    settings = make_settings(raw_document_dir=str(tmp_path), raw_document_versions=3)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert upload_and_wait(client, "p.txt", b"Intro\none")["state"] == "done"
        assert upload_and_wait(client, "p.txt", b"Intro\ntwo")["state"] == "done"
        assert len(client.get("/documents/p.txt/versions").json()["versions"]) == 1

        def disk_full(self: RawDocumentStore, filename: str, content: bytes) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(RawDocumentStore, "save", disk_full)
        assert upload_and_wait(client, "p.txt", b"Intro\nthree")["state"] == "done"

        assert client.get("/documents/p.txt/original").status_code == 404
        # "two" joined "one" there: it is no longer what is indexed, but still right.
        assert len(client.get("/documents/p.txt/versions").json()["versions"]) == 2
    monkeypatch.undo()
    clear_dependency_caches()


def test_remove_current_leaves_the_history(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=2)
    store.save("a.txt", b"one")
    store.save("a.txt", b"two")

    assert store.remove_current("a.txt") and not store.remove_current("a.txt")
    assert store.read("a.txt") is None
    assert [store.read_version("a.txt", v.version) for v in store.versions("a.txt")] == [b"one"]


def test_temp_files_left_anywhere_in_the_originals_store_are_swept(tmp_path: Any) -> None:
    import os
    import time

    from api.raw_documents import RawDocumentStore

    store = RawDocumentStore(str(tmp_path))
    store.save("a.txt", b"a")
    stale = [
        tmp_path / ".versions" / "a.txt" / ".restore-abcd1234",
        tmp_path / ".meta" / "docs" / ".upload-abcd1234",
        tmp_path / ".upload-zyxw9876",
    ]
    for path in stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        os.utime(path, (time.time() - 7200, time.time() - 7200))
    kept = tmp_path / "docs" / ".restore-notes.txt"  # an original's own name
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(b"x")
    os.utime(kept, (time.time() - 7200, time.time() - 7200))

    RawDocumentStore(str(tmp_path))
    assert not any(path.exists() for path in stale)
    assert kept.exists() and (tmp_path / "a.txt").exists()

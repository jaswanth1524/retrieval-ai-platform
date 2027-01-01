"""Pass 46: storage and ingestion (each test fails on the code before)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

import api.repository as repository_module
from api.documents import DocumentChunk, UnsupportedDocumentError, normalize_filename
from api.embeddings import EmbeddedText
from api.ingestion import build_point
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.settings import AppSettings
from api.watch import names_on_disk, scan_folder
from tests.factories import in_memory_qdrant, make_test_settings
from tests.helpers.servers import running_server
from tests.routes_http.support import upload_and_wait, wait_for_job

# ---- B1: deleting a folder's name ---------------------------------------------------------


def test_deleting_a_folder_name_keeps_the_history_of_its_documents(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=3)
    for content in (b"one", b"two"):
        store.save("reports/q1.md", content)
    store.save_details("reports/q1.md", {"tags": ["hr"]})

    assert store.delete("reports") is False

    assert len(store.versions("reports/q1.md")) == 1
    assert store.details("reports/q1.md") == {"tags": ["hr"]}
    assert store.read("reports/q1.md") == b"two"


def test_deleting_a_document_still_removes_its_versions_and_details(tmp_path: Path) -> None:
    store = RawDocumentStore(str(tmp_path), keep_versions=3)
    for content in (b"one", b"two"):
        store.save("reports/q1.md", content)
    store.save_details("reports/q1.md", {"tags": ["hr"]})

    assert store.delete("reports/q1.md") is True

    assert store.versions("reports/q1.md") == []
    assert store.details("reports/q1.md") == {}
    assert not (tmp_path / ".versions" / "reports").exists()


# ---- B2: a file name that isn't UTF-8 -----------------------------------------------------

BAD_NAME = os.fsdecode(b"caf\xe9.txt")


def test_a_name_that_is_not_utf8_is_refused_as_a_document_name() -> None:
    with pytest.raises(UnsupportedDocumentError, match="UTF-8"):
        normalize_filename(BAD_NAME)


@pytest.mark.parametrize("keep_paths", [False, True])
def test_one_name_that_is_not_utf8_does_not_stop_a_watched_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep_paths: bool
) -> None:
    # macOS refuses to create such a file, so the listing is what a Linux disk returns.
    (tmp_path / "good.txt").write_text("fine")
    monkeypatch.setattr(
        "api.watch.os.walk", lambda root, **_: iter([(str(root), [], ["good.txt", BAD_NAME])])
    )
    real_lstat = Path.lstat
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda self: real_lstat(self.with_name("good.txt") if BAD_NAME in str(self) else self),
    )

    scan = scan_folder(tmp_path, 1000, keep_paths=keep_paths)

    assert set(scan.files) == {"good.txt"}
    assert len(scan.problems) == 1
    scan.problems[0].encode("utf-8")  # GET /watch returns it: a lone surrogate was a 500
    assert "caf\ufffd.txt" in scan.problems[0]
    names = names_on_disk(tmp_path, keep_paths=keep_paths)
    assert names is not None and "good.txt" in names


# ---- B3: front-matter tags on a re-index --------------------------------------------------


def test_a_reindex_keeps_tags_edited_by_hand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running_server(
        monkeypatch, front_matter_tags=True, raw_document_dir=str(tmp_path)
    ) as client:
        source = b"---\ntags: [draft]\n---\n# Policy\n\nTravel is refunded.\n"
        upload_and_wait(client, "policy.md", source)
        assert client.get("/documents").json()["tags"]["policy.md"] == ["draft"]
        client.patch("/documents/policy.md/tags", json={"tags": ["approved"]}).raise_for_status()

        job = client.post("/documents/policy.md/reindex").json()["job_id"]
        assert wait_for_job(client, job)["state"] == "done"
        assert client.get("/documents").json()["tags"]["policy.md"] == ["approved"]

        # Changed bytes still bring the file's own tags.
        upload_and_wait(client, "policy.md", source.replace(b"draft", b"final"))
        assert client.get("/documents").json()["tags"]["policy.md"] == ["final"]


# ---- B4 and B5: the listing ---------------------------------------------------------------


def _chunk(name: str, number: int, page: int, page_end: int | None = None) -> DocumentChunk:
    return DocumentChunk(
        filename=name,
        page=page,
        section="S",
        chunk_id=f"{name}-{number}",
        text=f"passage {number}",
        ordinal=number + 1,
        page_end=page_end,
        source_url="https://example.com/u.txt",
    )


def _repository(name: str) -> tuple[VectorRepository, AppSettings, QdrantClient]:
    settings = make_test_settings(**in_memory_qdrant(name))
    client = QdrantClient(":memory:")
    return VectorRepository(client), settings, client


def _index(client: QdrantClient, settings: AppSettings, chunks: list[DocumentChunk]) -> None:
    VectorRepository(client).ensure_ready(settings)
    vectors = EmbeddedText([1.0, 0.0, 0.0], models.SparseVector(indices=[1], values=[1.0]))
    client.upsert(
        settings.qdrant_collection, [build_point(chunk, vectors, settings) for chunk in chunks]
    )


def test_the_page_count_includes_the_page_the_last_passage_ends_on() -> None:
    repository, settings, client = _repository("pages")
    _index(client, settings, [_chunk("a.pdf", 0, 1, 2), _chunk("a.pdf", 1, 2, 3)])
    assert repository.filename_metadata(settings)["a.pdf"].page_count == 3


def test_a_refreshed_entry_is_not_overwritten_by_a_listing_read_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository, settings, client = _repository("refresh")
    _index(client, settings, [_chunk("u.txt", 0, 1)])
    repository.set_source_details(settings, "u.txt", "old", None, None)
    repository_module.clear_metadata_cache()

    scanned, go_on = threading.Event(), threading.Event()
    real = VectorRepository._scan_filename_metadata

    def slow(self: VectorRepository, *args: Any, **kwargs: Any) -> Any:
        found = real(self, *args, **kwargs)
        if threading.current_thread() is reader:
            scanned.set()
            go_on.wait(5)
        return found

    monkeypatch.setattr(VectorRepository, "_scan_filename_metadata", slow)
    reader = threading.Thread(target=lambda: repository.filename_metadata(settings))
    reader.start()
    assert scanned.wait(5)
    # The document's refresh interval changes while the listing is still being read.
    repository.set_source_details(settings, "u.txt", "new", None, 60)
    refresher = threading.Thread(target=lambda: repository.refresh_listed(settings, ["u.txt"]))
    refresher.start()
    refresher.join(0.3)
    go_on.set()
    reader.join(5)
    refresher.join(5)

    assert repository.filename_metadata(settings)["u.txt"].source_refresh_minutes == 60

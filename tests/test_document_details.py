"""The details kept beside an original."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.factories import make_test_settings
from tests.helpers.servers import server_and_qdrant
from tests.routes_http.support import upload_and_wait


def test_details_follow_the_original_and_older_originals_get_theirs_at_a_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw"
    with server_and_qdrant(monkeypatch, raw_document_dir=str(raw)) as (client, _):
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        details = raw / ".meta" / "a.txt"
        assert details.is_file()
        # As a release before details would have left it.
        details.unlink()
        from api.dependencies import get_raw_document_store

        store = get_raw_document_store()
        assert store is not None
        store.details_backfilled = False
        client.get("/documents")
        assert details.is_file()
        assert client.delete("/documents/a.txt").status_code == 200
        assert not details.exists()
        # The store's own folder is not a document: the listing and a check ignore it.
        assert client.get("/admin/consistency").json()["problems"] == 0


def test_the_details_backfill_never_overwrites_details_written_meanwhile(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # It wrote from the listing's snapshot without the filename lock: a tag change
    # landing in between was overwritten with the tags from before it.
    import api.original_details as original_details
    from api.raw_documents import RawDocumentStore
    from api.repository import DocumentMetadata

    settings = make_test_settings()
    store = RawDocumentStore(str(tmp_path))
    store.save("a.md", b"# A")
    store.save("b.md", b"# B")
    snapshot = {
        "a.md": DocumentMetadata(1, 1, 3, None, tags=("old",)),
        "b.md": DocumentMetadata(1, 1, 3, None, tags=("b",)),
    }
    real_lock = original_details.filename_write_lock

    def tag_change_first(key: str) -> Any:
        # A tag change that took a.md's lock first, and wrote its details under it.
        if key.endswith("a.md") and not store.has_details("a.md"):
            store.save_details("a.md", {"tags": ["new"]})
        return real_lock(key)

    monkeypatch.setattr(original_details, "filename_write_lock", tag_change_first)
    assert original_details.record_missing_details(snapshot, store, settings) == 1
    assert store.details("a.md")["tags"] == ["new"]
    assert store.details("b.md")["tags"] == ["b"]

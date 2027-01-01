"""Pass 28: a sync resends a partly indexed document, a resumable import keeps its file
through a shutdown race, batches belong to their key, uploads that must not replace,
and the stream's end marker."""

from __future__ import annotations

import hashlib

import pytest
from qdrant_client import models

from api.corpus import bump_corpus_generation
from tests.helpers.servers import client_qdrant_settings
from tests.routes_http.support import (
    upload_and_wait,
)


def test_a_partly_indexed_document_is_missing_though_its_hash_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"Intro\n" + " ".join(f"Sentence {n} is here." for n in range(40)).encode()
    for client, qdrant, settings in client_qdrant_settings(monkeypatch):
        assert upload_and_wait(client, "long.txt", content)["state"] == "done"
        asked = {"documents": [{"name": "long.txt", "sha256": hashlib.sha256(content).hexdigest()}]}
        assert client.post("/documents/missing", json=asked).json() == {"missing": []}
        # A write cut off part way: one point gone, the rest carry the same hash.
        points, _ = qdrant.scroll(
            settings.qdrant_collection,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(key="filename", match=models.MatchValue(value="long.txt"))
                ]
            ),
            limit=1,
        )
        qdrant.delete(
            settings.qdrant_collection, points_selector=models.PointIdsList(points=[points[0].id])
        )
        bump_corpus_generation(["long.txt"], collection=settings.qdrant_collection)
        assert client.post("/documents/missing", json=asked).json() == {"missing": ["long.txt"]}


def test_a_resumable_import_refused_at_shutdown_keeps_its_spooled_file() -> None:
    from api import imports

    imports.shutdown()
    try:
        cleaned: list[bool] = []
        status = imports.start(
            "archive",
            "big.zip",
            "default",
            "c",
            lambda s: None,
            lambda: cleaned.append(True),
            resumable=True,
        )
        # Kept for the next start, as one the shutdown found waiting is.
        assert cleaned == [] and status.interrupted and status.finished_at is not None
        plain: list[bool] = []
        imports.start(
            "archive", "small.zip", "default", "c", lambda s: None, lambda: plain.append(True)
        )
        assert plain == [True]
    finally:
        imports.reopen()


def test_an_upload_with_if_absent_never_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in client_qdrant_settings(monkeypatch):
        assert upload_and_wait(client, "a.txt", b"Intro\nalpha")["state"] == "done"
        refused = client.post(
            "/documents", files={"file": ("a.txt", b"Intro\nbeta")}, data={"if_absent": "true"}
        )
        assert refused.status_code == 409 and "already indexed" in refused.json()["detail"]
        fresh = client.post(
            "/documents", files={"file": ("b.txt", b"Intro\nbeta")}, data={"if_absent": "true"}
        )
        assert fresh.status_code == 202
        # Without it an upload replaces, as always.
        again = client.post("/documents", files={"file": ("a.txt", b"Intro\ngamma")})
        assert again.status_code == 202


def test_the_listing_finds_names_containing_a_word(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in client_qdrant_settings(monkeypatch):
        for name in ("Invoice-March.txt", "notes.txt", "april-invoice.txt"):
            assert upload_and_wait(client, name, b"Intro\nalpha")["state"] == "done"
        found = client.get("/documents", params={"q": "INVOICE"}).json()
        assert found["filenames"] == ["Invoice-March.txt", "april-invoice.txt"]
        assert found["total"] == 2
        paged = client.get("/documents", params={"q": "invoice", "limit": 1}).json()
        assert paged["filenames"] == ["Invoice-March.txt"] and paged["next_cursor"]


def test_an_unchanged_listing_is_answered_with_a_304(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in client_qdrant_settings(monkeypatch):
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        first = client.get("/documents")
        etag = first.headers["etag"]
        assert first.status_code == 200 and "X-Workspace" in first.headers["vary"]
        again = client.get("/documents", headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.content == b""
        upload_and_wait(client, "b.txt", b"Intro\nbeta")
        changed = client.get("/documents", headers={"If-None-Match": etag})
        assert changed.status_code == 200 and changed.headers["etag"] != etag
        assert "b.txt" in changed.json()["filenames"]


def test_if_absent_is_checked_where_the_job_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.routes.documents_write as write_routes
    from api.ingestion import ingest_sequencer
    from api.workspaces import document_key

    for client, _, settings in client_qdrant_settings(monkeypatch):
        # The route's early check sees nothing (it ran before another upload of the
        # name was admitted): the admission must still refuse.
        monkeypatch.setattr(write_routes, "known_filenames", lambda repository, s: [])
        key = document_key(settings, "c.txt")
        ingest_sequencer.admit(key)
        try:
            racing = client.post(
                "/documents", files={"file": ("c.txt", b"Intro\nmine")}, data={"if_absent": "true"}
            )
            assert racing.status_code == 409, racing.text
        finally:
            ingest_sequencer.release(key)
        # Indexed meanwhile (the other upload finished): refused once admitted too.
        assert upload_and_wait(client, "c.txt", b"Intro\ntheirs")["state"] == "done"
        late = client.post(
            "/documents", files={"file": ("c.txt", b"Intro\nmine")}, data={"if_absent": "true"}
        )
        assert late.status_code == 409
        assert "c.txt" not in ingest_sequencer.in_flight()
        fresh = client.post(
            "/documents", files={"file": ("d.txt", b"Intro\nnew")}, data={"if_absent": "true"}
        )
        assert fresh.status_code == 202

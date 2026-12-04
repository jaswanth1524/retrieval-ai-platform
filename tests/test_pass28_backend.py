"""Pass 28: a sync resends a partly indexed document, a resumable import keeps its file
through a shutdown race, batches belong to their key, uploads that must not replace,
and the stream's end marker."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from api.corpus import bump_corpus_generation
from api.dependencies import clear_dependency_caches
from api.keys import key_table
from tests.routes_http.support import (
    hermetic_app,
    keyed_client,
    make_settings,
    upload_and_wait,
    wait_until,
)


def _client(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> Iterator[Any]:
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


def test_a_partly_indexed_document_is_missing_though_its_hash_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"Intro\n" + " ".join(f"Sentence {n} is here." for n in range(40)).encode()
    for client, qdrant, settings in _client(monkeypatch):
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


def test_a_read_key_reads_and_cancels_only_its_own_batches(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("alice", "alice-key-1", "full", ["*"])
        + key_table("bob", "bob-key-2", "read", ["*"])
        + key_table("dana", "dana-key-3", "read", ["*"])
    )
    bob, dana, alice = (
        {"X-API-Key": "bob-key-2"},
        {"X-API-Key": "dana-key-3"},
        {"X-API-Key": "alice-key-1"},
    )
    with keyed_client("shared", api_keys_file=str(keys)) as client:
        upload_and_wait(client, "a.txt", b"Intro\nAlpha is first.", headers={"X-API-Key": "shared"})
        started = client.post("/questions/batch/jobs", json={"questions": ["alpha?"]}, headers=bob)
        assert started.status_code == 202, started.text
        batch = started.json()["batch_id"]
        path = f"/questions/batch/jobs/{batch}"
        assert client.get(path, headers=bob).status_code == 200
        # Another read key: not found, like an unknown id — nor can it cancel it.
        assert client.get(path, headers=dana).status_code == 404
        assert client.post(f"{path}/cancel", headers=dana).status_code == 404
        # A full key sees every batch of the workspace, as with traces.
        assert client.get(path, headers=alice).status_code == 200
        wait_until(lambda: client.get(path, headers=bob).json()["state"] == "done")


def test_an_upload_with_if_absent_never_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in _client(monkeypatch):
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


def test_the_stream_ends_even_when_closing_its_source_fails() -> None:
    from api.sse import with_keepalive

    class Source:
        def __init__(self) -> None:
            self.items = iter(["one"])

        def __iter__(self) -> Source:
            return self

        def __next__(self) -> str:
            return next(self.items)

        def close(self) -> None:
            raise RuntimeError("close failed")

    seen: list[object] = []
    done = threading.Event()

    def read() -> None:
        seen.extend(item for item in with_keepalive(Source(), 5.0) if item == "one")
        done.set()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    # Before, the end marker was skipped and the reader waited for good.
    assert done.wait(5) and seen == ["one"]


def test_the_listing_finds_names_containing_a_word(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in _client(monkeypatch):
        for name in ("Invoice-March.txt", "notes.txt", "april-invoice.txt"):
            assert upload_and_wait(client, name, b"Intro\nalpha")["state"] == "done"
        found = client.get("/documents", params={"q": "INVOICE"}).json()
        assert found["filenames"] == ["Invoice-March.txt", "april-invoice.txt"]
        assert found["total"] == 2
        paged = client.get("/documents", params={"q": "invoice", "limit": 1}).json()
        assert paged["filenames"] == ["Invoice-March.txt"] and paged["next_cursor"]


def test_a_search_spans_workspaces_and_names_each_passage_s(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("all", "all-key-1", "read", ["*"])
        + key_table("lee", "lee-key-2", "read", ["default"])
    )
    full = {"X-API-Key": "shared"}
    with keyed_client("shared", api_keys_file=str(keys), workspaces_enabled=True) as client:
        assert client.post("/workspaces", json={"name": "legal"}, headers=full).status_code == 201
        upload_and_wait(client, "leave.txt", b"Intro\nStaff get annual leave.", headers=full)
        upload_and_wait(
            client,
            "nda.txt",
            b"Intro\nThe NDA covers annual leave records.",
            headers={**full, "X-Workspace": "legal"},
        )
        body = {"query": "annual leave", "workspaces": ["default", "legal"]}
        found = client.post("/search", json=body, headers={"X-API-Key": "all-key-1"})
        assert found.status_code == 200, found.text
        results = found.json()["results"]
        assert {(r["filename"], r["workspace"]) for r in results} == {
            ("leave.txt", ""),
            ("nda.txt", "legal"),
        }
        scores = [r["rerank_score"] for r in results]
        assert scores == sorted(scores, reverse=True)
        assert [r["rank"] for r in results] == list(range(1, len(results) + 1))
        # A key kept out of one workspace is refused, unknown ones are 404.
        lee = client.post("/search", json=body, headers={"X-API-Key": "lee-key-2"})
        assert lee.status_code == 403
        missing = {"query": "leave", "workspaces": ["nope"]}
        assert client.post("/search", json=missing, headers=full).status_code == 404
        mixed = {"query": "leave", "workspaces": ["legal"], "explain": True}
        assert client.post("/search", json=mixed, headers=full).status_code == 422
        # Without it, a search stays in the request's workspace.
        plain = client.post("/search", json={"query": "annual leave"}, headers=full).json()
        assert {r["filename"] for r in plain["results"]} == {"leave.txt"}
        assert all(r.get("workspace") is None for r in plain["results"])


def test_an_unchanged_listing_is_answered_with_a_304(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in _client(monkeypatch):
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

    for client, _, settings in _client(monkeypatch):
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

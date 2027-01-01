"""A document's outline, and the preview of an upload."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.factories import make_test_settings
from tests.helpers.servers import server_and_qdrant
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_until


def test_the_outline_lists_sections_and_page_starts_without_text() -> None:
    from fastapi.testclient import TestClient

    clear_dependency_caches()
    app = hermetic_app(make_settings(), QdrantClient(":memory:"))
    with TestClient(app) as client:
        upload_and_wait(
            client,
            "guide.md",
            b"# Leave\n\n"
            + b"Employees get twenty days of paid leave every year. " * 8
            + b"\n\n# Travel\n\n"
            + b"Book flights fourteen days ahead through the approved agency. " * 8
            + b"\n",
        )
        outline = client.get("/documents/guide.md/outline").json()
        assert [s["section"] for s in outline["sections"]] == ["Leave", "Travel"]
        assert outline["pages"][0]["page"] == 1 and outline["total_chunks"] >= 2
        assert all("text" not in s for s in outline["sections"])
        assert client.get("/documents/missing.md/outline").status_code == 404
    clear_dependency_caches()


def test_a_document_past_the_passage_limit_fails_and_a_preview_says_so_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Intro\n" + " ".join(f"Sentence number {n} says something new." for n in range(400))
    from api import ingestion

    ingestion._embed_rate = None  # whatever an earlier test's ingest measured
    with server_and_qdrant(
        monkeypatch, max_chunks_per_document=3, chunk_size_tokens=32, chunk_overlap_tokens=0
    ) as (client, _):
        preview = client.post("/documents/preview", files={"file": ("long.txt", text.encode())})
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["chunk_count"] > 3 and body["over_chunk_limit"] is True
        assert body["estimated_seconds"] is None  # nothing indexed yet to measure by
        accepted = client.post("/documents", files={"file": ("long.txt", text.encode())}).json()

        def failed() -> bool:
            return client.get(f"/documents/jobs/{accepted['job_id']}").json()["state"] == "failed"

        wait_until(failed)
        job = client.get(f"/documents/jobs/{accepted['job_id']}").json()
        assert "MAX_CHUNKS_PER_DOCUMENT" in job["error"]
        short = client.post("/documents/preview", files={"file": ("s.txt", b"Intro\nshort")})
        assert short.json()["over_chunk_limit"] is False


def test_a_previews_time_estimate_follows_the_measured_embedding_speed() -> None:
    from api import ingestion

    ingestion._embed_rate = None
    ingestion._note_embed_rate(3, 1.0)  # too small to say anything
    assert ingestion.measured_embed_rate() is None
    ingestion._note_embed_rate(100, 10.0)
    assert ingestion.measured_embed_rate() == 10.0
    ingestion._note_embed_rate(200, 10.0)
    assert ingestion.measured_embed_rate() == pytest.approx(13.0)
    ingestion._embed_rate = None


def test_a_document_outline_lists_a_capped_number_of_pages() -> None:
    from api.routes.documents_read import OUTLINE_MAX_SECTIONS, document_outline

    rows = [
        {"section": "", "page": page, "chunk_id": f"c{page}"}
        for page in range(1, OUTLINE_MAX_SECTIONS + 50)
    ]
    repository = SimpleNamespace(passage_index=lambda settings, filename: rows)
    outline = document_outline("big.pdf", repository, make_test_settings())  # type: ignore[arg-type]
    assert len(outline.pages) == OUTLINE_MAX_SECTIONS and outline.truncated

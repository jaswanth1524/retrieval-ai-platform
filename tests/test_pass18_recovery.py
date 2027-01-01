"""Pass 18: recovery and scale (rebuild from originals, disk guard, listing pages)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.helpers.servers import lose_the_index, server_and_qdrant
from tests.routes_http.support import upload_and_wait, wait_until


def _import_finished(client: TestClient, import_id: str) -> Callable[[], bool]:
    def finished() -> bool:
        status = client.get(f"/documents/imports/{import_id}").json()
        return status["finished_at"] is not None

    return finished


def test_a_lost_index_is_rebuilt_from_the_originals_with_their_tags_and_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw"
    with server_and_qdrant(monkeypatch, raw_document_dir=str(raw)) as (client, qdrant):
        for index in range(3):
            upload_and_wait(client, f"d{index}.txt", f"Intro\ndocument {index}".encode())
        assert (
            client.patch("/documents/d1.txt/tags", json={"tags": ["hr", "2024"]}).status_code == 200
        )
        before = client.get("/documents").json()
        # An original kept by a release before details were: indexed as a plain upload.
        (raw / "old.txt").write_bytes(b"Intro\nan older original")

        lose_the_index(qdrant)
        assert len(client.get("/documents").json()["filenames"]) == 3  # cached
        # The check reads the index as it is now, not the cache.
        assert len(client.get("/admin/consistency").json()["originals_without_document"]) == 4

        started = client.post("/admin/rebuild")
        assert started.status_code == 202, started.text
        assert started.json()["originals"] == 4
        wait_until(_import_finished(client, started.json()["import_id"]))
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 4)

        after = client.get("/documents").json()
        assert after["tags"] == {"d1.txt": ["hr", "2024"]}
        for name in ("d0.txt", "d1.txt", "d2.txt"):
            assert after["uploaded_ats"][name] == before["uploaded_ats"][name]
        status = client.get(f"/documents/imports/{started.json()['import_id']}").json()
        assert (status["kind"], status["state"], status["queued"]) == ("rebuild", "done", 4)
        # Nothing left to do: a second rebuild starts nothing.
        again = client.post("/admin/rebuild").json()
        assert again == {"import_id": None, "originals": 0}


def test_a_rebuild_needs_stored_originals(monkeypatch: pytest.MonkeyPatch) -> None:
    with server_and_qdrant(monkeypatch) as (client, _):
        refused = client.post("/admin/rebuild")
        assert refused.status_code == 409 and "RAW_DOCUMENT_DIR" in refused.json()["detail"]


def test_the_settings_check_reports_the_indexes_size() -> None:
    from api.doctor import diagnose
    from api.repository import IndexSize
    from tests.factories import make_test_settings

    settings = make_test_settings()

    def about_qdrant(index: IndexSize, memory: int) -> list[tuple[str, str]]:
        found = diagnose(
            settings, index=index, memory_limit=lambda: memory, ollama_models=lambda s: None
        )
        return [(f.level, f.message) for f in found if f.subject == "QDRANT"]

    small = about_qdrant(IndexSize(1000, 2, "green", 1000 * 1536), 8 * 1024**3)
    assert [level for level, _ in small] == ["note"] and "1000 passages" in small[0][1]
    large = about_qdrant(IndexSize(4_000_000, 9, "green", 4_000_000 * 1536), 8 * 1024**3)
    assert [level for level, _ in large] == ["warning"] and "QDRANT_QUANTIZATION" in large[0][1]
    red = about_qdrant(IndexSize(10, 1, "red", 15360), 8 * 1024**3)
    assert red[0][0] == "warning" and "red" in red[0][1]


def test_the_index_size_is_read_from_qdrant_and_exported(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import metrics
    from api.repository import VectorRepository

    with server_and_qdrant(monkeypatch) as (client, qdrant):
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        from api.dependencies import get_app_settings

        size = VectorRepository(qdrant).index_size(get_app_settings())
        assert size is not None and size.points == 1 and size.vector_bytes > 0
        findings = client.get("/admin/doctor").json()["findings"]
        assert any(f["subject"] == "QDRANT" for f in findings)
    metrics.watch_index(lambda: (7, 700))
    assert metrics.index_points.collect()[0].samples[0].value == 7
    metrics.watch_index(lambda: None)

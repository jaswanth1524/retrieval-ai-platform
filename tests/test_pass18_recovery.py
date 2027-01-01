"""Pass 18: recovery and scale (rebuild from originals, disk guard, listing pages)."""

from __future__ import annotations

import pytest

from tests.helpers.servers import server_and_qdrant
from tests.routes_http.support import upload_and_wait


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

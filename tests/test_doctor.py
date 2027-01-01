"""The settings check (``docrag doctor``)."""

from __future__ import annotations

import pytest
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.doctor import diagnose
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings


def test_doctor_finds_risky_settings(tmp_path: object) -> None:
    from collections import namedtuple
    from pathlib import Path

    from api.doctor import diagnose
    from tests.factories import make_test_settings

    Usage = namedtuple("Usage", "total used free")
    base = Path(str(tmp_path))
    settings = make_test_settings(
        backup_dir=str(base / "backups"),
        raw_document_dir="",
        ingest_workers=8,
    )
    found = diagnose(
        settings,
        chunk_counts={"huge.csv": 50_000, "small.md": 3},
        memory_limit=lambda: 1024**3,
        disk_usage=lambda path: Usage(100 * 1024**3, 0, 10 * 1024**2),
        environ={"WEB_CONCURRENCY": "4"},
        cpu_count=4,
    )
    subjects = {(f.level, f.subject) for f in found}
    assert ("warning", "BACKUP_DIR") in subjects  # backups without originals
    assert ("warning", "INGEST_MAX_PENDING_BYTES") in subjects  # 1 GB isn't enough
    assert ("warning", "WEB_CONCURRENCY") in subjects
    assert ("note", "INGEST_WORKERS") in subjects
    assert ("note", "huge.csv") in subjects and ("note", "small.md") not in subjects
    assert ("note", "API_KEY") in subjects
    assert any(f.subject == "BACKUP_DIR" and "MB free" in f.message for f in found)

    calm = diagnose(
        make_test_settings(api_key="k" * 32, rate_limit_per_minute=60, parse_memory_limit_mb=1500),
        memory_limit=lambda: 64 * 1024**3,
        disk_usage=lambda path: Usage(100 * 1024**3, 0, 90 * 1024**3),
        environ={},
        cpu_count=8,
    )
    assert calm == []


def test_the_doctor_route_needs_the_full_key() -> None:
    from fastapi.testclient import TestClient

    clear_dependency_caches()
    app = hermetic_app(make_settings(api_key="full", api_read_key="read"), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert client.get("/admin/doctor", headers={"X-API-Key": "read"}).status_code == 403
        report = client.get("/admin/doctor", headers={"X-API-Key": "full"})
        assert report.status_code == 200 and isinstance(report.json()["findings"], list)
    clear_dependency_caches()


def test_the_settings_check_does_not_warn_on_the_stock_container() -> None:
    from api.doctor import diagnose

    # The compose file's limit (4g) with every default.
    found = diagnose(
        make_test_settings(api_key="k" * 32, rate_limit_per_minute=60, parse_memory_limit_mb=1500),
        memory_limit=lambda: 4 * 1024**3,
        environ={},
        cpu_count=4,
    )
    assert [f for f in found if f.level == "warning"] == []
    # A backlog the limit can't hold is still called out.
    tight = diagnose(
        make_test_settings(ingest_max_pending_bytes=3 * 1024**3),
        memory_limit=lambda: 4 * 1024**3,
        environ={},
        cpu_count=4,
    )
    assert ("warning", "INGEST_MAX_PENDING_BYTES") in {(f.level, f.subject) for f in tight}


def test_the_settings_check_says_when_ollama_lacks_the_model() -> None:
    from api.doctor import diagnose

    settings = make_test_settings(llm_provider="ollama", llm_model="qwen2.5")

    def subjects(pulled: list[str] | None) -> set[str]:
        found = diagnose(
            settings,
            memory_limit=lambda: None,
            environ={},
            cpu_count=4,
            ollama_models=lambda _: pulled,
        )
        return {f.subject for f in found if f.level == "warning"}

    assert "LLM_MODEL" in subjects(["llama3.1:8b"])
    assert "LLM_MODEL" not in subjects(["qwen2.5:latest"])  # no tag means :latest
    assert "LLM_MODEL" not in subjects(None)  # unreachable: readiness says that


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


def test_the_settings_check_says_when_the_temp_directory_is_too_small_for_an_import() -> None:
    from types import SimpleNamespace

    from api.doctor import diagnose
    from tests.factories import make_test_settings

    settings = make_test_settings(max_migrate_bytes=4 * 1024**3)
    small = diagnose(
        settings,
        disk_usage=lambda path: SimpleNamespace(free=2 * 1024**3, total=4 * 1024**3, used=0),
    )
    notes = [f for f in small if f.subject == "TMPDIR"]
    assert notes and "two copies" in notes[0].message and notes[0].level == "note"
    roomy = diagnose(
        settings,
        disk_usage=lambda path: SimpleNamespace(free=100 * 1024**3, total=200 * 1024**3, used=0),
    )
    assert not [f for f in roomy if f.subject == "TMPDIR"]


def test_the_settings_check_warns_when_the_temp_path_is_too_long_for_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile

    from api.doctor import diagnose
    from tests.factories import make_test_settings

    settings = make_test_settings(parse_timeout_seconds=60)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/private/tmp/" + "x" * 100)
    warned = [f for f in diagnose(settings) if f.subject == "TMPDIR" and f.level == "warning"]
    assert warned and "AF_UNIX" in warned[0].message
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/tmp")
    assert not [f for f in diagnose(settings) if f.level == "warning" and f.subject == "TMPDIR"]


def test_the_doctor_flags_risky_settings() -> None:
    risky = make_settings(
        api_key="short",
        url_ingest_enabled=True,
        url_ingest_allow_private=True,
        cors_allow_origins=["*"],
        qdrant_url="http://qdrant.example.com:6333",
    )
    found = {f.subject for f in diagnose(risky, environ={"FORWARDED_ALLOW_IPS": "*"})}
    assert {
        "FORWARDED_ALLOW_IPS",
        "API_KEY_LENGTH",
        "URL_INGEST_ALLOW_PRIVATE",
        "CORS_ALLOW_ORIGINS",
        "QDRANT_API_KEY",
    } <= found
    safe = make_settings(api_key="k" * 32, qdrant_url="http://qdrant:6333")
    quiet = {f.subject for f in diagnose(safe, environ={})}
    assert not quiet & {
        "FORWARDED_ALLOW_IPS",
        "API_KEY_LENGTH",
        "URL_INGEST_ALLOW_PRIVATE",
        "CORS_ALLOW_ORIGINS",
        "QDRANT_API_KEY",
    }


def test_doctor_warns_on_a_short_metrics_key_and_a_proxy_left_unnamed() -> None:
    from api.doctor import diagnose

    found = diagnose(
        make_test_settings(
            api_key="k" * 32, metrics_key="short", allowed_hosts=["docs.example.com"]
        ),
        environ={},
    )
    subjects = {f.subject for f in found}
    assert {"API_KEY_LENGTH", "FORWARDED_ALLOW_IPS"} <= subjects
    named = diagnose(
        make_test_settings(api_key="k" * 32, allowed_hosts=["docs.example.com"]),
        environ={"FORWARDED_ALLOW_IPS": "10.0.0.2"},
    )
    assert "FORWARDED_ALLOW_IPS" not in {f.subject for f in named}


def test_doctor_says_keys_can_be_guessed_only_when_nothing_limits_it() -> None:
    from api.doctor import diagnose

    def guessed(**limits: int) -> bool:
        settings = make_test_settings(api_key="k" * 40, **limits)
        return any(
            "guessed at full speed" in found.message
            for found in diagnose(settings, environ={}, ollama_models=lambda _: None)
        )

    assert not guessed()  # FAILED_KEY_ATTEMPTS_PER_MINUTE is on by default
    assert not guessed(failed_key_attempts_per_minute=0, rate_limit_per_minute=60)
    assert guessed(failed_key_attempts_per_minute=0)

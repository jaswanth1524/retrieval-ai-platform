"""Pass 18: ingest, backup and ops fixes found in review."""

from __future__ import annotations

from tests.factories import make_test_settings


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

"""Pass 30: WARMUP_IN_BACKGROUND and the "warming" model state in readiness."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from api.dependencies import get_ollama_reachability_checker
from api.model_health import ModelHealth, ModelState
from api.startup import warmup
from api.startup.warmup import start_background_warmup, start_llm_preload
from tests.factories import make_test_settings
from tests.routes_http.support import ApiTestContext


def test_warming_holds_readiness_only_for_the_models_a_question_needs() -> None:
    health = ModelHealth()
    health.record({"llm": "warming", "tokenizer": "warming", "embedding": "ok"})
    assert not health.warming()
    health.record({"reranker": "warming"})
    assert health.warming()
    assert not health.degraded()


def test_a_finished_warmup_fails_what_it_did_not_report() -> None:
    health = ModelHealth()
    health.record({"embedding": "warming", "reranker": "warming", "llm": "warming"})
    health.finish_warming({"embedding": "ok"})
    assert health.states() == {"embedding": "ok", "reranker": "failed", "llm": "warming"}
    health.forget(frozenset({"llm", "absent"}))
    assert "llm" not in health.states()


@pytest.mark.parametrize(
    ("models", "status", "code"),
    [
        ({"embedding": "ok", "reranker": "warming"}, "warming", 503),
        ({"embedding": "ok", "reranker": "ok", "llm": "warming"}, "ok", 200),
        ({"embedding": "failed", "reranker": "warming"}, "degraded", 503),
    ],
)
def test_readiness_says_warming_while_a_needed_model_loads(
    api_context: ApiTestContext, models: dict[str, ModelState], status: str, code: int
) -> None:
    api_context.app.dependency_overrides[get_ollama_reachability_checker] = lambda: lambda _: True
    health = ModelHealth()
    health.record(models)
    api_context.app.state.model_health = health
    response = api_context.client.get("/health/ready")
    assert response.status_code == code
    assert response.json()["status"] == status
    assert response.json()["models"] == models


def test_the_background_warmup_reports_warming_then_the_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    preloads: list[Any] = []

    def slow_warm(_settings: Any) -> dict[str, ModelState]:
        release.wait(5)
        return {"embedding": "ok", "reranker": "ok", "tokenizer": "fallback"}

    monkeypatch.setattr(warmup, "warm_models", slow_warm)
    monkeypatch.setattr(warmup, "start_llm_preload", lambda s, h: preloads.append(h))
    health = ModelHealth()
    settings = make_test_settings(warmup_models=True, warmup_in_background=True)
    thread = start_background_warmup(settings, health)
    assert thread.is_alive()  # startup didn't wait
    assert health.states() == dict.fromkeys(warmup.WARMED_MODELS, "warming")
    assert health.warming()
    release.set()
    thread.join(5)
    assert health.states() == {"embedding": "ok", "reranker": "ok", "tokenizer": "fallback"}
    assert not health.warming()
    assert preloads == [health]  # the LLM's preload after the models, with WARMUP_LLM


def test_a_crashed_background_warmup_counts_every_model_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(_settings: Any) -> dict[str, ModelState]:
        raise RuntimeError("boom")

    monkeypatch.setattr(warmup, "warm_models", crash)
    health = ModelHealth()
    settings = make_test_settings(warmup_in_background=True, warmup_llm=False)
    start_background_warmup(settings, health).join(5)
    assert health.states() == dict.fromkeys(warmup.WARMED_MODELS, "failed")
    assert health.degraded()


def test_the_llm_preload_shows_as_warming_until_it_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(warmup, "preload_ollama_model", lambda _s: release.wait(5))
    health = ModelHealth()
    thread = start_llm_preload(make_test_settings(llm_provider="ollama"), health)
    assert thread is not None
    assert health.states() == {"llm": "warming"}
    release.set()
    thread.join(5)
    assert health.states() == {"llm": "ok"}


def test_a_model_factory_builds_once_when_threads_ask_together() -> None:
    import time

    from api.dependencies import _BuiltOnce

    built: list[int] = []

    def slow() -> int:
        time.sleep(0.05)
        built.append(1)
        return len(built)

    factory = _BuiltOnce(slow)
    results: list[int] = []
    threads = [threading.Thread(target=lambda: results.append(factory())) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert results == [1] * 5 and built == [1]
    factory.cache_clear()
    assert factory() == 2

    calls = iter([RuntimeError("download failed"), 7])

    def flaky() -> int:
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    retried = _BuiltOnce(flaky)
    with pytest.raises(RuntimeError):
        retried()
    assert retried() == 7  # a failure isn't kept


def test_mcp_status_names_the_models_still_loading() -> None:
    from cli.mcp_server import index_status_text

    class _Client:
        def readiness(self) -> dict[str, Any]:
            return {
                "status": "warming",
                "qdrant": True,
                "generation_provider": True,
                "llm_provider": "ollama",
                "models": {"reranker": "warming", "tokenizer": "warming", "embedding": "ok"},
            }

        def documents(self, limit: int) -> dict[str, Any]:
            return {"filenames": [], "total": 0}

        def active_jobs(self) -> list[Any]:
            return []

        def finished_jobs(self, failed_only: bool, limit: int) -> list[Any]:
            return []

        def background_imports(self) -> list[Any]:
            return []

        def sitemap_imports(self) -> list[Any]:
            return []

    text = index_status_text(_Client())  # type: ignore[arg-type]
    assert "Status: warming" in text
    assert "Models still loading: reranker" in text
    assert "tokenizer" not in text

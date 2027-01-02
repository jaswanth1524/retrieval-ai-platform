"""Loading the models ahead of a question, and letting idle ones go."""

from __future__ import annotations

import threading
from typing import Any

import httpx
import pytest

from api.llm import preload_ollama_model
from api.model_health import ModelHealth
from api.startup.warmup import start_llm_preload
from tests.factories import make_test_settings


def test_preload_asks_ollama_to_load_the_model_with_its_context_size() -> None:
    calls: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append({"url": url, **kwargs})
        return httpx.Response(200, request=httpx.Request("POST", url))

    settings = make_test_settings(
        llm_provider="ollama",
        llm_model="qwen2.5",
        ollama_base_url="http://ollama:11434/",
        ollama_keep_alive="45m",
        ollama_num_ctx=8192,
    )
    preload_ollama_model(settings, post=post)

    assert calls[0]["url"] == "http://ollama:11434/api/generate"
    assert calls[0]["json"] == {
        "model": "qwen2.5",
        "keep_alive": "45m",
        "options": {"num_ctx": 8192},
    }

    calls.clear()
    preload_ollama_model(make_test_settings(llm_provider="ollama", ollama_num_ctx=0), post=post)
    assert "options" not in calls[0]["json"]
    assert "prompt" not in calls[0]["json"]


def test_preload_raises_on_an_error_status() -> None:
    def post(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(404, request=httpx.Request("POST", url))

    with pytest.raises(httpx.HTTPStatusError):
        preload_ollama_model(make_test_settings(llm_provider="ollama"), post=post)


def test_llm_preload_runs_in_the_background_and_never_degrades_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def slow_failure(_settings: Any) -> None:
        release.wait(5)
        raise httpx.ConnectError("Ollama is still starting")

    monkeypatch.setattr("api.startup.warmup.preload_ollama_model", slow_failure)
    health = ModelHealth()
    thread = start_llm_preload(make_test_settings(llm_provider="ollama"), health)
    assert thread is not None and thread.is_alive()  # startup didn't wait
    release.set()
    thread.join(5)
    assert health.states() == {}  # only logged: nothing would ever clear a "failed"
    assert health.degraded() is False

    monkeypatch.setattr("api.startup.warmup.preload_ollama_model", lambda _settings: None)
    thread = start_llm_preload(make_test_settings(llm_provider="ollama"), health)
    assert thread is not None
    thread.join(5)
    assert health.states() == {"llm": "ok"}


def test_llm_preload_is_ollama_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "api.startup.warmup.preload_ollama_model", lambda _settings: pytest.fail("called")
    )
    assert start_llm_preload(make_test_settings(llm_provider="openai")) is None


def test_warmup_llm_defaults_on() -> None:
    from api.settings import AppSettings

    assert AppSettings(_env_file=None).warmup_llm is True  # type: ignore[call-arg]


class FakeCrossEncoder:
    built = 0

    def __init__(self, **_: Any) -> None:
        FakeCrossEncoder.built += 1

    def rerank(self, query: str, documents: Any, batch_size: int = 8, **_: Any) -> list[float]:
        return [float(len(document)) for document in documents]


def fake_reranker(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> Any:
    from api.reranking import LocalCrossEncoderReranker

    monkeypatch.setattr("api.reranking.TextCrossEncoder", FakeCrossEncoder)
    monkeypatch.setattr("api.reranking.colocate", lambda _model: None)
    FakeCrossEncoder.built = 0
    return LocalCrossEncoderReranker(
        make_test_settings(rerank_cache_size=0, reranker_onnx_file="", **settings)
    )


def test_idle_reranker_is_dropped_and_loaded_again(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = fake_reranker(monkeypatch)
    first = reranker.model
    assert reranker.loaded is False
    assert reranker.unload_if_idle(0) is False  # never loaded: nothing to drop

    assert reranker.score("q", ["ab", "a"]) == [2.0, 1.0]
    assert reranker.loaded is True
    assert reranker.unload_if_idle(3600) is False  # used just now

    assert reranker.unload_if_idle(0) is True
    assert reranker.loaded is False
    assert reranker.model is not first
    assert FakeCrossEncoder.built == 2
    assert reranker.score("q", ["abc"]) == [3.0]  # the new instance scores
    assert reranker.loaded is True


def test_a_model_handed_in_is_never_dropped() -> None:
    from api.reranking import LocalCrossEncoderReranker

    model = FakeCrossEncoder()
    reranker = LocalCrossEncoderReranker(make_test_settings(rerank_cache_size=0), model=model)
    reranker.score("q", ["a"])
    assert reranker.unload_if_idle(0) is False
    assert reranker.model is model


def test_idle_thread_unloads_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    import time as real_time

    monkeypatch.setattr("api.reranking.IDLE_CHECK_MIN_SECONDS", 0.005)
    reranker = fake_reranker(monkeypatch, reranker_idle_unload_seconds=0.02)
    try:
        reranker.score("q", ["a"])
        deadline = real_time.monotonic() + 5
        while reranker.loaded and real_time.monotonic() < deadline:
            real_time.sleep(0.01)
        assert reranker.loaded is False
    finally:
        reranker.close()


def test_idle_unload_matches_the_llms_half_hour_by_default() -> None:
    from api.settings import AppSettings

    settings = AppSettings(_env_file=None)  # type: ignore[call-arg]
    assert settings.reranker_idle_unload_seconds == 1800
    assert settings.ollama_keep_alive == "30m"


def test_release_free_memory_only_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import reranking

    monkeypatch.setattr(reranking.sys, "platform", "darwin")
    assert reranking.release_free_memory() is False

    trimmed: list[int] = []

    class Libc:
        def malloc_trim(self, pad: int) -> int:
            trimmed.append(pad)
            return 1

    monkeypatch.setattr(reranking.sys, "platform", "linux")
    monkeypatch.setattr(reranking.ctypes, "CDLL", lambda _name: Libc())
    assert reranking.release_free_memory() is True
    assert trimmed == [0]

    def missing(_name: str) -> Any:
        raise OSError("no glibc (musl)")

    monkeypatch.setattr(reranking.ctypes, "CDLL", missing)
    assert reranking.release_free_memory() is False


def test_unload_builds_the_fresh_model_outside_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = fake_reranker(monkeypatch)
    reranker.score("q", ["a"])
    held: list[bool] = []
    build = reranker._build

    def watched_build() -> Any:
        held.append(reranker._model_lock.locked())
        return build()

    reranker._build = watched_build
    assert reranker.unload_if_idle(0) is True
    assert held == [False]


def test_unload_keeps_the_model_when_asked_again_while_building(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reranker = fake_reranker(monkeypatch)
    reranker.score("q", ["a"])
    loaded = reranker.model
    build = reranker._build

    def build_while_a_question_arrives() -> Any:
        fresh = build()
        reranker.score("another", ["bb"])  # used just now
        return fresh

    reranker._build = build_while_a_question_arrives
    reranker._last_used -= 10  # idle for 10 s as far as the first check can tell
    assert reranker.unload_if_idle(5) is False
    assert reranker.model is loaded and reranker.loaded is True

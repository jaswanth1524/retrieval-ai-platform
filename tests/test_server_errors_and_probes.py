"""Errors that keep their request id, readiness (one probe at a time, a model Ollama
doesn't have), the webhook's address kept out of traces, starting and stopping without
waiting for models or for one loop after another, and settings that do nothing."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import otel
from api.background import BackgroundLoop
from api.dependencies import get_ollama_reachability_checker, get_qdrant_reachability_checker
from api.doctor import diagnose
from api.notify import Notifier
from api.provider_health import check_ollama_reachable_cached, clear_ollama_reachability_cache
from api.settings import AppSettings
from api.settings_unused import unused_settings
from api.startup import targets, watchers
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app


def test_an_unexpected_error_keeps_its_request_id() -> None:
    app = hermetic_app(make_test_settings(), QdrantClient(":memory:"))

    @app.get("/health/broken")
    def broken() -> None:
        raise RuntimeError("secret detail")

    # Before the catch-all UI mount, when the frontend has been built.
    app.router.routes.insert(0, app.router.routes.pop())
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/health/broken", headers={"X-Request-ID": "abc-123"})

    assert response.status_code == 500
    assert response.headers["x-request-id"] == "abc-123"
    assert "abc-123" in response.json()["detail"]
    assert "secret" not in response.text


def test_readiness_probes_the_services_once_for_many_callers() -> None:
    calls: list[float] = []
    lock = threading.Lock()

    def slow_probe(_: Any) -> bool:
        with lock:
            calls.append(time.monotonic())
        time.sleep(0.2)
        return True

    app = hermetic_app(make_test_settings(), QdrantClient(":memory:"))
    app.dependency_overrides[get_qdrant_reachability_checker] = lambda: slow_probe
    app.dependency_overrides[get_ollama_reachability_checker] = lambda: lambda _: True
    client = TestClient(app)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: client.get("/health/ready").status_code, range(8)))

    assert codes == [200] * 8
    assert len(calls) == 1


def test_the_webhooks_address_stays_out_of_traces(monkeypatch: pytest.MonkeyPatch) -> None:
    instrumentation = pytest.importorskip("opentelemetry.instrumentation.utils")
    monkeypatch.setattr(otel, "_tracer", object())
    traced: list[bool] = []

    def post(url: str, **_: Any) -> httpx.Response:
        traced.append(instrumentation.is_http_instrumentation_enabled())
        return httpx.Response(200)

    settings = make_test_settings(
        notify_url="https://hooks.example/services/SECRET", notify_allow_private=True
    )
    notifier = Notifier(settings, post=post)
    try:
        notifier.send("test", "hello")
    finally:
        notifier.close()

    assert traced == [False]
    assert instrumentation.is_http_instrumentation_enabled()


def test_readiness_names_a_model_ollama_does_not_have(monkeypatch: pytest.MonkeyPatch) -> None:
    pulled = ["mistral:7b"]

    def tags(url: str, timeout: float) -> httpx.Response:
        body = {"models": [{"name": name} for name in pulled]}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr("api.provider_health.httpx.get", tags)
    settings = make_test_settings(llm_provider="ollama", llm_model="llama3.1:8b")
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_ollama_reachability_checker] = lambda: (
        check_ollama_reachable_cached
    )
    clear_ollama_reachability_cache()
    try:
        ready = TestClient(app).get("/health/ready")
        assert ready.json()["llm_model_missing"] == "llama3.1:8b"
        assert ready.status_code == 200  # another provider may still be picked
    finally:
        clear_ollama_reachability_cache()
    pulled.append("llama3.1:8b")
    app = hermetic_app(settings.model_copy(), QdrantClient(":memory:"))
    app.dependency_overrides[get_ollama_reachability_checker] = lambda: (
        check_ollama_reachable_cached
    )
    try:
        assert TestClient(app).get("/health/ready").json()["llm_model_missing"] is None
    finally:
        clear_ollama_reachability_cache()


def test_a_watched_folder_does_not_wait_for_the_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def loading() -> None:
        raise AssertionError("the embedding models were loaded while starting")

    monkeypatch.setattr(targets, "get_embedding_provider", loading)
    monkeypatch.setattr(watchers, "get_embedding_provider", loading)
    monkeypatch.setattr(watchers, "get_token_counter", loading)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(watchers.FolderWatcher, "start", lambda self: None)
    folder = tmp_path / "in"
    folder.mkdir()

    watchers.start_folder_watcher(make_test_settings(watch_dir=str(folder)))


def test_loops_can_be_told_to_stop_together() -> None:
    class Busy(BackgroundLoop):
        def run_pass(self) -> None:
            begun.set()
            self._stop.wait(5)
            time.sleep(0.4)  # finishing what it was doing

    loops = []
    for number in range(4):
        begun = threading.Event()
        loop = Busy(f"busy-{number}", 60, "failed", logging.getLogger("test"))
        loop.start()
        assert begun.wait(5)
        loops.append(loop)
    started = time.monotonic()
    for loop in loops:
        loop.request_stop()
    for loop in loops:
        loop.stop()

    assert time.monotonic() - started < 1.2


def test_a_question_counts_each_workspace_it_searches() -> None:
    settings = make_test_settings(workspaces_enabled=True, rate_limit_per_minute=5)
    client = TestClient(hermetic_app(settings, QdrantClient(":memory:")))
    names = ["one", "two", "three"]
    for name in names:
        assert client.post("/workspaces", json={"name": name}).status_code in (200, 201)

    # Two of the five are left: a search of three workspaces needs three.
    response = client.post("/search", json={"query": "anything", "workspaces": names})

    assert response.status_code == 429, response.text
    assert "each workspace" in response.json()["detail"]
    assert int(response.headers["retry-after"]) > 0


def test_settings_that_do_nothing_are_listed_for_the_log_and_the_doctor(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert unused_settings(make_test_settings(raw_document_dir=None)) == []
    with caplog.at_level(logging.WARNING):
        settings = make_test_settings(
            backup_keep=3, s3_prefix="private/", notify_events="x", raw_document_dir=None
        )
    messages = [each.message for each in unused_settings(settings)]

    assert messages == [
        "BACKUP_KEEP=3 has no effect without BACKUP_DIR.",
        "NOTIFY_EVENTS has no effect without NOTIFY_URL.",
        "S3_PREFIX has no effect without S3_BUCKET.",
    ]
    for message in messages:
        assert message in caplog.text
    assert "private/" not in caplog.text
    assert {"BACKUP_KEEP", "S3_PREFIX"} <= {each.subject for each in diagnose(settings)}


def test_the_example_settings_name_nothing_unused() -> None:
    lines = (Path(__file__).parents[1] / ".env.example").read_text().splitlines()
    known = AppSettings.model_fields
    values = dict(line.split("=", 1) for line in lines if "=" in line and line[:1].isalpha())
    given = {k.lower(): v for k, v in values.items() if k.lower() in known and v and v[0] != "["}

    assert unused_settings(make_test_settings(**given)) == []

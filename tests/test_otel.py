"""OpenTelemetry traces (OTEL_ENABLED, the otel extra)."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from api import otel
from api.dependencies import clear_dependency_caches
from api.main import create_app
from tests.factories import make_test_settings


def test_off_by_default_with_fastapis_own_telemetry_off_too() -> None:
    config = otel.telemetry_config(make_test_settings())
    assert config == {"tracing": False, "metrics": False, "logs": False, "operation_spans": False}
    assert not otel.enabled()
    with otel.llm_span("ollama", "qwen2.5"):
        otel.note_usage(10, 5)  # no span, nothing raised


@pytest.fixture
def traced(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """OTEL_ENABLED with spans kept in memory instead of sent."""

    from opentelemetry.exporter.otlp.proto.http import trace_exporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", lambda: exporter)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "docrag-test")
    clear_dependency_caches()
    try:
        yield exporter
    finally:
        HTTPXClientInstrumentor().uninstrument()
        monkeypatch.setattr(otel, "_tracer", None)
        monkeypatch.setattr(otel, "_provider", None)
        clear_dependency_caches()


def test_requests_and_llm_calls_become_spans(traced: Any) -> None:
    app = create_app()
    assert otel.enabled()
    with TestClient(app) as client:
        assert client.get("/config", headers={"X-Request-ID": "abc123"}).status_code == 200
        assert client.get("/health").status_code == 200
    with otel.llm_span("ollama", "qwen2.5"):
        otel.note_usage(120, 30)
    otel._provider.force_flush()
    spans = traced.get_finished_spans()
    server = [span for span in spans if span.attributes.get("docrag.request_id") == "abc123"]
    assert server, [span.name for span in spans]
    assert not any("/health" in span.name for span in spans)
    (llm,) = [span for span in spans if span.name == "gen_ai.chat"]
    assert llm.attributes["gen_ai.request.model"] == "qwen2.5"
    assert llm.attributes["gen_ai.usage.input_tokens"] == 120
    assert llm.attributes["gen_ai.usage.output_tokens"] == 30
    assert llm.resource.attributes["service.name"] == "docrag-test"


def test_an_outgoing_calls_span_keeps_no_query_or_credentials() -> None:
    recorded: dict[str, Any] = {}
    span = SimpleNamespace(is_recording=lambda: True, set_attribute=recorded.__setitem__)
    request = SimpleNamespace(url=httpx.URL("https://u:p@example.com/a/b?sig=secret#x"))
    otel._without_query(span, request)
    assert recorded["url.full"] == "https://example.com/a/b"


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Any:
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = sdk.TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(otel, "_tracer", provider.get_tracer("test"))
    return exporter


def test_a_failed_model_call_records_its_type_only(spans: Any) -> None:
    with pytest.raises(RuntimeError):  # noqa: PT012 - the cause is raised inside on purpose
        with otel.llm_span("openai", "gpt"):
            try:
                raise ValueError("near 'the secret prompt' at http://user:pw@host/v1")
            except ValueError as exc:
                raise RuntimeError("The provider refused.") from exc
    (span,) = spans.get_finished_spans()
    assert span.attributes["error.type"] == "RuntimeError"
    assert not span.events
    assert "secret prompt" not in str(span.to_json())


def test_a_stopped_stream_is_not_an_error(spans: Any) -> None:
    def stream() -> Any:
        with otel.llm_span("ollama", "qwen"):
            yield "a"
            yield "b"

    deltas = stream()
    next(deltas)
    deltas.close()
    (span,) = spans.get_finished_spans()
    assert span.status.is_ok or span.status.status_code.name == "UNSET"
    assert span.attributes["docrag.stopped"] is True


def test_a_request_span_keeps_only_its_query_names() -> None:
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    span = (
        sdk.TracerProvider()
        .get_tracer("t")
        .start_span("GET /documents", attributes={"url.query": "q=alice%20smith&limit=5&q=b"})
    )
    otel.keep_query_names(span)
    assert span.attributes["url.query"] == "q&limit"

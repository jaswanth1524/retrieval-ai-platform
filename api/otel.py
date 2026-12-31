"""OpenTelemetry tracing, off unless OTEL_ENABLED=true (and the ``otel`` extra installed).

With it on, every HTTP request (but /health and /metrics) is a server span (FastAPI's
own request telemetry, given this module's provider), every
outgoing httpx call (URL ingest, webhooks, provider health) a client span with its
query string left out (a fetched URL can carry a signed query), and every LLM call a
``gen_ai.chat`` span with the provider, the model and the token counts the provider
reported: never the prompt, the answer or an error's message (its type only). A
request's query keeps only its parameter names. Spans go to an OTLP/HTTP collector set the
standard way (OTEL_EXPORTER_OTLP_ENDPOINT, OTEL_EXPORTER_OTLP_HEADERS, ...).

Off, nothing here imports OpenTelemetry and every hook is a no-op.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator
from typing import Any

from fastapi.telemetry import TelemetryConfig

from api.settings import AppSettings

logger = logging.getLogger(__name__)

# Paths never traced: probes and scrapes, polled every few seconds.
EXCLUDED_PATHS = frozenset({"/health", "/health/ready", "/metrics"})

_state = threading.local()
_tracer: Any = None
_provider: Any = None


def enabled() -> bool:
    """Whether ``telemetry_config`` turned tracing on in this process."""

    return _tracer is not None


def telemetry_config(settings: AppSettings) -> TelemetryConfig:
    """``FastAPI(telemetry=...)`` for these settings: off entirely without
    OTEL_ENABLED (FastAPI's native request telemetry costs a little even with no SDK);
    with it, request spans on this module's provider, without FastAPI's own metrics
    (Prometheus has them) or exception logs (whose messages can quote a request).

    With OTEL_ENABLED this also sets the process's tracer provider and instruments
    httpx, once."""

    if not settings.otel_enabled or not _start(settings):
        return {"tracing": False, "metrics": False, "logs": False, "operation_spans": False}
    return {
        "tracer_provider": _provider,
        "tracing": True,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
        "exclude": _excluded,
    }


def _excluded(scope: Any) -> bool:
    path = str(scope.get("path", ""))
    return path in EXCLUDED_PATHS


def _start(settings: AppSettings) -> bool:
    global _tracer, _provider
    if _tracer is not None:
        return True
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource
        from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError:
        logger.warning(
            "OTEL_ENABLED is set but OpenTelemetry's SDK isn't installed: install the "
            "otel extra (uv sync --extra otel; UV_EXTRAS=otel for the image). Not tracing."
        )
        return False

    provider = TracerProvider(
        resource=Resource.create({SERVICE_NAME: settings.otel_service_name}),
        sampler=ParentBased(TraceIdRatioBased(float(settings.otel_sample_ratio))),
    )

    class QueryNamesOnly(SpanProcessor):
        def on_start(self, span: Any, parent_context: Any = None) -> None:
            keep_query_names(span)

    # First, so the exporter never sees a query's values.
    provider.add_span_processor(QueryNamesOnly())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument(tracer_provider=provider, request_hook=_without_query)
    _provider = provider
    _tracer = provider.get_tracer("docrag")
    logger.info("Tracing to OpenTelemetry as %s.", settings.otel_service_name)
    return True


def keep_query_names(span: Any) -> None:
    """Keep only the parameter names of a request's query (``url.query``): FastAPI's
    server span records the values (``?q=`` searches a document's name, a filter can
    name a person), and has no hook to leave them out."""

    query = (getattr(span, "attributes", None) or {}).get("url.query")
    if isinstance(query, str) and query:
        from urllib.parse import parse_qsl

        names = [name for name, _ in parse_qsl(query, keep_blank_values=True)]
        span.set_attribute("url.query", "&".join(dict.fromkeys(names)))


@contextlib.contextmanager
def untraced() -> Iterator[None]:
    """No span for the HTTP requests inside: for an address that is a secret itself (a
    webhook's path), which the span would carry to the collector."""

    if _tracer is None:
        yield
        return
    from opentelemetry.instrumentation.utils import suppress_http_instrumentation

    with suppress_http_instrumentation():
        yield


def _without_query(span: Any, request: Any) -> None:
    """The httpx span's URL without its query string or credentials."""

    url = getattr(request, "url", None)
    if url is None or not span.is_recording():
        return
    clean = url.copy_with(query=None, fragment=None, username=None, password=None)
    span.set_attribute("url.full", str(clean))
    span.set_attribute("http.url", str(clean))


def note_request_id(request_id: str) -> None:
    """Name the request's id on its server span (the id logs and traces carry)."""

    if _tracer is None:
        return
    from opentelemetry import trace

    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("docrag.request_id", request_id)


@contextlib.contextmanager
def llm_span(provider: str, model: str) -> Iterator[None]:
    """A ``gen_ai.chat`` span around one LLM call (a stream included: it lasts until the
    stream is read or closed). Usage reported during it (``note_usage``) lands on it."""

    if _tracer is None:
        yield
        return
    span = _tracer.start_span(
        "gen_ai.chat",
        attributes={
            "gen_ai.operation.name": "chat",
            "gen_ai.system": provider,
            "gen_ai.request.model": model,
        },
    )
    previous = getattr(_state, "span", None)
    _state.span = span
    try:
        yield
    except GeneratorExit:
        # The reader stopped (Stop, a client gone, a cut-off continued): not a failure.
        span.set_attribute("docrag.stopped", True)
        raise
    except BaseException as exc:
        # The type only: no exception event, whose message and chained causes can quote
        # the prompt or a provider URL with credentials in it.
        from opentelemetry.trace import Status, StatusCode

        span.set_attribute("error.type", type(exc).__name__)
        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
        raise
    finally:
        _state.span = previous
        span.end()


def note_usage(prompt_tokens: int, completion_tokens: int) -> None:
    """The token counts of the LLM call in progress on this thread, on its span."""

    span = getattr(_state, "span", None)
    if span is None:
        return
    if prompt_tokens:
        span.set_attribute("gen_ai.usage.input_tokens", prompt_tokens)
    if completion_tokens:
        span.set_attribute("gen_ai.usage.output_tokens", completion_tokens)

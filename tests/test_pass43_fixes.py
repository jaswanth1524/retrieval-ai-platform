"""Pass 43: what a read-through of pass 42 found (each test fails on the code before)."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from api import otel
from api.extraction import ExtractionField, extract_row, parse_extraction
from api.llm import ChatMessage, reset_finish_reason
from api.reranking import RerankedChunk
from api.settings import AppSettings
from tests.factories import make_test_settings

ROOT = Path(__file__).resolve().parents[1]


# ---- CI: the scanned PDF the docker-ocr job uploads ------------------------------------


def test_the_ci_scanned_pdf_is_generated_from_a_file_not_an_inline_quoted_script() -> None:
    # The inline `python -c '...'` held "Pillow's" in a comment: the quote ended the
    # shell string, Python ran a truncated script, wrote nothing and exited 0.
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["docker-ocr"]["steps"]
    run = next(step["run"] for step in steps if step.get("name", "").startswith("OCR a scanned"))
    assert "make_scanned_pdf.py" in run and "test -s /tmp/scanned.pdf" in run
    assert "docrag:ci-ocr -c" not in run


def test_the_ci_generator_writes_a_pdf() -> None:
    pytest.importorskip("PIL")
    import subprocess

    out = subprocess.run(
        [sys.executable, str(ROOT / ".github/ci/make_scanned_pdf.py")],
        capture_output=True,
        check=True,
    ).stdout
    assert out.startswith(b"%PDF") and len(out) > 1000


def test_compose_gives_the_parse_child_room_for_ocr() -> None:
    from api.parse_isolation import OCR_PARSE_MEMORY_MB

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    limit = compose["services"]["api"]["environment"]["PARSE_MEMORY_LIMIT_MB"]
    assert int(limit.split(":-")[1].rstrip("}")) >= OCR_PARSE_MEMORY_MB


# ---- S3: names as a folder's, listings that aren't ------------------------------------


# ---- OTel: no message text, no stop as an error, no query values ----------------------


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


# ---- Extraction --------------------------------------------------------------------------


def _passage() -> RerankedChunk:
    return RerankedChunk(
        "p1",
        "c.md",
        1,
        "Terms",
        "c1",
        "The rate is .5% from 1 March and the vendor is Acme Inc.",
        1.0,
        1.0,
    )


@pytest.mark.parametrize(
    ("reply", "fields", "expected"),
    [
        ("rate: .5% [1]", ["rate"], [("found", ".5%")]),
        ("vendor: Acme Inc. [1]", ["vendor"], [("found", "Acme Inc.")]),
        ("vendor: Acme [1].", ["vendor"], [("found", "Acme")]),
        ("1. vendor: Acme [1]", ["vendor"], [("found", "Acme")]),
        ("`vendor`: Acme [1]", ["vendor"], [("found", "Acme")]),
        ("Start date: 1 March [1]", ["start_date"], [("found", "1 March")]),
        (
            '{"vendor": "Acme [1]", "end": null}',
            ["vendor", "end"],
            [("found", "Acme"), ("not_found", None)],
        ),
        ('{"vendor": {"value": "Acme", "source": 1}}', ["vendor"], [("found", "Acme")]),
        ('Here:\n```json\n{"vendor": "Acme [1]"}\n```', ["vendor"], [("found", "Acme")]),
        ("vendor: NOT FOUND in the sources [1]", ["vendor"], [("not_found", None)]),
        ("vendor: item not found in stock [1]", ["vendor"], [("found", "item not found in stock")]),
    ],
)
def test_replies_are_read_as_models_write_them(
    reply: str, fields: list[str], expected: list[tuple[str, str | None]]
) -> None:
    values = parse_extraction(reply, [ExtractionField(name) for name in fields], [_passage()])
    assert [(value.status, value.value) for value in values] == expected


class _CutGenerator:
    def __init__(self) -> None:
        self.max_tokens = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.max_tokens = int(settings.llm_max_tokens)
        reset_finish_reason("length")
        return "f0: Acme [1]"

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        raise NotImplementedError


def test_a_long_field_list_gets_room_and_a_cut_reply_is_flagged() -> None:
    fields = [ExtractionField(f"f{n}") for n in range(20)]
    generator = _CutGenerator()
    row = extract_row("c.md", fields, [_passage()], generator, make_test_settings())
    assert generator.max_tokens >= 20 * 40
    assert row.truncated
    assert [value.status for value in row.values][:2] == ["found", "not_found"]


def test_extractions_stop_with_the_server_and_their_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routes import workspaces
    from api.routes.extraction import extraction_store

    job = extraction_store().add("docrag_documents__legal", ["c.md"])
    assert job is not None
    try:
        source = Path(workspaces.__file__).read_text()
        assert "extraction_store().abort(" in source
        assert "extraction_store().abort()" in (ROOT / "api/main.py").read_text()
        extraction_store().abort("docrag_documents__legal")
        assert job.abort.is_set() and job.cancel.is_set()
    finally:
        job.state = "cancelled"


def test_every_image_build_refreshes_the_apt_upgrade_layer() -> None:
    # Cached, `apt-get upgrade` stayed as old as the first build that ran it: a fresh
    # build was 24 packages ahead, with fixable HIGH advisories, under the same Dockerfile.
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert dockerfile.index('ARG APT_REFRESH=""') < dockerfile.index("apt-get upgrade")
    for name in ("ci.yml", "release.yml"):
        workflow = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("docker/build-push-action"):
                    assert "APT_REFRESH=" in str(step["with"].get("build-args", "")), step
                if "docker buildx build" in str(step.get("run", "")):
                    assert "APT_REFRESH=" in step["run"], step

"""Pass 43: what a read-through of pass 42 found (each test fails on the code before)."""

from __future__ import annotations

import io
import logging
import sys
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import SecretStr

from api import otel
from api.extraction import ExtractionField, extract_row, parse_extraction
from api.llm import ChatMessage, reset_finish_reason
from api.reranking import RerankedChunk
from api.s3_source import S3Source
from api.settings import AppSettings
from api.watch import FolderWatcher, PathFilter, watched_workspaces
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


def _fake_ocr(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    monkeypatch.setattr("api.parsers.pdf._get_ocr_engine", lambda _cls: engine)


def _scanned_pdf() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(out, format="PDF", resolution=72)
    return out.getvalue()


def test_running_out_of_parse_memory_in_ocr_is_a_memory_error_not_a_skipped_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Under PARSE_MEMORY_LIMIT_MB the engine's allocation failed, the page was skipped
    # as unreadable, and the document failed as "no extractable text".
    pytest.importorskip("pdfplumber")
    pytest.importorskip("PIL")
    from api.parsers.pdf import _ocr_pdf_pages, read_images

    def engine(_image: Any) -> Any:
        raise MemoryError

    _fake_ocr(monkeypatch, engine)
    with pytest.raises(MemoryError):
        _ocr_pdf_pages("s.pdf", _scanned_pdf(), [1], make_test_settings())
    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(picture, format="PNG")
    with pytest.raises(MemoryError):
        read_images([picture.getvalue()], make_test_settings(), 1)


def test_startup_warns_when_the_parse_cap_is_too_small_for_ocr(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from api.startup.config_checks import warn_on_small_parse_memory_for_ocr

    monkeypatch.setattr("api.parsers.image.ocr_available", lambda: True)
    with caplog.at_level(logging.WARNING, logger="api.startup.config_checks"):
        warn_on_small_parse_memory_for_ocr(
            make_test_settings(parse_memory_limit_mb=2048, parse_timeout_seconds=300)
        )
        warn_on_small_parse_memory_for_ocr(
            make_test_settings(parse_memory_limit_mb=4096, parse_timeout_seconds=300)
        )
    assert [record.message[:24] for record in caplog.records] == ["PARSE_MEMORY_LIMIT_MB=20"]


def test_doctor_says_ocr_needs_more_than_the_parse_cap() -> None:
    from api.doctor import diagnose

    findings = diagnose(
        make_test_settings(parse_memory_limit_mb=2048, parse_timeout_seconds=300),
        ocr_installed=lambda: True,
        ollama_models=lambda _settings: None,
    )
    assert any(f.subject == "PARSE_MEMORY_LIMIT_MB" and f.level == "warning" for f in findings)


# ---- S3: names as a folder's, listings that aren't ------------------------------------


BUCKET_SECRET = "wJalrXUtnFEMI-test-only-K7MDENG"


def _bucket_settings(**values: Any) -> AppSettings:
    return make_test_settings(
        s3_bucket="b",
        s3_endpoint="https://s3.example.com",
        s3_access_key_id="AKID",
        s3_secret_access_key=SecretStr(BUCKET_SECRET),
        **values,
    )


def _listing(keys: Sequence[str]) -> bytes:
    contents = "".join(
        f"<Contents><Key>{key}</Key><Size>9</Size>"
        "<LastModified>2026-12-01T10:00:00Z</LastModified></Contents>"
        for key in keys
    )
    return (
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        f"<IsTruncated>false</IsTruncated>{contents}</ListBucketResult>"
    ).encode()


def _source(settings: AppSettings, listing: bytes, status: int = 200) -> S3Source:
    def handler(request: httpx.Request) -> httpx.Response:
        if "list-type" in str(request.url):
            return httpx.Response(status, content=listing)
        return httpx.Response(200, content=b"# Title\n\nText.")

    return S3Source(settings, httpx.Client(transport=httpx.MockTransport(handler)))


def test_objects_are_named_as_a_folders_files_are() -> None:
    keys = [" lead.md", "a//b.md", ".hidden.md", "~$lock.docx", "docs/.trash/x.md", "ok.md"]
    source = _source(_bucket_settings(), _listing(keys))
    scan = source.scan(10**6, PathFilter(), keep_paths=True)
    assert set(scan.files) == {"ok.md"}
    assert {problem.split(":")[0] for problem in scan.problems} == {" lead.md", "a//b.md"}
    assert not scan.incomplete
    # A refused name is still there: nothing indexed is deleted on its account.
    present = source.present_names(keep_paths=True) or set()
    assert {" lead.md", "a//b.md", "ok.md"} <= present
    # By base name (S3_KEEP_PATHS off) "a//b.md" is "b.md", as the folder scan names it.
    flat = _source(_bucket_settings(), _listing(["a//b.md"])).scan(
        10**6, PathFilter(), keep_paths=False
    )
    assert set(flat.files) == {"b.md"}


def test_a_padded_object_name_is_never_indexed_then_deleted() -> None:
    # Ingest stored " lead.md" as "lead.md"; the next listing missed "lead.md" and
    # S3_DELETE_MISSING deleted it.
    settings = _bucket_settings(watch_delete_missing=True, watch_interval_seconds=10)
    source = _source(settings, _listing([" lead.md", "ok.md"]))
    indexed: dict[str, float | None] = {}
    deleted: list[str] = []

    def enqueue(name: str, _content: bytes, mtime: float) -> None:
        indexed[name.strip()] = mtime

    watcher = FolderWatcher(
        settings,
        lambda: dict(indexed),
        enqueue,
        lambda name: deleted.append(name),
        source=source,
        list_owned=lambda: set(indexed),
    )
    for _ in range(3):
        watcher.scan_once()
    assert set(indexed) == {"ok.md"} and deleted == []


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>Sign in</body></html>",
        b'<ListBucketResult xmlns="http://doc.s3.amazonaws.com/2006-03-01"/>',
        b"<ListBucketResult/>",
    ],
)
def test_a_reply_that_isnt_an_s3_listing_is_an_incomplete_scan(body: bytes) -> None:
    scan = _source(_bucket_settings(), body).scan(10**6, PathFilter(), keep_paths=True)
    assert scan.incomplete and scan.problems


def test_the_buckets_workspace_is_watched_and_shared_with_no_folder(tmp_path: Path) -> None:
    from api.watch import check_bucket_workspace

    settings = _bucket_settings(s3_workspace="docs")
    assert watched_workspaces(settings) == {"docs"}
    check_bucket_workspace(settings.model_copy(update={"watch_dir": str(tmp_path)}))
    with pytest.raises(RuntimeError, match="both feed"):
        check_bucket_workspace(
            settings.model_copy(update={"watch_dir": str(tmp_path), "watch_workspace": "docs"})
        )


@pytest.mark.parametrize(
    ("status", "code", "said"),
    [
        (403, "SignatureDoesNotMatch", "S3_SECRET_ACCESS_KEY"),
        (404, "NoSuchBucket", "S3_BUCKET"),
        (400, "AuthorizationHeaderMalformed", "S3_REGION"),
    ],
)
def test_doctor_names_what_is_wrong_with_the_bucket(status: int, code: str, said: str) -> None:
    from api.doctor import diagnose
    from api.s3_source import check_bucket

    body = f"<Error><Code>{code}</Code><Message>m</Message></Error>".encode()
    settings = _bucket_settings()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body)

    problem = check_bucket(settings, httpx.Client(transport=httpx.MockTransport(handler)))
    assert problem is not None and code in problem and said in problem
    assert BUCKET_SECRET not in problem and "AKID" not in problem
    ok = check_bucket(
        settings,
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, content=_listing([]))
            )
        ),
    )
    assert ok is None
    findings = diagnose(
        settings, check_bucket=lambda _settings: problem, ollama_models=lambda _s: None
    )
    assert any(f.subject == "S3_BUCKET" and said in f.message for f in findings)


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

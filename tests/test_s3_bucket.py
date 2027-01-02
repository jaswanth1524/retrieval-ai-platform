"""An S3-compatible bucket watched like a folder (S3_BUCKET)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from api.s3_source import S3Source, sign_v4
from api.settings import AppSettings
from api.watch import FolderWatcher, PathFilter, watched_workspaces
from tests.factories import make_test_settings
from tests.helpers.s3 import S3_SECRET, Bucket, bucket_source

VECTOR = {
    "access_key": "AKIDEXAMPLE",
    "secret_key": S3_SECRET,
    "region": "us-east-1",
    "service": "service",
    "now": dt.datetime(2015, 8, 30, 12, 36, tzinfo=dt.UTC),
}


def test_requests_are_signed_as_aws_test_suite_says() -> None:
    # aws-sig-v4-test-suite: get-vanilla and get-vanilla-query-order-key-case.
    plain = sign_v4("GET", "https://example.amazonaws.com/", {}, **VECTOR)
    assert plain["authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )
    ordered = sign_v4(
        "GET", "https://example.amazonaws.com/?Param2=value2&Param1=value1", {}, **VECTOR
    )
    assert ordered["authorization"].endswith(
        "b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500"
    )


def test_a_query_already_percent_encoded_is_signed_once() -> None:
    # A listing's prefix goes out encoded (prefix=team%2F); signing it encoded again
    # (team%252F) was refused by a real server with 403.
    sent = sign_v4("GET", "https://h/docs?list-type=2&prefix=team%2F", {}, **VECTOR)
    plain = sign_v4("GET", "https://h/docs?list-type=2&prefix=team/", {}, **VECTOR)
    assert sent["authorization"] == plain["authorization"]


def test_the_listing_is_paged_filtered_and_signed() -> None:
    bucket = Bucket(
        {
            "team/a.md": b"# A",
            "team/sub/b.pdf": b"%PDF-1.4",
            "team/tool.exe": b"MZ",
            "team/huge.txt": b"x" * 50,
            "team/c.txt": b"C",
        }
    )
    source = bucket_source(bucket)
    scan = source.scan(40, PathFilter((), ()), keep_paths=True)
    assert sorted(scan.files) == ["a.md", "c.txt", "sub/b.pdf"]
    assert not scan.incomplete and any("huge.txt" in problem for problem in scan.problems)
    assert source.present_names(keep_paths=True) == {
        "a.md",
        "c.txt",
        "huge.txt",
        "sub/b.pdf",
        "tool.exe",
    }
    first = bucket.requests[0]
    assert first.url.path == "/docs" and first.url.params["prefix"] == "team/"
    assert first.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/")
    assert S3_SECRET not in str(first.url) and S3_SECRET not in str(first.headers)
    assert source.read(scan.files["sub/b.pdf"], 40) == b"%PDF-1.4"
    with pytest.raises(OSError, match="MAX_UPLOAD_BYTES"):
        source.read(scan.files["c.txt"], 0)


def test_a_refused_listing_is_incomplete_and_says_nothing_of_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = bucket_source(Bucket({}), s3_keep_paths=False)
    source._client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(403)))
    scan = source.scan(40, PathFilter((), ()), keep_paths=False)
    assert scan.incomplete and scan.problems == ["s3://docs/team/: listing refused (HTTP 403)"]
    assert source.present_names(keep_paths=False) is None
    assert S3_SECRET not in caplog.text


def test_the_watcher_indexes_the_bucket_and_deletes_what_left_it() -> None:
    bucket = Bucket({"team/a.md": b"# A", "team/b.md": b"# B"})
    settings = make_test_settings(
        s3_bucket="docs",
        s3_endpoint="https://minio.example:9000",
        s3_prefix="team/",
        s3_access_key_id="AKID",
        s3_secret_access_key=S3_SECRET,
        watch_delete_missing=True,
    )
    source = S3Source(settings, client=httpx.Client(transport=httpx.MockTransport(bucket)))
    indexed: dict[str, float | None] = {}
    deleted: list[str] = []

    def enqueue(name: str, content: bytes, mtime: float) -> None:
        indexed[name] = mtime

    watcher = FolderWatcher(settings, lambda: dict(indexed), enqueue, deleted.append, source=source)
    watcher.scan_once()  # seen once: read on the next pass if unchanged
    assert indexed == {}
    assert sorted(watcher.scan_once()["indexed"]) == ["a.md", "b.md"]
    assert watcher.status().folder == "s3://docs/team/"
    del bucket.objects["team/b.md"]
    assert watcher.scan_once()["deleted"] == ["b.md"] and deleted == ["b.md"]


def test_an_http_endpoint_needs_saying_so() -> None:
    with pytest.raises(ValidationError, match="S3_ALLOW_HTTP"):
        make_test_settings(s3_bucket="docs", s3_endpoint="http://minio:9000")
    with pytest.raises(ValidationError, match="without credentials"):
        make_test_settings(s3_bucket="docs", s3_endpoint="https://key:secret@minio:9000")
    assert make_test_settings(
        s3_bucket="docs", s3_endpoint="http://minio:9000", s3_allow_http=True
    ).s3_allow_http


def test_a_bucket_that_cant_be_reached_makes_an_incomplete_scan_not_an_error() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    source = bucket_source(Bucket({}))
    source._client = httpx.Client(transport=httpx.MockTransport(refuse))
    scan = source.scan(40, PathFilter((), ()), keep_paths=True)
    assert scan.incomplete and scan.problems == ["s3://docs/team/: ConnectError"]


def test_an_object_that_cant_be_read_is_retried_by_the_watcher() -> None:
    bucket = Bucket({"team/a.md": b"# A"})
    source = bucket_source(bucket)
    files = source.scan(40, PathFilter((), ()), keep_paths=True).files

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    source._client = httpx.Client(transport=httpx.MockTransport(refuse))
    with pytest.raises(OSError):  # what the watcher catches and retries
        source.read(files["a.md"], 40)


def test_a_key_path_would_rewrite_is_fetched_as_listed() -> None:
    # Named by its base name (S3_KEEP_PATHS off): with paths kept, pass 43 reports such
    # a key instead (its stored name would differ from the listed one).
    bucket = Bucket({"team/reports//q1.md": b"# Q1"})
    source = bucket_source(bucket)
    files = source.scan(40, PathFilter((), ()), keep_paths=False).files
    (name,) = files
    assert source.read(files[name], 40) == b"# Q1"
    assert bucket.requests[-1].url.raw_path.endswith(b"/team/reports//q1.md")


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
    from api.watch import check_source_workspaces

    settings = _bucket_settings(s3_workspace="docs")
    assert watched_workspaces(settings) == {"docs"}
    check_source_workspaces(settings.model_copy(update={"watch_dir": str(tmp_path)}))
    with pytest.raises(RuntimeError, match="both feed"):
        check_source_workspaces(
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


def test_an_excluded_folder_of_a_bucket_is_left_out() -> None:
    from api.watch import PathFilter

    source = bucket_source(
        Bucket({"team/a.md": b"a", "team/drafts/b.md": b"b", "team/x/drafts/y/c.md": b"c"})
    )
    scan = source.scan(40, PathFilter((), ("drafts",)), keep_paths=True)
    assert sorted(scan.files) == ["a.md"] and not scan.incomplete


def test_an_object_whose_listed_size_is_not_a_number_is_still_read() -> None:
    """It ended the whole pass, for every object. The limit still holds while reading."""

    bucket = Bucket({"team/a.md": b"# A", "team/b.md": b"# B"})

    def odd(request: httpx.Request) -> httpx.Response:
        answered = bucket(request)
        content = answered.content.replace(b"<Size>3<", b"<Size>unknown<")
        return httpx.Response(answered.status_code, content=content)

    source = bucket_source(odd)  # type: ignore[arg-type]
    scan = source.scan(40, PathFilter((), ()), keep_paths=True)
    assert sorted(scan.files) == ["a.md", "b.md"] and not scan.incomplete
    assert source.read(scan.files["a.md"], 40) == b"# A"
    with pytest.raises(OSError, match="MAX_UPLOAD_BYTES"):
        source.read(scan.files["a.md"], 2)

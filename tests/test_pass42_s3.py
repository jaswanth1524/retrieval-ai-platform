"""Pass 42: an S3-compatible bucket watched like a folder (S3_BUCKET)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from api.s3_source import S3Source, sign_v4
from api.watch import FolderWatcher, PathFilter
from tests.factories import make_test_settings

SECRET = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
VECTOR = {
    "access_key": "AKIDEXAMPLE",
    "secret_key": SECRET,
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


def _page(keys: list[tuple[str, int]], token: str = "") -> bytes:
    contents = "".join(
        f"<Contents><Key>{key}</Key><Size>{size}</Size>"
        "<LastModified>2026-12-01T10:00:00.000Z</LastModified></Contents>"
        for key, size in keys
    )
    more = f"<IsTruncated>true</IsTruncated><NextContinuationToken>{token}</NextContinuationToken>"
    return (
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        + contents
        + (more if token else "<IsTruncated>false</IsTruncated>")
        + "</ListBucketResult>"
    ).encode()


class Bucket:
    """A bucket behind httpx.MockTransport: two listing pages, then the objects."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.params.get("list-type") == "2":
            keys = sorted((key, len(body)) for key, body in self.objects.items())
            if request.url.params.get("continuation-token") == "next":
                return httpx.Response(200, content=_page(keys[2:]))
            return httpx.Response(200, content=_page(keys[:2], token="next" if keys[2:] else ""))
        key = request.url.path.split("/", 2)[2]
        if key not in self.objects:
            return httpx.Response(404)
        return httpx.Response(200, content=self.objects[key])


def _source(bucket: Bucket, **settings: Any) -> S3Source:
    config = make_test_settings(
        s3_bucket="docs",
        s3_endpoint="https://minio.example:9000",
        s3_prefix="team/",
        s3_access_key_id="AKID",
        s3_secret_access_key=SECRET,
        **settings,
    )
    return S3Source(config, client=httpx.Client(transport=httpx.MockTransport(bucket)))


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
    source = _source(bucket)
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
    assert SECRET not in str(first.url) and SECRET not in str(first.headers)
    assert source.read(scan.files["sub/b.pdf"], 40) == b"%PDF-1.4"
    with pytest.raises(OSError, match="MAX_UPLOAD_BYTES"):
        source.read(scan.files["c.txt"], 0)


def test_a_refused_listing_is_incomplete_and_says_nothing_of_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = _source(Bucket({}), s3_keep_paths=False)
    source._client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(403)))
    scan = source.scan(40, PathFilter((), ()), keep_paths=False)
    assert scan.incomplete and scan.problems == ["s3://docs/team/: listing refused (HTTP 403)"]
    assert source.present_names(keep_paths=False) is None
    assert SECRET not in caplog.text


def test_the_watcher_indexes_the_bucket_and_deletes_what_left_it() -> None:
    bucket = Bucket({"team/a.md": b"# A", "team/b.md": b"# B"})
    settings = make_test_settings(
        s3_bucket="docs",
        s3_endpoint="https://minio.example:9000",
        s3_prefix="team/",
        s3_access_key_id="AKID",
        s3_secret_access_key=SECRET,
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

    source = _source(Bucket({}))
    source._client = httpx.Client(transport=httpx.MockTransport(refuse))
    scan = source.scan(40, PathFilter((), ()), keep_paths=True)
    assert scan.incomplete and scan.problems == ["s3://docs/team/: ConnectError"]


def test_an_object_that_cant_be_read_is_retried_by_the_watcher() -> None:
    bucket = Bucket({"team/a.md": b"# A"})
    source = _source(bucket)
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
    source = _source(bucket)
    files = source.scan(40, PathFilter((), ()), keep_paths=False).files
    (name,) = files
    assert source.read(files[name], 40) == b"# Q1"
    assert bucket.requests[-1].url.raw_path.endswith(b"/team/reports//q1.md")

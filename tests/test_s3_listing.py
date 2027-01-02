"""An S3 bucket's listing (api/s3_source.py): odd object names, and what the service
says when it refuses."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, quote_plus
from xml.sax.saxutils import escape

import httpx
import pytest

from api.s3_source import S3Source, check_bucket
from api.watch import PathFilter
from tests.factories import make_test_settings

EVERYTHING = PathFilter((), ())


def _listing(keys: list[str], encoding: str | None) -> bytes:
    contents = "".join(
        f"<Contents><Key>{key}</Key><Size>5</Size>"
        "<LastModified>2026-12-01T10:00:00.000Z</LastModified></Contents>"
        for key in keys
    )
    said = f"<EncodingType>{encoding}</EncodingType>" if encoding else ""
    return (
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        f"{said}{contents}<IsTruncated>false</IsTruncated></ListBucketResult>"
    ).encode()


class Service:
    """A bucket whose listing is encoded as asked, or (``ignores``) never."""

    def __init__(self, keys: list[str], ignores: bool = False) -> None:
        self.keys, self.ignores = keys, ignores
        self.paths: list[bytes] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.params.get("list-type") == "2":
            if request.url.params.get("encoding-type") == "url" and not self.ignores:
                return httpx.Response(200, content=_listing(list(map(_as_s3, self.keys)), "url"))
            # As AWS does: a character XML can't hold makes the whole page unreadable.
            plain = [
                "".join(f"&#x{ord(c):x};" if ord(c) < 32 else c for c in escape(key))
                for key in self.keys
            ]
            return httpx.Response(200, content=_listing(plain, None))
        self.paths.append(request.url.raw_path)
        return httpx.Response(200, content=b"hello")


def _as_s3(key: str) -> str:
    # What a real SeaweedFS sends: folders with %20 for a space, the last part with "+".
    folder, slash, name = key.rpartition("/")
    return quote(folder + slash, safe="/") + quote_plus(name)


def _source(service: Any, **settings: Any) -> S3Source:
    config = make_test_settings(
        s3_bucket="docs",
        s3_endpoint="https://s3.example",
        s3_access_key_id="AKID",
        s3_secret_access_key="secret",
        **settings,
    )
    return S3Source(config, client=httpx.Client(transport=httpx.MockTransport(service)))


def test_one_key_xml_cannot_hold_does_not_stop_the_bucket() -> None:
    source = _source(Service(["a.md", "bad\x01name.md", "z.md"]))
    scan = source.scan(100, EVERYTHING, keep_paths=True)
    assert sorted(scan.files) == ["a.md", "z.md"] and not scan.incomplete
    # The odd one is named, without its control character going to a terminal or a page.
    (problem,) = scan.problems
    assert "name.md" in problem and problem.isprintable()


@pytest.mark.parametrize("ignores", [False, True])
def test_keys_with_plus_percent_and_spaces_are_read_as_they_are(ignores: bool) -> None:
    keys = ["a b.md", "a+b.md", "100%.md", "a%20b.md", "a&b.md", "é.md", "my notes/x+y z.md"]
    service = Service(keys, ignores)
    source = _source(service)
    scan = source.scan(100, EVERYTHING, keep_paths=True)
    assert sorted(scan.files) == sorted(keys) and scan.problems == []
    for key in keys:
        assert source.read(scan.files[key], 100) == b"hello"
        assert service.paths[-1] == f"/docs/{quote(key, safe='/-_.~')}".encode()


def test_a_prefix_with_a_space_still_matches_encoded_keys() -> None:
    source = _source(Service(["my notes/a.md"]), s3_prefix="my notes/")
    assert list(source.scan(100, EVERYTHING, keep_paths=True).files) == ["a.md"]


def _refusal(status: int, code: str) -> httpx.Client:
    body = f"<Error><Code>{code}</Code><Message>no</Message></Error>".encode()
    return httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status, content=body))
    )


def test_the_services_own_error_is_shown_with_what_to_do() -> None:
    source = _source(Service([]))
    source._client = _refusal(403, "RequestTimeTooSkewed")
    scan = source.scan(100, EVERYTHING, keep_paths=True)
    assert scan.incomplete
    (problem,) = scan.problems
    assert "HTTP 403 (RequestTimeTooSkewed)" in problem and "clock" in problem
    config = make_test_settings(s3_bucket="docs", s3_endpoint="https://s3.example")
    assert "clock" in (check_bucket(config, source._client) or "")


def test_an_error_code_that_is_not_one_is_left_out() -> None:
    source = _source(Service([]))
    source._client = _refusal(403, "&lt;b&gt;hello there")
    (problem,) = source.scan(100, EVERYTHING, keep_paths=True).problems
    assert problem.endswith("listing refused (HTTP 403)")


def test_an_object_the_key_may_not_read_says_so() -> None:
    source = _source(Service(["a.md"]))
    state = source.scan(100, EVERYTHING, keep_paths=True).files["a.md"]
    source._client = _refusal(403, "AccessDenied")
    with pytest.raises(OSError, match=r"HTTP 403 \(AccessDenied\)"):
        source.read(state, 100)

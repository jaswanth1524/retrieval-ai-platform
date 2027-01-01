"""What a fetched page may be: its address, its size, its compression and its encoding."""

from __future__ import annotations

import pytest

from api.url_fetch import UrlFetchError
from tests.factories import make_test_settings
from tests.routes_http.support import make_settings
from tests.test_url_fetch import _coded, _gzipped, fetch, ok


def test_a_gzip_body_cut_off_is_refused() -> None:
    whole = _gzipped(b"Intro\n" + b"word " * 5000)
    with pytest.raises(UrlFetchError, match="cut off"):
        fetch("https://example.com/a.txt", _coded(whole[: len(whole) // 2], "gzip"))


def test_every_member_of_a_multi_member_gzip_body_is_read() -> None:
    body = _gzipped(b"Intro\nfirst ") + _gzipped(b"second") + b"\0\0\0"
    assert fetch("https://example.com/a.txt", _coded(body, "gzip")).content == (
        b"Intro\nfirst second"
    )


def test_the_limit_holds_across_members() -> None:
    settings = make_settings(url_ingest_enabled=True, max_upload_bytes=1000)
    body = _gzipped(b"a" * 600) + _gzipped(b"b" * 600)
    with pytest.raises(UrlFetchError, match="larger than 1000"):
        fetch("https://example.com/a.txt", _coded(body, "gzip"), settings=settings)


@pytest.mark.parametrize("address", ["::7f00:1", "::a9fe:a9fe", "::a00:1"])
def test_ipv4_compatible_addresses_are_judged_by_their_ipv4_host(address: str) -> None:
    from api.url_fetch import is_public_address

    assert not is_public_address(address)


def test_a_page_re_encoded_past_the_upload_limit_is_kept_as_downloaded() -> None:
    # Latin-1 re-encoded as UTF-8 doubles every accented byte: the size was checked
    # before, and a page at the limit was stored and queued at twice it.
    settings = make_test_settings(url_ingest_enabled=True, max_upload_bytes=4096)
    body = b"\xe9" * 4000
    kept = fetch(
        "https://example.com/a.txt", ok(body, "text/plain; charset=latin-1"), settings=settings
    )
    assert kept.content == body
    # One that still fits once re-encoded is re-encoded, as before.
    small = fetch(
        "https://example.com/b.txt",
        ok(b"\xe9" * 100, "text/plain; charset=latin-1"),
        settings=settings,
    )
    assert small.content == b"\xef\xbb\xbf" + "é".encode() * 100


def test_a_fetched_file_is_re_encoded_only_when_it_is_read_as_text() -> None:
    rtf = rb"{\rtf1\ansi Leave is 28 days.}"
    kept = fetch("https://example.com/a.rtf", ok(rtf, "text/rtf; charset=windows-1252"))
    assert kept.content == rtf
    page = fetch(
        "https://example.com/a.html",
        ok("<p>Café</p>".encode("cp1252"), "text/html; charset=cp1252"),
    )
    assert page.content == b"\xef\xbb\xbf<p>Caf\xc3\xa9</p>"

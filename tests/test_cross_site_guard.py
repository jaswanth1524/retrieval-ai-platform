"""The cross-site guard (CROSS_SITE_GUARD, ALLOWED_HOSTS)."""

from __future__ import annotations

from typing import Any

import pytest

from api.request_guard import cross_site_refusal
from tests.factories import make_test_settings
from tests.test_request_guard import _run, _status


def _refusal(method: str, **headers: str) -> tuple[int, str] | None:
    settings: dict[str, Any] = {"allowed_hosts": [], "cors_allow_origins": []}
    return cross_site_refusal(
        method,
        {key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        make_test_settings(**settings),
    )


@pytest.mark.parametrize(
    "host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "192.168.1.5", "app.localhost"]
)
def test_local_names_and_addresses_pass(host: str) -> None:
    assert _refusal("GET", host=host) is None
    assert _refusal("POST", host=host) is None


def test_an_unknown_host_name_is_refused_as_rebinding() -> None:
    refused = _refusal("GET", host="evil.example:8000")
    assert refused is not None and refused[0] == 400
    assert "ALLOWED_HOSTS" in refused[1]


def test_allowed_hosts_and_cors_origins_let_a_name_through() -> None:
    settings = make_test_settings(
        allowed_hosts=["Docs.Example.com"], cors_allow_origins=["https://ui.example.org"]
    )
    for host in ("docs.example.com", "docs.example.com.", "ui.example.org:443"):
        assert cross_site_refusal("GET", {b"host": host.encode()}, settings) is None
    star = make_test_settings(allowed_hosts=["*"])
    assert cross_site_refusal("GET", {b"host": b"anything.example"}, star) is None


def test_a_change_from_another_site_is_refused() -> None:
    for headers in (
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"sec_fetch_site": "cross-site"},
        {"origin": "http://localhost:9999"},
    ):
        refused = _refusal("POST", host="localhost:8000", **headers)
        assert refused is not None and refused[0] == 403, headers


def test_a_same_origin_change_and_a_client_without_origin_pass() -> None:
    assert _refusal("POST", host="localhost:5173", origin="http://localhost:5173") is None
    assert _refusal("DELETE", host="localhost:8000", sec_fetch_site="same-origin") is None
    # The CLI, MCP and curl send no Origin.
    assert _refusal("POST", host="127.0.0.1:8000") is None
    # Reads aren't judged by their Origin (a cross-site page can't read the reply).
    assert _refusal("GET", host="localhost:8000", origin="https://evil.example") is None


def test_the_guard_turns_a_cross_site_upload_away_before_its_body() -> None:
    settings = make_test_settings(allowed_hosts=[])
    downstream, sent, reads = _run(
        settings,
        headers=[(b"host", b"127.0.0.1:8000"), (b"origin", b"https://evil.example")],
        chunks=[b"x" * 10],
    )
    assert _status(sent) == 403 and not downstream.called and reads == 0
    downstream, sent, _ = _run(settings, headers=[(b"host", b"rebound.example:8000")])
    assert _status(sent) == 400 and not downstream.called
    off = make_test_settings(allowed_hosts=[], cross_site_guard=False)
    downstream, sent, _ = _run(off, headers=[(b"origin", b"https://evil.example")])
    assert downstream.called


def _read(path: str, **headers: str) -> tuple[int, str] | None:
    settings = make_test_settings(allowed_hosts=[], cors_allow_origins=["https://ui.example.org"])
    return cross_site_refusal(
        "GET",
        {
            b"host": b"127.0.0.1:8000",
            **{key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        },
        settings,
        path,
    )


def test_a_cross_site_read_that_is_not_a_page_load_is_refused() -> None:
    # <img src=".../admin/migrate/export"> on another site.
    image = _read("/admin/migrate/export", sec_fetch_site="cross-site", sec_fetch_mode="no-cors")
    assert image is not None and image[0] == 403
    fetched = _read("/documents", sec_fetch_site="cross-site", sec_fetch_mode="cors")
    assert fetched is not None and fetched[0] == 403


def test_following_a_link_still_opens_but_never_an_export() -> None:
    assert (
        _read("/documents/a.pdf/original", sec_fetch_site="cross-site", sec_fetch_mode="navigate")
        is None
    )
    for path in ("/export", "/traces/export", "/admin/migrate/export", "/backups/docrag-1.zip"):
        refused = _read(path, sec_fetch_site="cross-site", sec_fetch_mode="navigate")
        assert refused is not None and refused[0] == 403, path


def test_same_site_reads_and_cors_origins_pass() -> None:
    assert _read("/export", sec_fetch_site="same-origin", sec_fetch_mode="cors") is None
    assert _read("/export") is None  # the CLI: no Sec-Fetch headers at all
    assert (
        _read(
            "/documents",
            sec_fetch_site="cross-site",
            sec_fetch_mode="cors",
            origin="https://ui.example.org",
        )
        is None
    )


def test_open_host_check_is_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    from api.startup.config_checks import warn_on_open_host_check

    warn_on_open_host_check(make_test_settings(allowed_hosts=["*"]))
    assert "turns off DNS-rebinding protection" in caplog.text


def _guard(method: str, path: str, **headers: str) -> tuple[int, str] | None:
    settings = make_test_settings(allowed_hosts=["docs.example.com"], cors_allow_origins=[])
    return cross_site_refusal(
        method,
        {
            b"host": b"docs.example.com",
            **{key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        },
        settings,
        path,
    )


def test_a_same_site_page_cannot_make_an_export() -> None:
    image = _guard(
        "GET", "/admin/migrate/export", sec_fetch_site="same-site", sec_fetch_mode="no-cors"
    )
    assert image is not None and image[0] == 403
    # A link followed, or any other read, stays open to a sibling site.
    assert (
        _guard(
            "GET", "/admin/migrate/export", sec_fetch_site="same-site", sec_fetch_mode="navigate"
        )
        is None
    )
    assert _guard("GET", "/documents", sec_fetch_site="same-site", sec_fetch_mode="cors") is None


def test_a_change_from_another_port_of_an_allowed_host_is_refused() -> None:
    assert _guard("POST", "/documents/reindex", origin="https://docs.example.com") is None
    assert _guard("POST", "/documents/reindex", origin="http://docs.example.com") is None
    refused = _guard("POST", "/documents/reindex", origin="http://docs.example.com:9999")
    assert refused is not None and refused[0] == 403
    settings = make_test_settings(allowed_hosts=["docs.example.com:8443"])
    headers = {b"host": b"docs.example.com:8443", b"origin": b"https://docs.example.com:8443"}
    assert cross_site_refusal("POST", headers, settings, "/documents/reindex") is None

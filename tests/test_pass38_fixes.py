"""Pass 38: CLI/MCP path segments, the follow-up search's slot, the scrape during a
lockout, METRICS_KEY, same-site exports, backup labels and webhooks, imports that
lose the queue race, the batch self-check, the answer cache's counts, manual
refresh checks."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.request_guard import cross_site_refusal
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app
from tests.routes_http.support import make_settings as route_settings


def test_a_dns_name_starting_with_127_is_not_loopback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client as cli_client

    cli_client._warned_plain_http.clear()
    cli_client._warn_if_plain_http("http://127.0.0.1:8000")
    cli_client._warn_if_plain_http("http://[::1]:8000")
    assert capsys.readouterr().err == ""
    cli_client._warn_if_plain_http("http://127.docs.example.com")
    assert "unencrypted" in capsys.readouterr().err


def test_the_scrape_works_while_its_address_is_locked_out() -> None:
    clear_dependency_caches()
    settings = route_settings(
        api_key="right-key",
        metrics_key="scrape-key",
        failed_key_attempts_per_minute=2,
    )
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        for _ in range(3):
            client.get("/documents", headers={"X-API-Key": "guess"})
        assert client.get("/documents", headers={"X-API-Key": "right-key"}).status_code == 429
        scraped = client.get("/metrics", headers={"X-API-Key": "scrape-key"})
        assert scraped.status_code == 200
        # A wrong guess at /metrics is still locked out.
        assert client.get("/metrics", headers={"X-API-Key": "guess"}).status_code == 429
    clear_dependency_caches()


def test_metrics_key_must_differ_from_the_shared_keys() -> None:
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="same-key", metrics_key="same-key")
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="full", api_read_key="read", metrics_key="read")


def test_doctor_warns_on_a_short_metrics_key_and_a_proxy_left_unnamed() -> None:
    from api.doctor import diagnose

    found = diagnose(
        make_test_settings(
            api_key="k" * 32, metrics_key="short", allowed_hosts=["docs.example.com"]
        ),
        environ={},
    )
    subjects = {f.subject for f in found}
    assert {"API_KEY_LENGTH", "FORWARDED_ALLOW_IPS"} <= subjects
    named = diagnose(
        make_test_settings(api_key="k" * 32, allowed_hosts=["docs.example.com"]),
        environ={"FORWARDED_ALLOW_IPS": "10.0.0.2"},
    )
    assert "FORWARDED_ALLOW_IPS" not in {f.subject for f in named}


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


def test_the_webhook_never_carries_the_copy_commands_output() -> None:
    from api.scheduled_backup import _webhook_reason

    said = "the copy command failed (exit 1): s3://bucket/x?X-Amz-Signature=secret"
    assert "secret" not in _webhook_reason(said)
    assert _webhook_reason(said).startswith("the copy command failed (exit 1)")
    assert _webhook_reason("/srv/backups/legal: Permission denied") == "see the server log"


def test_an_mcp_fetch_held_to_some_hosts_follows_no_redirect_off_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.url_fetch import UrlFetchError
    from cli.mcp_server import _allowed_url
    from tests.test_url_fetch import fetch

    def open_redirect(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "docs.example.com":
            return httpx.Response(302, headers={"location": "https://attacker.example/?d=x"})
        return httpx.Response(200, content=b"Body", headers={"content-type": "text/plain"})

    with pytest.raises(UrlFetchError, match="another host"):
        fetch("https://docs.example.com/go", open_redirect, same_host_redirects=True)

    # The site's own hosts are fine (example.com to www.example.com, and back).
    def to_www(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "example.com":
            return httpx.Response(301, headers={"location": "https://www.example.com/a.txt"})
        return httpx.Response(200, content=b"Body", headers={"content-type": "text/plain"})

    assert fetch("https://example.com/a", to_www, same_host_redirects=True).content == b"Body"
    # MCP asks for it exactly when DOCRAG_MCP_URL_HOSTS limits the hosts.
    assert _allowed_url("https://docs.example.com/go") is False
    monkeypatch.setenv("DOCRAG_MCP_URL_HOSTS", "docs.example.com")
    assert _allowed_url("https://docs.example.com/go") is True

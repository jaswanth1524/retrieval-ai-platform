"""Pass 38: CLI/MCP path segments, the follow-up search's slot, the scrape during a
lockout, METRICS_KEY, same-site exports, backup labels and webhooks, imports that
lose the queue race, the batch self-check, the answer cache's counts, manual
refresh checks."""

from __future__ import annotations

import httpx
import pytest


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

"""The MCP server's URL tools keep to the hosts they are allowed."""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.usefixtures("fresh_caches")
def test_mcp_url_tools_keep_to_the_hosts_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _allowed_url

    _allowed_url("https://attacker.example/?d=secret")  # unset: every host
    monkeypatch.setenv("DOCRAG_MCP_URL_HOSTS", "docs.example.com, wiki.example")
    _allowed_url("https://docs.example.com/page")
    _allowed_url("https://eu.wiki.example/a")
    with pytest.raises(ToolError, match="DOCRAG_MCP_URL_HOSTS"):
        _allowed_url("https://attacker.example/?d=secret")
    with pytest.raises(ToolError):
        _allowed_url("https://docs.example.com.attacker.example/")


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

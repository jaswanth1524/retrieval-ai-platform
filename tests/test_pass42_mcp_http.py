"""Pass 42: the MCP server over streamable HTTP (``--http``)."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from cli import mcp_server
from cli.client import DocragClient
from cli.mcp_server import build_server, http_app

TOKEN = "t" * 40
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _client() -> DocragClient:
    return DocragClient("http://127.0.0.1:1", None)


@pytest.mark.asyncio
async def test_over_http_add_file_is_never_offered() -> None:
    local = build_server(_client, allow_writes=True)
    remote = build_server(_client, allow_writes=True, local_files=False)
    assert "add_file" in {tool.name for tool in await local.list_tools()}
    names = {tool.name for tool in await remote.list_tools()}
    assert "add_file" not in names and "add_url" in names


def test_the_http_app_needs_the_token_and_a_known_host_and_origin() -> None:
    app = http_app(build_server(_client), TOKEN, 8765, ["127.0.0.1", "localhost"])
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", json=INITIALIZE, headers=HEADERS).status_code == 401
        wrong = {**HEADERS, "Authorization": "Bearer " + "x" * 40}
        assert client.post("/mcp", json=INITIALIZE, headers=wrong).status_code == 401
        good = {**HEADERS, "Authorization": f"Bearer {TOKEN}"}
        assert client.post("/mcp", json=INITIALIZE, headers=good).status_code == 200
        rebound = {**good, "Host": "attacker.example"}
        assert client.post("/mcp", json=INITIALIZE, headers=rebound).status_code == 421
        cross = {**good, "Origin": "http://attacker.example"}
        assert client.post("/mcp", json=INITIALIZE, headers=cross).status_code == 403


def test_http_mode_refuses_to_start_without_a_long_token_or_for_others_unasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_server.sys, "argv", ["docrag-mcp", "--http"])
    monkeypatch.setenv("DOCRAG_MCP_TOKEN", "short")
    with pytest.raises(SystemExit, match="DOCRAG_MCP_TOKEN"):
        mcp_server.main()
    monkeypatch.setenv("DOCRAG_MCP_TOKEN", TOKEN)
    monkeypatch.setattr(mcp_server.sys, "argv", ["docrag-mcp", "--http", "--host", "0.0.0.0"])
    with pytest.raises(SystemExit, match="--allow-remote"):
        mcp_server.main()
    monkeypatch.setattr(
        mcp_server.sys, "argv", ["docrag-mcp", "--http", "--host", "0.0.0.0", "--allow-remote"]
    )
    monkeypatch.delenv("DOCRAG_MCP_ALLOWED_HOSTS", raising=False)
    with pytest.raises(SystemExit, match="DOCRAG_MCP_ALLOWED_HOSTS"):
        mcp_server.main()

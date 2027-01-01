"""Pass 33: backend efficiency and gap fixes."""

from __future__ import annotations

from typing import Any


def test_mcp_add_file_sends_no_hidden_file_without_a_root(monkeypatch: Any, tmp_path: Any) -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    secret = tmp_path / ".docker" / "config.json"
    secret.parent.mkdir()
    secret.write_text("{}")
    dotenv = tmp_path / ".env"
    dotenv.write_text("KEY=1")
    plain = tmp_path / "notes.md"
    plain.write_text("# Notes")
    # Pass 37: without a root nothing is sent at all.
    monkeypatch.delenv("DOCRAG_MCP_FILE_ROOT", raising=False)
    with pytest.raises(ToolError, match="DOCRAG_MCP_FILE_ROOT"):
        _readable_file(str(plain))
    # Under a root (pass 36): a root of $HOME still holds ~/.docker and .env files.
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    for hidden in (secret, dotenv, tmp_path / ".docker" / ".." / ".env"):
        with pytest.raises(ToolError, match="hidden"):
            _readable_file(str(hidden))
    assert _readable_file(str(plain)) == plain.resolve()
    # A ".." on the way is not a hidden folder.
    assert _readable_file(str(tmp_path / "sub" / ".." / "notes.md")) == plain.resolve()

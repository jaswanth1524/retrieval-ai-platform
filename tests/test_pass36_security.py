"""Pass 36: security hardening (cross-site reads, parse blow-up, MCP files, CLI keys, ...)."""

from __future__ import annotations

import io
from typing import Any

import pytest


class _Client:
    def __init__(self, extensions: list[str]) -> None:
        self._extensions = extensions

    def config(self) -> dict[str, Any]:
        return {"supported_extensions": self._extensions}


def test_mcp_add_file_refuses_hidden_files_under_its_root(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    (tmp_path / ".docker").mkdir()
    secret = tmp_path / ".docker" / "config.json"
    secret.write_text("{}")
    plain = tmp_path / "notes.md"
    plain.write_text("# notes")
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    with pytest.raises(ToolError, match="hidden"):
        _readable_file(str(secret))
    assert _readable_file(str(plain)) == plain.resolve()


def test_mcp_add_file_refuses_client_settings_and_files_holding_the_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file, _refuse_key_inside, _refuse_unsupported

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required
    folder = tmp_path / "Application Support" / "Claude"
    folder.mkdir(parents=True)
    config = folder / "claude_desktop_config.json"
    config.write_text("{}")
    with pytest.raises(ToolError, match="settings file"):
        _readable_file(str(config))
    other = folder / "anything.json"
    other.write_text("{}")
    with pytest.raises(ToolError, match="settings file"):
        _readable_file(str(other))

    monkeypatch.setenv("DOCRAG_API_KEY", "k" * 40)
    leaked = tmp_path / "env.txt"
    leaked.write_bytes(b"x" * (1024 * 1024 - 5) + b"KEY=" + b"k" * 40)  # across a block
    with pytest.raises(ToolError, match="contains this server's API key"):
        _refuse_key_inside(leaked)
    notes = tmp_path / "notes.md"
    notes.write_text("no key here")
    _refuse_key_inside(notes)

    # A server that lists no types is no reason to send anything.
    with pytest.raises(ToolError, match="isn't a type"):
        _refuse_unsupported(notes, _Client([]))  # type: ignore[arg-type]


def test_a_profiles_key_never_goes_to_another_server(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text('[profiles.prod]\nurl = "http://prod:8000"\nkey_env = "PROD_KEY"\n')
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("PROD_KEY", "prod-key")
    monkeypatch.delenv("DOCRAG_API_KEY", raising=False)
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Made:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Made)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "prod", "--url", "http://other:8000", "access"]) == 0
    assert cli_main.main(["--profile", "prod", "--url", "HTTP://PROD:8000/", "access"]) == 0
    monkeypatch.setenv("DOCRAG_URL", "http://elsewhere:8000")
    assert cli_main.main(["--profile", "prod", "access"]) == 0
    assert made == [
        ("http://other:8000", ""),
        ("HTTP://PROD:8000/", "prod-key"),
        (None, ""),
    ]


def test_a_key_from_stdin_leaves_the_rest_of_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse

    from cli.__main__ import _flag_key

    stdin = io.StringIO("the-key\nWhat is covered?\n")
    monkeypatch.setattr("sys.stdin", stdin)
    assert _flag_key(argparse.Namespace(api_key_file="-", api_key=None)) == "the-key"
    assert stdin.read() == "What is covered?\n"

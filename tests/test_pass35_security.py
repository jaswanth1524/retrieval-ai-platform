"""Pass 35: security hardening (cross-site guard, ...)."""

from __future__ import annotations

from typing import Any

import pytest


def test_mcp_add_file_refuses_a_type_the_server_does_not_index(tmp_path: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _refuse_unsupported

    class _Client:
        def config(self) -> dict[str, Any]:
            return {"supported_extensions": [".md", ".txt"]}

    secret = tmp_path / "id_ed25519"
    secret.write_text("key")
    with pytest.raises(ToolError, match="isn't a type the server indexes"):
        _refuse_unsupported(secret, _Client())  # type: ignore[arg-type]
    note = tmp_path / "note.MD"
    _refuse_unsupported(note, _Client())  # type: ignore[arg-type]


def test_a_named_profile_never_gets_the_environment_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text(
        '[profiles.staging]\nurl = "http://staging:8000"\nkey_env = "STAGING_KEY"\n'
        '[profiles.bare]\nurl = "http://bare:8000"\n'
    )
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.setenv("STAGING_KEY", "staging-key")
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Client:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Client)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "staging", "access"]) == 0
    assert cli_main.main(["--profile", "bare", "access"]) == 0
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n")
    assert cli_main.main(["--profile", "bare", "--api-key-file", str(key_file), "access"]) == 0
    assert made == [
        ("http://staging:8000", "staging-key"),
        ("http://bare:8000", ""),
        ("http://bare:8000", "from-file"),
    ]

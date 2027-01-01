"""Pass 34: security hardening (zip documents, MCP files, private files, backups, docs)."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest


def test_mcp_refuses_system_and_special_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required

    for system in ("/proc/self/environ", "/dev/null", "/sys/kernel/notes"):
        with pytest.raises(ToolError, match="system file"):
            _readable_file(system)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ToolError, match="not a file"):
        _readable_file(str(fifo))
    plain = tmp_path / "notes.txt"
    plain.write_text("fine")
    assert _readable_file(str(plain)) == plain.resolve()
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert _readable_file(str(empty)) == empty.resolve()


def test_mcp_refuses_a_file_that_says_it_is_empty_but_reads_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As procfs mounted outside /proc (a container's host view): st_size 0, content.
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required

    view = tmp_path / "environ"
    view.write_text("DOCRAG_API_KEY=secret")
    real_stat = Path.stat
    target = str(view.resolve())

    def pseudo_stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        found = real_stat(self, *args, **kwargs)
        if str(self) == target:
            fields = list(found)
            fields[stat.ST_SIZE] = 0
            return os.stat_result(fields)
        return found

    monkeypatch.setattr(Path, "stat", pseudo_stat)
    with pytest.raises(ToolError, match="system file"):
        _readable_file(str(view))


def test_scheduled_backup_files_are_private(tmp_path: Path) -> None:
    from api.scheduled_backup import _private_file

    target = tmp_path / "b.zip.part"
    target.write_bytes(b"old")
    target.chmod(0o644)
    with _private_file(target) as handle:
        handle.write(b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_bytes() == b"new"


def test_cli_downloads_are_private(tmp_path: Path) -> None:
    from cli.client import _owner_only

    target = tmp_path / ".bundle.part"
    with _owner_only(target, append=False) as out:
        out.write(b"a")
    with _owner_only(target, append=True) as out:
        out.write(b"b")
    assert target.read_bytes() == b"ab"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_warns_when_a_key_would_cross_the_network_unencrypted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client

    client._warned_plain_http.clear()
    client._warn_if_plain_http("http://localhost:8000")
    client._warn_if_plain_http("http://127.0.0.1:8000")
    client._warn_if_plain_http("https://docs.example.com")
    assert capsys.readouterr().err == ""
    client._warn_if_plain_http("http://docs.example.com")
    client._warn_if_plain_http("http://docs.example.com/other")
    said = capsys.readouterr().err
    assert said.count("unencrypted") == 1 and "docs.example.com" in said


def test_docs_pages_can_be_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from api.main import create_app

    monkeypatch.setenv("DOCS_ENABLED", "false")
    clear_dependency_caches()
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/openapi.json" in paths
    clear_dependency_caches()

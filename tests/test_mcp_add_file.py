"""The MCP server's add_file: which local files it sends."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient
from cli.mcp_server import build_server
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_until
from tests.test_mcp_server import error_of, text_of


@pytest.fixture
def app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(
        api_key="full-key",
        api_read_key="read-key",
        feedback_enabled=True,
        feedback_store_path=str(tmp_path / "feedback.db"),
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        headers = {"X-API-Key": "full-key"}
        body = b"Intro\nAlpha is the first letter."
        assert upload_and_wait(client, "guide.txt", body, headers=headers)["state"] == "done"
        yield client
    monkeypatch.undo()
    clear_dependency_caches()


@pytest.mark.asyncio
async def test_add_file_sends_a_local_file_and_never_replaces_unasked(
    app_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = build_server(
        lambda: DocragClient("http://testserver", "full-key", http=app_client), allow_writes=True
    )
    note = tmp_path / "docs" / "beta.md"
    note.parent.mkdir()
    note.write_text("# Beta\nBeta is the second letter.")
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    queued = text_of(await writer.call_tool("add_file", {"path": str(note)}))
    assert queued.startswith("Queued beta.md as job ")
    headers = {"X-API-Key": "full-key"}
    wait_until(
        lambda: "beta.md" in app_client.get("/documents", headers=headers).json()["filenames"]
    )

    again = await error_of(writer, "add_file", {"path": str(note)})
    assert again.startswith("'beta.md' is already indexed")
    assert (
        text_of(await writer.call_tool("add_file", {"path": str(note), "replace": True}))
    ).startswith("Queued beta.md")

    relative = await error_of(writer, "add_file", {"path": "beta.md"})
    assert "not an absolute path" in relative
    assert "is not a file" in await error_of(writer, "add_file", {"path": str(tmp_path)})
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path / "elsewhere"))
    outside = await error_of(writer, "add_file", {"path": str(note)})
    assert "outside DOCRAG_MCP_FILE_ROOT" in outside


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

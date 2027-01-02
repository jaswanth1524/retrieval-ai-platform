"""What the MCP server says at its start and when something fails."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

import pytest


def test_the_mcp_server_reports_a_client_that_cannot_be_built_as_a_tool_error() -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.client import DocragError
    from cli.mcp_server import _make_call

    def broken() -> Any:
        raise DocragError("DOCRAG_URL is not a URL")

    call = _make_call(broken)
    with pytest.raises(ToolError, match="DOCRAG_URL"):
        asyncio.run(call(lambda client, stop: "unused"))


def test_mcp_list_jobs_survives_a_job_without_a_state() -> None:
    from cli.mcp_server import build_server

    class _Client:
        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def active_jobs(self) -> list[dict[str, Any]]:
            return [{"job_id": "j1", "state": None, "filename": "a.txt"}]

        def finished_jobs(self, **_: Any) -> list[dict[str, Any]]:
            return []

    server = build_server(_Client)  # type: ignore[arg-type]
    result = asyncio.run(server.call_tool("list_jobs", {}))
    assert "j1" in str(result) and "a.txt" in str(result)


def test_the_mcp_server_reads_flags_with_an_equals_sign_and_refuses_unknown_ones(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cli import mcp_server

    served: list[tuple[str, int]] = []
    monkeypatch.setenv("DOCRAG_MCP_TOKEN", "t" * 40)
    monkeypatch.setattr(
        "uvicorn.run", lambda app, host, port, **_: served.append((host, port)), raising=True
    )
    monkeypatch.setattr(sys, "argv", ["docrag-mcp", "--http", "--port=9000"])
    mcp_server.main()
    assert served == [("127.0.0.1", 9000)]

    ran: list[str] = []
    monkeypatch.setattr(
        mcp_server, "build_server", lambda **_: SimpleNamespace(run=lambda how: ran.append(how))
    )
    for unknown in ("--allow-write", "--allow_deletes", "--htpp"):
        monkeypatch.setattr(sys, "argv", ["docrag-mcp", unknown])
        with pytest.raises(SystemExit) as stopped:
            mcp_server.main()
        assert stopped.value.code == 2
    assert ran == [] and "unrecognized arguments" in capsys.readouterr().err


def test_the_mcp_server_says_its_version() -> None:
    from api.version import app_version
    from cli.mcp_server import build_server

    assert build_server().version == app_version()

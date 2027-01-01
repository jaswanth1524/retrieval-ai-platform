"""Pass 27: a Continue that finishes a cut word, a failed Continue's trace, an
in-words auto-continue that stops, and shutdown/cleanup fixes."""

from __future__ import annotations

import asyncio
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

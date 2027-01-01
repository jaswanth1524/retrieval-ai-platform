"""Pass 25: small security fixes."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_the_mcp_server_deletes_only_with_allow_deletes() -> None:
    from cli.mcp_server import build_server

    async def names(**flags: bool) -> set[str]:
        return {tool.name for tool in await build_server(**flags).list_tools()}

    assert "delete_document" not in await names(allow_writes=True)
    assert "tag_document" in await names(allow_writes=True)
    only_delete = await names(allow_deletes=True)
    assert "delete_document" in only_delete and "add_url" not in only_delete

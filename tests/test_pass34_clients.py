"""Pass 34: CLI `access` and `shares create`; MCP access, shares, traces, recheck."""

from __future__ import annotations

import argparse
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient
from cli.document_commands import cmd_access, cmd_shares
from cli.mcp_server import build_server
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

FULL = {"X-API-Key": "full-key"}


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[TestClient, MCPServer]]:
    clear_dependency_caches()
    settings = make_settings(
        api_key="full-key",
        api_read_key="read-key",
        shares_enabled=True,
        share_store_path=str(tmp_path / "shares.db"),
    )
    app = hermetic_app(settings, QdrantClient(":memory:"))
    with TestClient(app) as test_client:
        body = b"Intro\nAlpha is the first letter of the Greek alphabet."
        assert upload_and_wait(test_client, "guide.txt", body, headers=FULL)["state"] == "done"
        yield (
            test_client,
            build_server(lambda: DocragClient("http://testserver", "read-key", http=test_client)),
        )
    clear_dependency_caches()


def text_of(result: Any) -> str:
    return "\n".join(part.text for part in result.content if getattr(part, "text", None))


def _source(test_client: TestClient) -> dict[str, Any]:
    content = test_client.get("/documents/guide.txt/content", headers=FULL).json()
    chunk = content["chunks"][0]
    return {
        "source_number": 1,
        "filename": "guide.txt",
        "chunk_id": chunk["chunk_id"],
        "page": chunk.get("page") or 1,
        "section": chunk.get("section") or "Intro",
        "text": chunk["text"],
    }


@pytest.mark.asyncio
async def test_mcp_says_what_the_key_unlocks(served: tuple[TestClient, MCPServer]) -> None:
    _, server = served
    said = text_of(await server.call_tool("access", {}))
    assert said.startswith("Access: read") and "Workspaces: all" in said


@pytest.mark.asyncio
async def test_mcp_lists_and_reads_shares(served: tuple[TestClient, MCPServer]) -> None:
    test_client, server = served
    assert text_of(await server.call_tool("list_shares", {})) == "No shared answers."
    turn = {
        "question": "What is alpha?",
        "answer": "Alpha is the first letter [1].",
        "sources": [_source(test_client)],
    }
    made = test_client.post("/shares", json={"title": "Alpha", "turns": [turn]}, headers=FULL)
    assert made.status_code == 201, made.text
    listed = text_of(await server.call_tool("list_shares", {}))
    assert made.json()["id"] in listed and "Alpha" in listed
    shown = text_of(await server.call_tool("read_share", {"share_id": made.json()["id"]}))
    assert "Q: What is alpha?" in shown and "[1] guide.txt" in shown


@pytest.mark.asyncio
async def test_mcp_lists_traces_and_rechecks_an_answer(
    served: tuple[TestClient, MCPServer],
) -> None:
    test_client, server = served
    assert "trace" in text_of(await server.call_tool("list_traces", {})).lower()
    held = text_of(
        await server.call_tool(
            "recheck_answer",
            {
                "answer": "Alpha is the first letter of the Greek alphabet [1].",
                "sources": [_source(test_client)],
            },
        )
    )
    assert "guide.txt" in held and held.endswith("Still holds.")


def _args(**values: Any) -> argparse.Namespace:
    defaults = {"json": False, "mine": False, "title": None, "question": None, "share_id": None}
    return argparse.Namespace(**{**defaults, **values})


def test_cli_access_and_share_create(served: tuple[TestClient, MCPServer], tmp_path: Path) -> None:
    test_client, _ = served
    client = DocragClient("http://testserver", "full-key", http=test_client)
    out = io.StringIO()
    assert cmd_access(client, _args(), out) == 0
    assert "access: full" in out.getvalue()

    saved = tmp_path / "answer.json"
    saved.write_text(
        json.dumps({"answer": "Alpha is first [1].", "sources": [_source(test_client)]})
    )
    out = io.StringIO()
    # No question in the file and none given.
    assert cmd_shares(client, _args(action="create", share_id=str(saved)), out) == 2
    assert (
        cmd_shares(
            client,
            _args(action="create", share_id=str(saved), question="What is alpha?"),
            out,
        )
        == 0
    )
    share_id = out.getvalue().split()[-1]
    assert client.read_share(share_id)["title"] == "What is alpha?"

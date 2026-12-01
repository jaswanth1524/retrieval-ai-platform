"""Pass 26: ``docrag shares`` and ``recheck``; MCP outline, versions and error flags."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from cli.__main__ import main
from cli.client import DocragClient
from cli.mcp_server import build_server
from tests.routes_http.support import keyed_client, upload_and_wait

KEY = {"X-API-Key": "shared"}


@pytest.fixture
def api(tmp_path: Path) -> Iterator[TestClient]:
    with keyed_client(
        "shared", shares_enabled=True, share_store_path=str(tmp_path / "shares.db")
    ) as client:
        upload_and_wait(client, "guide.txt", b"Intro\nAlpha is first.", headers=KEY)
        yield client


def _docrag(api: TestClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    client = DocragClient("http://testserver", "shared", http=api)
    code = main(list(argv), client=client, out=out)
    return code, out.getvalue()


def test_shares_are_listed_shown_and_deleted(api: TestClient) -> None:
    turn = {"question": "What is alpha?", "answer": "Alpha is first."}
    made = api.post("/shares", json={"title": "Alpha", "turns": [turn]}, headers=KEY).json()
    code, listed = _docrag(api, "shares")
    assert code == 0 and made["id"] in listed and "Alpha" in listed
    code, shown = _docrag(api, "shares", "show", made["id"])
    assert code == 0 and "What is alpha?" in shown and "Alpha is first." in shown
    code, _ = _docrag(api, "shares", "delete", made["id"])
    assert code == 0
    code, empty = _docrag(api, "shares")
    assert made["id"] not in empty


def test_recheck_says_whether_a_saved_answer_still_holds(api: TestClient, tmp_path: Path) -> None:
    chunk = api.get("/documents/guide.txt/content", headers=KEY).json()["chunks"][0]
    source = {"source_number": 1, "filename": "guide.txt", "chunk_id": chunk["chunk_id"]}
    saved = tmp_path / "answer.json"
    saved.write_text(json.dumps({"answer": f"{chunk['text']} [1].", "sources": [source]}))
    code, said = _docrag(api, "recheck", str(saved))
    assert code == 0, said
    assert "still holds" in said and "unchanged" in said
    api.delete("/documents/guide.txt", headers=KEY)
    code, said = _docrag(api, "recheck", str(saved))
    assert code == 1 and "deleted" in said
    saved.write_text("not json")
    code, _ = _docrag(api, "recheck", str(saved))
    assert code == 2


@pytest.mark.asyncio
async def test_mcp_offers_outline_and_versions_and_flags_errors(api: TestClient) -> None:
    server = build_server(lambda: DocragClient("http://testserver", "shared", http=api))

    def text_of(result: Any) -> str:
        return "\n".join(part.text for part in result.content if getattr(part, "text", None))

    outline = text_of(await server.call_tool("document_outline", {"filename": "guide.txt"}))
    assert "Intro" in outline and "p.1" in outline
    # A failure is raised, which the protocol reports with isError, not as an answer.
    with pytest.raises(ToolError, match=r"DocRAG error \(404\)"):
        await server.call_tool("document_outline", {"filename": "missing.txt"})
    with pytest.raises(ToolError, match=r"DocRAG error \(409\)"):
        await server.call_tool("document_versions", {"filename": "guide.txt"})
    with pytest.raises(ToolError, match="not a workspace name"):
        await server.call_tool("list_documents", {"workspace": "No Such!"})

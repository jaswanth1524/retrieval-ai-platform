"""Shares, traces, ratings and re-checks over the CLI and MCP."""

from __future__ import annotations

import argparse
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.__main__ import main
from cli.client import DocragClient, StreamResult
from cli.document_commands import cmd_access, cmd_shares
from cli.mcp_server import UNTRUSTED_NOTE, build_server, format_answer, format_trace
from tests.routes_http.support import hermetic_app, keyed_client, make_settings, upload_and_wait
from tests.test_mcp_server import error_of, text_of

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


def test_an_answer_names_its_trace_and_what_to_do_with_it() -> None:
    cut = format_answer(StreamResult({"answer": "x", "trace_id": "t1", "truncated": True}, []))
    assert "Trace: t1 (continue_answer gets the rest)." in cut
    whole = format_answer(StreamResult({"answer": "x", "trace_id": "t2"}, ["More?"]))
    assert "Trace: t2 (explain_answer shows how it was found)." in whole
    assert whole.endswith("Suggested follow-ups: More?")
    assert "Trace:" not in format_answer(StreamResult({"answer": "x"}, []))


def test_a_trace_is_explained_passage_by_passage() -> None:
    text = format_trace(
        {
            "question": "alpha?",
            "condensed_question": "what is alpha",
            "answer_status": "answered",
            "config": {"llm_provider": "ollama", "llm_model": "qwen", "rerank_min_score": 0.15},
            "candidates": [
                {
                    "filename": "a.txt",
                    "page": 1,
                    "chunk_id": "c1",
                    "rerank_score": 0.9,
                    "cited": True,
                    "source_number": 1,
                },
                {
                    "filename": "b.txt",
                    "page": 2,
                    "chunk_id": "c2",
                    "rerank_score": 0.01,
                    "drop_reason": "below_min_score",
                },
            ],
            "timings": {"total_ms": 1500},
        }
    )
    assert "Searched as: what is alpha" in text and "Model: ollama qwen" in text
    assert "a.txt p.1 (chunk c1, score 0.90): cited [1]" in text
    assert "b.txt p.2 (chunk c2, score 0.01): dropped: below_min_score" in text
    assert text.endswith("Took 1.5 s.")


@pytest.mark.asyncio
async def test_explain_and_rate_an_answer_by_its_trace(app_client: TestClient) -> None:
    reader = build_server(lambda: DocragClient("http://testserver", "read-key", http=app_client))
    answer = text_of(await reader.call_tool("ask", {"question": "What is alpha?"}))
    trace_id = answer.split("Trace: ")[1].split(" ")[0]
    explained = text_of(await reader.call_tool("explain_answer", {"trace_id": trace_id}))
    assert explained.startswith("Question: What is alpha?") and "guide.txt" in explained
    missing = await error_of(reader, "explain_answer", {"trace_id": "nope"})
    assert missing.startswith("DocRAG error (404)")

    writer = build_server(
        lambda: DocragClient("http://testserver", "full-key", http=app_client), allow_writes=True
    )
    rated = text_of(await writer.call_tool("rate_answer", {"trace_id": trace_id, "rating": "down"}))
    assert rated == f"Recorded a thumbs down for {trace_id}."
    stored = app_client.get("/feedback", headers={"X-API-Key": "full-key"}).json()["feedback"]
    assert stored[0]["rating"] == "down" and stored[0]["question"] == "What is alpha?"
    assert stored[0]["trace_id"] == trace_id


@pytest.mark.asyncio
async def test_continue_answer_reports_an_answer_that_was_not_cut_off(
    app_client: TestClient,
) -> None:
    reader = build_server(lambda: DocragClient("http://testserver", "read-key", http=app_client))
    answer = text_of(await reader.call_tool("ask", {"question": "What is alpha?"}))
    trace_id = answer.split("Trace: ")[1].split(" ")[0]
    refused = await error_of(reader, "continue_answer", {"trace_id": trace_id})
    assert refused.startswith("DocRAG error (409)")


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


def _text_of(result: Any) -> str:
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
    said = _text_of(await server.call_tool("access", {}))
    assert said.startswith("Access: read") and "Workspaces: all" in said


@pytest.mark.asyncio
async def test_mcp_lists_and_reads_shares(served: tuple[TestClient, MCPServer]) -> None:
    test_client, server = served
    assert _text_of(await server.call_tool("list_shares", {})) == "No shared answers."
    turn = {
        "question": "What is alpha?",
        "answer": "Alpha is the first letter [1].",
        "sources": [_source(test_client)],
    }
    made = test_client.post("/shares", json={"title": "Alpha", "turns": [turn]}, headers=FULL)
    assert made.status_code == 201, made.text
    listed = _text_of(await server.call_tool("list_shares", {}))
    assert made.json()["id"] in listed and "Alpha" in listed
    shown = _text_of(await server.call_tool("read_share", {"share_id": made.json()["id"]}))
    assert "Q: What is alpha?" in shown and "[1] guide.txt" in shown


@pytest.mark.asyncio
async def test_mcp_lists_traces_and_rechecks_an_answer(
    served: tuple[TestClient, MCPServer],
) -> None:
    test_client, server = served
    assert "trace" in _text_of(await server.call_tool("list_traces", {})).lower()
    held = _text_of(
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


def _mcp(answers: dict[str, Any], sent: list[Any] | None = None, writes: bool = False) -> Any:
    """An MCP server whose DocRAG answers ``answers`` (path -> JSON)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if sent is not None and request.content:
            sent.append(json.loads(request.content))
        return httpx.Response(200, json=answers.get(request.url.path, {}))

    return build_server(
        lambda: DocragClient("http://x", "", transport=httpx.MockTransport(handler)),
        allow_writes=writes,
    )


@pytest.mark.asyncio
async def test_mcp_index_status_names_the_sitemap_pages_that_failed() -> None:
    def imported(name: str, failed: int, finished: float | None = 2.0) -> dict[str, Any]:
        return {
            "url": f"https://e.com/{name}.xml",
            "state": "done" if finished else "running",
            "queued": 1,
            "failed": failed,
            "total": 1 + failed,
            "finished_at": finished,
            "problems": [f"https://e.com/{name}/{n}: gone" for n in range(failed)],
        }

    runs = [imported("now", 0, None), imported("fine", 0)]
    runs += [imported(f"bad{n}", 1) for n in range(5)]
    server = _mcp({"/documents/sitemap-imports": {"imports": runs}})
    status = text_of(await server.call_tool("index_status", {}))
    assert "Sitemap import 'https://e.com/now.xml': running" in status
    assert "  https://e.com/bad0/0: gone" in status and "1 left out of 2" in status
    assert "fine.xml" not in status and "bad2.xml" in status and "bad3.xml" not in status


@pytest.mark.asyncio
async def test_mcp_marks_a_rechecks_quotes_as_data_and_names_its_own_tools() -> None:
    held = {"sources": [], "sentences": [], "still_holds": True}
    server = _mcp({"/questions/recheck": held})
    source = {"source_number": 1, "filename": "a.md", "chunk_id": "c"}
    checked = await server.call_tool("recheck_answer", {"answer": "x", "sources": [source]})
    assert text_of(checked).startswith(UNTRUSTED_NOTE)

    for status in ("insufficient_context", "empty_scope"):
        shown = format_answer(StreamResult({"answer": "No.", "answer_status": status}, []))
        assert "docrag" not in shown and "--file" not in shown


@pytest.mark.asyncio
async def test_mcp_shares_an_answer_as_cut_off_and_asked_when_it_was() -> None:
    trace = {"question": "q", "answer": "Half an", "truncated": True, "created_at": 12.5}
    sent: list[Any] = []
    server = _mcp({"/traces/t1": trace, "/shares": {"id": "s"}}, sent, writes=True)
    await server.call_tool("create_share", {"trace_id": "t1"})
    turn = sent[-1]["turns"][0]
    assert turn["truncated"] is True and turn["asked_at"] == 12.5

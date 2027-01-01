"""Pass 28: MCP tools to continue, explain and rate an answer and to send a local file,
and notifications for a failed indexing job and a finished batch."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient, StreamResult
from cli.mcp_server import build_server, format_answer, format_trace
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

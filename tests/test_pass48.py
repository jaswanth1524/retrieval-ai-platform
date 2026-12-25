"""Pass 48: what a hunt after the compute changes found (each test fails on the code before)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import llm
from api.dependencies import clear_dependency_caches
from api.documents import parse_document_bytes
from api.prompting import context_window_tokens
from api.summarize import NOTHING_RELEVANT, SummaryRequest
from cli.client import DocragClient
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_cli import run
from tests.test_summarize import NotesRecorder, _long_document, _summarizer
from tests.test_summarize import _settings as make_summary_settings


@pytest.mark.parametrize(
    ("held", "window"),
    [(8_192, 8_192), (16_384, 16_384), (32_768, 16_384), (None, 16_384)],
)
def test_prompts_are_fitted_to_the_window_the_model_really_got(
    monkeypatch: pytest.MonkeyPatch, held: int | None, window: int
) -> None:
    # Asked for more than a model reads, Ollama gives less and says nothing (40,000 asked
    # of qwen2.5 gave 32,768): the prompt lost its front, the grounding rules.
    monkeypatch.setattr(llm, "loaded_ollama_model", lambda _: (held, 1) if held else None)
    settings = make_test_settings(llm_provider="ollama", llm_model="llama3", ollama_num_ctx=16_384)
    llm.remember_ollama_window(settings)
    assert context_window_tokens(settings) == window
    other = make_test_settings(llm_provider="ollama", llm_model="qwen2.5", ollama_num_ctx=16_384)
    assert context_window_tokens(other) == 16_384  # one model's limit is not another's
    lower = settings.model_copy(update={"ollama_num_ctx": 4_096})
    assert context_window_tokens(lower) == 4_096


def test_a_window_left_to_ollama_is_not_asked_about(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_: Any) -> None:
        pytest.fail("Ollama was asked")

    monkeypatch.setattr(llm, "loaded_ollama_model", never)
    settings = make_test_settings(llm_provider="ollama", ollama_num_ctx=0)
    llm.remember_ollama_window(settings)
    assert context_window_tokens(settings) == 0


def test_cells_merged_both_ways_do_not_grow_the_table_without_end() -> None:
    row = "<tr>" + "<td colspan=64 rowspan=64>x</td>" * 20 + "</tr>"
    sections = parse_document_bytes("a.html", f"<table>{row * 60}</table>".encode())
    # 466,000 characters without a limit on what is carried down, and 49 million for 3,000
    # rows; about 25,000 with it.
    assert sum(len(s.text) for s in sections) < 100_000


@pytest.mark.parametrize("flags", [(), ("--delete",)])
def test_a_file_renamed_by_case_only_keeps_syncing_where_originals_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    # The server refuses "report.txt" beside "Report.txt" there: every sync failed, and
    # the file's changes never arrived.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "Report.txt").write_text("Intro\nthe report")
    app = hermetic_app(
        make_settings(raw_document_dir=str(tmp_path / "raw")), QdrantClient(":memory:")
    )
    with TestClient(app) as http:
        server = DocragClient("http://testserver", None, http=http, sleep=lambda _: None)
        assert server.config()["raw_documents_enabled"] is True
        assert run(server, "sync", str(folder), *flags)[0] == 0
        (folder / "Report.txt").rename(folder / "report.txt")
        assert run(server, "sync", str(folder), *flags)[0] == 0
        (folder / "report.txt").write_text("Intro\nthe report, changed")
        assert run(server, "sync", str(folder), *flags)[0] == 0
        listing = server.documents()
        assert listing["filenames"] == ["Report.txt"]
        assert listing["byte_sizes"]["Report.txt"] == len("Intro\nthe report, changed")
    clear_dependency_caches()


def test_the_mcp_server_says_its_version() -> None:
    from api.version import app_version
    from cli.mcp_server import build_server

    assert build_server().version == app_version()


def test_a_focus_is_asked_about_by_name_in_every_part() -> None:
    # "Bears on the task" with an offer to reply NOTHING RELEVANT: llama3.1:8b took it for
    # a lease's deposit, which the lease states, and the summary was a refusal.
    settings = make_summary_settings(llm_provider="ollama", summary_batch_chars=3000)
    generator = NotesRecorder()
    request = SummaryRequest(
        mode="summarize", filenames=("long.txt",), instruction="the deposit\nand the rent"
    )
    list(_summarizer(_long_document(3), generator, settings).summarize_stream(request))
    assert len(generator.notes_prompts) > 1
    for prompt in generator.notes_prompts:
        assert "what these excerpts say about: the deposit and the rent\n" in prompt
        assert f"Only if no excerpt mentions it at all, reply exactly: {NOTHING_RELEVANT}" in prompt

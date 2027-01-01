"""Answers written as Markdown, and the chat's history file."""

from __future__ import annotations

import argparse
import csv
import io
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.prompting import clip_text
from cli import __main__ as cli_main
from cli.client import DocragClient, StreamResult
from cli.document_commands import cmd_extract
from tests.routes_http.support import hermetic_app, make_settings


@pytest.fixture
def client() -> Iterator[DocragClient]:
    clear_dependency_caches()
    app = hermetic_app(make_settings(), QdrantClient(":memory:"))
    with TestClient(app) as test_client:
        docrag = DocragClient("http://testserver", "", http=test_client, sleep=lambda _: None)
        yield docrag
        docrag.close()
    clear_dependency_caches()


def run(client: DocragClient | None, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main.main(list(argv), client=client, out=out), out.getvalue()


def test_ask_writes_markdown_with_footnoted_sources(client: DocragClient, tmp_path: Path) -> None:
    (tmp_path / "guide.txt").write_text("Intro\nAlpha is the first letter.")
    assert run(client, "ingest", str(tmp_path / "guide.txt"))[0] == 0

    code, out = run(client, "ask", "alpha", "--format", "markdown", "--quiet")

    assert code == 0, out
    assert out.startswith("Alpha is documented [^1].")
    assert "[^1]: guide.txt, p.1 · Intro" in out


def test_answer_markdown_quotes_each_source() -> None:
    result = StreamResult(
        done={
            "answer": "Leave is 20 days [1][2].",
            "sources": [
                {
                    "source_number": 1,
                    "filename": "a.pdf",
                    "page": 2,
                    "page_end": 3,
                    "section": "Leave",
                    "spans": [{"quote": "twenty  days"}],
                },
                {"source_number": 2, "filename": "b.md", "page": 1, "section": ""},
            ],
        },
        followups=[],
    )
    text = cli_main.answer_markdown(result)
    assert text.splitlines()[0] == "Leave is 20 days [^1][^2]."
    assert "[^1]: a.pdf, p.2-3 · Leave — “twenty days”" in text
    assert "[^2]: b.md, p.1 · -" in text


def test_chat_history_is_kept_between_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("readline")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    save = cli_main._start_line_editing()  # noqa: SLF001
    assert save is not None
    import readline

    readline.add_history("leave-days?")
    save()
    # libedit (macOS) escapes some characters in the file; the question is still there.
    assert "leave-days?" in (tmp_path / "docrag" / "history").read_text()


def test_a_long_chinese_answer_is_not_cut_to_its_first_line() -> None:
    text = "年假如下：\n" + "员工每年有二十八天假期。" * 400
    assert len(clip_text(text, 1500)) == 1501
    assert clip_text("alpha beta gamma delta", 14) == "alpha beta…"


def test_a_spreadsheet_never_runs_what_a_document_said() -> None:
    """The UI's export did this already; ``docrag extract`` wrote the formula as it was."""

    rows = [
        {
            "filename": "a.md",
            "values": [
                {"field": "Name", "value": '=HYPERLINK("http://x")', "status": "found"},
                {"field": "Change", "value": "-5.5%", "status": "found"},
            ],
        }
    ]
    job = {"fields": ["Name", "Change"], "rows": rows, "state": "done"}
    with patch("cli.document_commands.follow_extraction", return_value=job):
        out = io.StringIO()
        client = SimpleNamespace(start_extraction=lambda *_: {"extraction_id": "1"})
        args = argparse.Namespace(field=["Name", "Change"], doc=["a.md"], poll=0, format="csv")
        assert cmd_extract(client, args, out) == 0  # type: ignore[arg-type]
    written = list(csv.reader(io.StringIO(out.getvalue())))[1]
    assert written[:3] == ["a.md", '\'=HYPERLINK("http://x")', "-5.5%"]

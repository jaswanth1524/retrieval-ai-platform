"""What the CLI prints, as text and as ``--json``."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import cli.completion
from api.dependencies import clear_dependency_caches
from cli.__main__ import COMMANDS
from cli.client import DocragClient
from cli.mcp_server import build_server
from tests.helpers.cli import run_cli, scripted_client
from tests.routes_http.support import hermetic_app, make_settings


def test_the_cli_shows_a_documents_control_characters_instead_of_running_them() -> None:
    from cli.common import terminal_safe

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    screen = Terminal()
    terminal_safe(screen).write("see \x1b]52;c;ZXZpbA==\x07 here\n\tok")
    assert screen.getvalue() == "see �]52;c;ZXZpbA==� here\n\tok"
    piped = io.StringIO()
    assert terminal_safe(piped) is piped  # JSON and files keep the server's text


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DocragClient]:
    """The real routes, in process."""

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    app = hermetic_app(make_settings(api_key="full-key"), QdrantClient(":memory:"))
    with TestClient(app) as http:
        yield DocragClient("http://testserver", "full-key", http=http, sleep=lambda _: None)
    clear_dependency_caches()


def test_a_restore_that_left_documents_out_fails_and_names_them() -> None:
    report = {
        "jobs": [{"job_id": "j"}],
        "skipped": [],
        "deferred": ["b.md", "c.md"],
        "missing_originals": ["old.pdf"],
        "rejected": [],
    }
    client = scripted_client(lambda _: httpx.Response(200, json=report))
    code, out = run_cli(client, "backup", "restore", "b.zip")
    assert code == 1
    assert "no original kept: old.pdf" in out and "deferred: b.md" in out
    code, out = run_cli(client, "backup", "restore", "b.zip", "--json")
    assert code == 1 and json.loads(out) == report


def test_a_restore_that_only_lacks_an_original_is_no_failure() -> None:
    # As `docrag import` and the server's own background restore count it.
    report = {"jobs": [], "skipped": ["a.md"], "deferred": [], "missing_originals": ["old.pdf"]}
    client = scripted_client(lambda _: httpx.Response(200, json=report))
    assert run_cli(client, "backup", "restore", "b.zip")[0] == 0


def test_extract_json_writes_json() -> None:
    job = {"extraction_id": "x", "state": "done", "fields": ["v"], "rows": []}
    client = scripted_client(lambda _: httpx.Response(200, json=job))
    code, out = run_cli(client, "extract", "--field", "v", "--doc", "a.md", "--json")
    assert code == 0 and json.loads(out) == job


def test_check_repair_json_is_the_report_alone(capsys: pytest.CaptureFixture[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            repaired = {
                "originals_deleted": ["x.pdf"],
                "versions_deleted": ["y.pdf"],
                "reindex_jobs": [{"filename": "z.pdf"}],
                "left": ["w.pdf"],
            }
            return httpx.Response(200, json=repaired)
        return httpx.Response(200, json={"documents": 1, "problems": 0})

    code, out = run_cli(scripted_client(handler), "check", "--repair", "originals", "--json")
    assert code == 0 and json.loads(out) == {"documents": 1, "problems": 0}
    said = capsys.readouterr().err
    assert all(name in said for name in ("x.pdf", "y.pdf", "z.pdf", "w.pdf"))


def test_deleting_a_share_and_rating_write_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.method == "POST":
            return httpx.Response(201, json={"id": "f1"})
        return httpx.Response(200, json={"question": "q", "answer": "a"})

    client = scripted_client(handler)
    code, out = run_cli(client, "shares", "delete", "s1", "--json")
    assert code == 0 and json.loads(out) == {"deleted": "s1"}
    code, out = run_cli(client, "feedback", "rate", "t1", "up", "--json")
    assert code == 0 and json.loads(out) == {"id": "f1"}


def test_sync_json_is_one_object(
    server: DocragClient, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "docs"
    (folder / "old").mkdir(parents=True)
    (folder / "a.txt").write_text("Intro\nalpha")
    (folder / "b.txt").write_text("Intro\nbeta")
    (folder / "old" / "a.txt").write_text("Intro\nanother alpha")

    code, out = run_cli(server, "sync", str(folder), "--json")
    first = json.loads(out)
    assert code == 0
    assert (first["sent"], first["unchanged"], first["deleted"], first["gone"]) == (2, 0, [], [])
    assert sorted(item["filename"] for item in first["indexed"]) == ["a.txt", "b.txt"]
    assert first["failed"] == [] and [item["path"] for item in first["skipped"]] == [
        str(folder / "old" / "a.txt")
    ]
    capsys.readouterr()

    (folder / "b.txt").unlink()
    (folder / "a.txt").write_text("Intro\nalpha changed")
    code, out = run_cli(server, "sync", str(folder), "--dry-run", "--delete", "--json")
    planned = json.loads(out)
    assert code == 0 and planned["dry_run"] is True
    assert planned["to_send"] == [str(folder / "a.txt")] and planned["to_delete"] == ["b.txt"]
    code, out = run_cli(server, "sync", str(folder), "--delete", "--json")
    second = json.loads(out)
    assert code == 0 and (second["sent"], second["deleted"]) == (1, ["b.txt"])
    assert "deleted b.txt" in capsys.readouterr().err

    # An empty folder looks like an unmounted share: the reason is in the object too.
    for path in (folder / "a.txt", folder / "old" / "a.txt"):
        path.unlink()
    code, out = run_cli(server, "sync", str(folder), "--delete", "--json")
    stood_down = json.loads(out)
    assert code == 1 and stood_down["deleted"] == [] and stood_down["gone"] == ["a.txt"]
    assert "nothing deleted" in stood_down["note"]


def test_sync_json_names_a_document_it_could_not_delete(
    server: DocragClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cli.client import DocragError

    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("a.txt", "b.txt"):
        (folder / name).write_text(f"Intro\n{name}")
    assert run_cli(server, "sync", str(folder))[0] == 0
    (folder / "b.txt").unlink()

    def refuse(name: str) -> None:
        raise DocragError("busy", 409)

    monkeypatch.setattr(server, "delete", refuse)
    code, out = run_cli(server, "sync", str(folder), "--delete", "--json")
    report = json.loads(out)
    assert code == 1 and report["deleted"] == []
    assert report["failed"] == [{"filename": "b.txt", "error": "delete: busy"}]


def test_every_command_a_message_suggests_exists() -> None:
    # `docrag list` was suggested just when a file name was wrong; it is `documents`.
    known = {*COMMANDS, "init", "new-key", "completion"}
    for path in Path(cli.completion.__file__).parent.glob("*.py"):
        for name in re.findall(r"`docrag ([a-z][a-z-]*)", path.read_text(encoding="utf-8")):
            assert name in known, f"{path.name}: docrag {name}"


def test_the_zsh_completion_step_is_one_zsh_reads() -> None:
    # A file in fpath needs #compdef on its first line, which this script hasn't.
    said = str(cli.completion.__doc__)
    assert "fpath" not in said
    assert """echo 'eval "$(docrag completion zsh)"' >> ~/.zshrc""" in said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trace", "model"),
    [
        ({"config": {"llm_model": "ollama_chat/qwen2.5"}}, "ollama_chat/qwen2.5"),
        ({"config": {"llm_model": "a"}, "fallback_model": "b"}, "b"),
        ({"config": None}, None),
    ],
)
async def test_a_share_names_the_model_that_answered(
    trace: dict[str, Any], model: str | None
) -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.trace.return_value = {"question": "q", "answer": "a", "candidates": [], **trace}
    client.create_share.return_value = {"id": "s1"}
    await build_server(lambda: client, allow_writes=True).call_tool(
        "create_share", {"trace_id": "t1"}
    )
    (turn,) = client.create_share.call_args.args[1]
    assert turn["model"] == model


def test_reindex_stale_names_the_documents_it_has_no_original_of(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The server lists them; "0 queued" with exit 0 read as nothing left to do."""

    report = {
        "jobs": [],
        "deferred": ["b.md"],
        "no_original": ["leave.md", "old.pdf"],
        "originals_outdated": ["rent.md"],
    }
    client = scripted_client(lambda _: httpx.Response(202, json=report))
    code, out = run_cli(client, "reindex", "--stale")
    assert code == 1
    assert "no original kept, upload again to re-index: leave.md, old.pdf" in out
    assert "older version, upload the current file again: rent.md" in out

    capsys.readouterr()
    code, out = run_cli(client, "--json", "reindex", "--stale")
    assert (code, json.loads(out)) == (1, [])
    notes = capsys.readouterr().err
    assert "leave.md, old.pdf" in notes and "1 deferred" in notes

"""Pass 46: the CLI and MCP server: a synced file whose name holds a quote, batches cut
short, exit codes, --json output, and errors that were tracebacks."""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from qdrant_client import QdrantClient

import cli.completion
import cli.question_commands as question_commands
from api.dependencies import clear_dependency_caches
from cli.__main__ import COMMANDS, main
from cli.client import DocragClient, DocragError, StreamResult
from cli.document_commands import legacy_sync_tag, sync_tag
from cli.mcp_server import UNTRUSTED_NOTE, build_server, format_answer
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_mcp_server import text_of


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DocragClient]:
    """The real routes, in process."""

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    app = hermetic_app(make_settings(api_key="full-key"), QdrantClient(":memory:"))
    with TestClient(app) as http:
        yield DocragClient("http://testserver", "full-key", http=http, sleep=lambda _: None)
    clear_dependency_caches()


def run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), client=client, out=out), out.getvalue()


def scripted(handler: Callable[[httpx.Request], httpx.Response]) -> DocragClient:
    """A client whose server is ``handler``; its waits take no time."""

    return DocragClient(
        "http://srv", None, transport=httpx.MockTransport(handler), sleep=lambda _: None
    )


# ---- names that aren't UTF-8 ---------------------------------------------------------------

BAD_NAME = "caf\udce9"  # b"caf\xe9" as Linux lists it; macOS can't hold such a file


def test_one_file_name_that_is_not_utf8_does_not_end_a_folder_upload(
    server: DocragClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.txt", "m.txt", "z.txt"):
        (tmp_path / name).write_text(f"The {name} policy gives 30 days.", encoding="utf-8")

    class Misnamed(type(tmp_path)):  # type: ignore[misc]
        """m.txt as a file whose name is not UTF-8."""

        @property
        def name(self) -> str:
            return f"{BAD_NAME}.txt" if super().name == "m.txt" else super().name

    monkeypatch.setattr(
        "cli.document_commands.ingestible",
        lambda paths, *_args, **_options: ([Misnamed(p) for p in sorted(paths[0].iterdir())], []),
    )
    code, said = run(server, "ingest", str(tmp_path))

    assert code == 1
    assert "not valid UTF-8" in said
    assert server.documents()["filenames"] == ["a.txt", "z.txt"]


@pytest.mark.parametrize("name", [f"{BAD_NAME}/q1.txt", f"{BAD_NAME}.txt"])
def test_a_stored_name_that_is_not_utf8_is_refused_in_words(tmp_path: Path, name: str) -> None:
    path = tmp_path / "q1.txt"
    path.write_text("Text.", encoding="utf-8")
    client = scripted(lambda _: pytest.fail("nothing can be sent"))
    with pytest.raises(DocragError, match="not valid UTF-8"):
        client.upload(path, name=name)


def test_a_synced_folder_whose_name_is_not_utf8_has_a_tag_that_can_be_sent() -> None:
    tag = sync_tag(Path("/data") / BAD_NAME)
    assert tag.encode("utf-8")
    assert tag != sync_tag(Path("/data/caf\udce8"))
    assert legacy_sync_tag(Path("/data") / BAD_NAME).encode("utf-8")


# ---- names with a quote, zips with folders ----------------------------------------------


def test_sync_delete_keeps_a_file_whose_name_holds_a_quote(
    server: DocragClient, tmp_path: Path
) -> None:
    # httpx percent-encodes a quote in a multipart file name: stored as %22final%22, the
    # next run saw it as gone and deleted it (exit 0).
    folder = tmp_path / "docs"
    folder.mkdir()
    name = 'Q3 "final".md'
    (folder / name).write_text("# Q3\n\nFinal figures.")
    code, _ = run(server, "sync", str(folder), "--delete")
    assert code == 0
    assert server.documents()["filenames"] == [name]
    code, out = run(server, "sync", str(folder), "--delete")
    assert code == 0 and "sync: 0 sent, 1 unchanged, 0 deleted" in out
    assert server.documents()["filenames"] == [name]
    code, out = run(server, "ingest", str(folder), "--skip-unchanged")
    assert code == 0 and "0 indexed, 0 failed, 1 skipped" in out


def test_a_zip_keeps_its_folders_with_keep_paths(server: DocragClient, tmp_path: Path) -> None:
    archive = tmp_path / "docs.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("2023/plan.md", "# Plan\n\nThe plan for 2023.")
        zipped.writestr("2024/plan.md", "# Plan\n\nThe plan for 2024.")
    code, out = run(server, "ingest", str(archive), "--keep-paths")
    assert code == 0, out
    assert sorted(server.documents()["filenames"]) == ["2023/plan.md", "2024/plan.md"]


def test_a_zip_without_keep_paths_still_uses_base_names(
    server: DocragClient, tmp_path: Path
) -> None:
    archive = tmp_path / "docs.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("2023/plan.md", "# Plan\n\nThe plan for 2023.")
    assert run(server, "ingest", str(archive))[0] == 0
    assert server.documents()["filenames"] == ["plan.md"]


# ---- add-url ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["https://e.com/p.html", "--dry-run"],
        ["https://e.com/z.zip", "--archive", "--dry-run"],
        ["https://e.com/z.zip", "--archive", "--folder", "x"],
        ["https://e.com/z.zip", "--archive", "--name", "x.txt"],
    ],
)
def test_add_url_refuses_options_it_would_ignore(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={"job_id": "j", "state": "done", "import_id": "i"})

    code, _ = run(scripted(handler), "add-url", *argv, "--timeout", "1")
    assert code == 2 and sent == []
    assert "error: --" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ({"state": "running", "finished_at": None, "failed": 0}, 1),
        ({"state": "cancelled", "finished_at": 1.0, "failed": 0}, 1),
        ({"state": "done", "finished_at": 1.0, "failed": 1}, 1),
        ({"state": "done", "finished_at": 1.0, "failed": 0}, 0),
    ],
)
@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_a_sitemap_wait_succeeds_only_when_every_page_was_fetched(
    status: dict[str, Any], code: int, extra: list[str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"import_id": "i1", "urls": []})
        return httpx.Response(200, json={"queued": 1, "total": 50, **status})

    argv = ["add-url", "https://e.com/s.xml", "--sitemap", "--wait", "--timeout", "0.001"]
    assert run(scripted(handler), *argv, *extra)[0] == code


# ---- ask --questions ----------------------------------------------------------------------


def _answer(question: str, **fields: Any) -> dict[str, Any]:
    source = {"source_number": 1, "filename": "a.md", "page": 1, "section": "S", "chunk_id": "c"}
    answer = {"answer": f"About {question} [1].", "answer_status": "answered", "sources": [source]}
    return {"question": question, "answer": {**answer, **fields}, "error": None}


def _questions(tmp_path: Path, count: int) -> str:
    path = tmp_path / "questions.txt"
    path.write_text("".join(f"q{n}?\n" for n in range(1, count + 1)), encoding="utf-8")
    return str(path)


def test_a_batch_turned_away_is_tried_again(tmp_path: Path) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        if posts == 2:
            return httpx.Response(429, json={"detail": "busy"}, headers={"Retry-After": "23"})
        asked = json.loads(request.content)["questions"]
        return httpx.Response(200, json={"answers": [_answer(q) for q in asked]})

    code, out = run(scripted(handler), "ask", "--questions", _questions(tmp_path, 25), "--json")
    assert code == 0 and posts == 3
    assert [item["question"] for item in json.loads(out)] == [f"q{n}?" for n in range(1, 26)]


def test_a_later_batch_that_fails_keeps_the_answers_so_far(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        if posts == 2:
            return httpx.Response(500, json={"detail": "it broke"})
        asked = json.loads(request.content)["questions"]
        return httpx.Response(200, json={"answers": [_answer(q) for q in asked]})

    code, out = run(scripted(handler), "ask", "--questions", _questions(tmp_path, 45), "--json")
    answers = json.loads(out)
    assert code == 1 and posts == 2  # the third part isn't sent after a failure
    assert len(answers) == 45 and all(item["answer"] for item in answers[:20])
    assert all(item["error"] == "not asked (it broke)" for item in answers[20:])
    assert "it broke" in capsys.readouterr().err


def test_a_first_batch_that_fails_is_the_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = scripted(lambda _: httpx.Response(401, json={"detail": "wrong key"}))
    code, out = run(client, "ask", "--questions", _questions(tmp_path, 25), "--json")
    assert (code, out) == (1, "") and "error (401): wrong key" in capsys.readouterr().err


class _BatchServer:
    """``POST /questions/batch/jobs`` and its polls, which answer from ``polls``: a status
    code, or how many of the batch's questions are answered (all of them: done)."""

    def __init__(self, polls: list[int], starts: list[int] | None = None) -> None:
        self.polls = polls
        self.starts = starts or []
        self.batches: list[list[str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"features": ["batch_jobs"]})
        if request.method == "POST":
            status = self.starts.pop(0) if self.starts else 202
            if status != 202:
                return httpx.Response(status, json={"detail": "refused"})
            self.batches.append(json.loads(request.content)["questions"])
            return httpx.Response(202, json={"batch_id": f"b{len(self.batches)}"})
        poll = self.polls.pop(0) if self.polls else 20
        if poll >= 400:
            return httpx.Response(poll, json={"detail": "bad gateway"})
        asked = self.batches[-1] if self.batches else ["q1?"]
        done = asked[:poll]
        return httpx.Response(
            200,
            json={
                "state": "done" if len(done) == len(asked) else "running",
                "done": len(done),
                "total": len(asked),
                "answers": [_answer(q) for q in done],
            },
        )


@pytest.fixture
def no_poll_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(question_commands, "BATCH_POLL_SECONDS", 0.0)


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_survives_a_dropped_poll(tmp_path: Path) -> None:
    client = scripted(_BatchServer([1, 502, 502, 20]))
    argv = ["ask", "--questions", _questions(tmp_path, 3), "--background", "--json"]
    code, out = run(client, *argv)
    assert code == 0 and len(json.loads(out)) == 3


@pytest.mark.usefixtures("no_poll_wait")
def test_reading_a_batch_again_survives_a_dropped_poll() -> None:
    # The read after the last poll was a second, unprotected one.
    code, out = run(scripted(_BatchServer([20, 502])), "ask", "--batch", "b1", "--json")
    assert code == 0 and len(json.loads(out)) == 1


@pytest.mark.usefixtures("no_poll_wait")
def test_a_batch_the_server_lost_part_way_keeps_what_was_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    batches = _BatchServer([1, 404])  # a restart: background batches aren't stored
    batches.batches.append(["q1?", "q2?"])
    code, out = run(scripted(batches), "ask", "--batch", "b1", "--json")
    first, second = json.loads(out)
    assert code == 1 and first["answer"] and second["error"].startswith("not read (")
    # Reading it again would find nothing: not suggested.
    said = capsys.readouterr().err
    assert "error (404)" in said and "docrag ask --batch" not in said


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_that_cant_be_read_says_how_to_read_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batches = _BatchServer([20, 2, 502, 502, 502])
    argv = ["ask", "--questions", _questions(tmp_path, 45), "--background", "--json", "--quiet"]
    code, out = run(scripted(batches), *argv)
    answers = json.loads(out)
    assert code == 1 and len(batches.batches) == 2
    assert all(item["answer"] for item in answers[:22])  # the 2 read before it dropped too
    # Asked, and going on on the server: not "not asked".
    assert all(item["error"].startswith("not read (") for item in answers[22:40])
    assert [item["error"] for item in answers[40:]] == ["not asked (batch b2 couldn't be read)"] * 5
    assert "docrag ask --batch b2" in capsys.readouterr().err


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_refused_keeps_the_answers_so_far(tmp_path: Path) -> None:
    batches = _BatchServer([], starts=[202, 409])
    argv = ["ask", "--questions", _questions(tmp_path, 25), "--background", "--json"]
    code, out = run(scripted(batches), *argv)
    answers = json.loads(out)
    assert code == 1 and all(item["answer"] for item in answers[:20])
    assert [item["error"] for item in answers[20:]] == ["not asked (refused)"] * 5


def test_ctrl_c_ends_a_batch_with_130_though_its_cancel_fails(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"features": ["batch_jobs"]})
        if request.url.path.endswith("/jobs"):
            return httpx.Response(202, json={"batch_id": "b1"})
        if request.url.path.endswith("/cancel"):
            raise httpx.ConnectError("refused")
        raise KeyboardInterrupt

    argv = ["ask", "--questions", _questions(tmp_path, 1), "--background"]
    assert run(scripted(handler), *argv)[0] == 130


def _answering(*answers: dict[str, Any]) -> DocragClient:
    return scripted(lambda _: httpx.Response(200, json={"answers": list(answers)}))


def test_a_question_file_is_written_as_markdown(tmp_path: Path) -> None:
    failed = {"question": "q3?", "answer": None, "error": "the model failed"}
    client = _answering(_answer("q1?"), _answer("q2?", truncated=True), failed)
    argv = ["ask", "--questions", _questions(tmp_path, 3), "--format", "markdown"]
    code, out = run(client, *argv)
    assert code == 1  # q3 failed
    lines = out.splitlines()
    assert "## 1. q1?" in lines and "## 2. q2?" in lines and "## 3. q3?" in lines
    # Footnotes belong to the whole document: each question's have labels of their own.
    assert "About q1? [^1-1]." in lines and "About q2? [^2-1]." in lines
    labels = [line.split("]:")[0] for line in lines if line.startswith("[^")]
    assert labels == ["[^1-1", "[^2-1"]
    assert "> the answer was cut off at the model's output limit" in lines
    assert "> error: the model failed" in lines


def test_a_question_file_says_how_each_answer_was_grounded(tmp_path: Path) -> None:
    client = _answering(
        _answer("q1?", answer_status="uncited", sources=[]),
        _answer("q2?", weak_matches=True),
        _answer("q3?", truncated=True),
        _answer("q4?"),
    )
    code, out = run(client, "ask", "--questions", _questions(tmp_path, 4))
    assert code == 0
    first, second, third, fourth = out.strip().split("\n\n")
    assert "   (answered without citing its sources" in first
    assert "   (weak match: no passage matched" in second
    assert "   (the answer was cut off" in third
    assert "   (" not in fourth


def test_only_a_sources_number_becomes_a_footnote() -> None:
    source = {"source_number": 1, "filename": "a.md", "page": 1, "section": "Use"}
    answer = "Read `args[0]` first [1], as items[27] does [2]."
    text = question_commands.answer_markdown(
        StreamResult({"answer": answer, "sources": [source]}, [])
    )
    assert text.splitlines()[0] == "Read `args[0]` first [^1], as items[27] does [2]."


# ---- backup restore -----------------------------------------------------------------------


def test_a_restore_that_left_documents_out_fails_and_names_them() -> None:
    report = {
        "jobs": [{"job_id": "j"}],
        "skipped": [],
        "deferred": ["b.md", "c.md"],
        "missing_originals": ["old.pdf"],
        "rejected": [],
    }
    client = scripted(lambda _: httpx.Response(200, json=report))
    code, out = run(client, "backup", "restore", "b.zip")
    assert code == 1
    assert "no original kept: old.pdf" in out and "deferred: b.md" in out
    code, out = run(client, "backup", "restore", "b.zip", "--json")
    assert code == 1 and json.loads(out) == report


def test_a_restore_that_only_lacks_an_original_is_no_failure() -> None:
    # As `docrag import` and the server's own background restore count it.
    report = {"jobs": [], "skipped": ["a.md"], "deferred": [], "missing_originals": ["old.pdf"]}
    client = scripted(lambda _: httpx.Response(200, json=report))
    assert run(client, "backup", "restore", "b.zip")[0] == 0


# ---- --json: one value on stdout, notes on stderr -----------------------------------------


def test_extract_json_writes_json() -> None:
    job = {"extraction_id": "x", "state": "done", "fields": ["v"], "rows": []}
    client = scripted(lambda _: httpx.Response(200, json=job))
    code, out = run(client, "extract", "--field", "v", "--doc", "a.md", "--json")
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

    code, out = run(scripted(handler), "check", "--repair", "originals", "--json")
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

    client = scripted(handler)
    code, out = run(client, "shares", "delete", "s1", "--json")
    assert code == 0 and json.loads(out) == {"deleted": "s1"}
    code, out = run(client, "feedback", "rate", "t1", "up", "--json")
    assert code == 0 and json.loads(out) == {"id": "f1"}


def test_sync_json_is_one_object(
    server: DocragClient, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "docs"
    (folder / "old").mkdir(parents=True)
    (folder / "a.txt").write_text("Intro\nalpha")
    (folder / "b.txt").write_text("Intro\nbeta")
    (folder / "old" / "a.txt").write_text("Intro\nanother alpha")

    code, out = run(server, "sync", str(folder), "--json")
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
    code, out = run(server, "sync", str(folder), "--dry-run", "--delete", "--json")
    planned = json.loads(out)
    assert code == 0 and planned["dry_run"] is True
    assert planned["to_send"] == [str(folder / "a.txt")] and planned["to_delete"] == ["b.txt"]
    code, out = run(server, "sync", str(folder), "--delete", "--json")
    second = json.loads(out)
    assert code == 0 and (second["sent"], second["deleted"]) == (1, ["b.txt"])
    assert "deleted b.txt" in capsys.readouterr().err

    # An empty folder looks like an unmounted share: the reason is in the object too.
    for path in (folder / "a.txt", folder / "old" / "a.txt"):
        path.unlink()
    code, out = run(server, "sync", str(folder), "--delete", "--json")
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
    assert run(server, "sync", str(folder))[0] == 0
    (folder / "b.txt").unlink()

    def refuse(name: str) -> None:
        raise DocragError("busy", 409)

    monkeypatch.setattr(server, "delete", refuse)
    code, out = run(server, "sync", str(folder), "--delete", "--json")
    report = json.loads(out)
    assert code == 1 and report["deleted"] == []
    assert report["failed"] == [{"filename": "b.txt", "error": "delete: busy"}]


# ---- errors, not tracebacks ---------------------------------------------------------------


@pytest.mark.parametrize("argv", [["verify"], ["ask", "--questions"]])
def test_a_file_that_isnt_utf8_is_named(
    argv: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "latin1.txt"
    path.write_bytes("Überstunden?\n".encode("latin-1"))
    code, out = run(scripted(lambda _: httpx.Response(500)), *argv, str(path))
    assert (code, out) == (1, "")
    said = capsys.readouterr().err
    assert str(path) in said and "UTF-8" in said


def test_text_from_stdin_that_isnt_utf8_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"\xdcber\n"), encoding="utf-8"))
    code, _ = run(scripted(lambda _: httpx.Response(500)), "verify", "-")
    assert code == 1 and "UTF-8" in capsys.readouterr().err


def test_a_key_file_that_isnt_text_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "key"
    path.write_bytes(b"\xff\xfe\x00")
    code = main(["--api-key-file", str(path), "status"], out=io.StringIO())
    assert code == 2 and "--api-key-file" in capsys.readouterr().err


@pytest.mark.parametrize("url", ["http://localhost:80a0", "http://[::1"])
@pytest.mark.parametrize("key", ["", "a-key"])
def test_a_mistyped_url_is_an_error(url: str, key: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--url", url, "--api-key", key, "status"], out=io.StringIO())
    assert code == 1 and f"{url!r} is not a server URL" in capsys.readouterr().err


def test_a_mistyped_url_beside_a_profile_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Whether it is the profile's server is asked first (its key goes nowhere else).
    config = tmp_path / "docrag" / "config.toml"
    config.parent.mkdir()
    config.write_text('[profiles.work]\nurl = "https://docs.example"\n')
    config.chmod(0o600)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    code = main(["--profile", "work", "--url", "http://[::1", "status"], out=io.StringIO())
    assert code == 1 and "is not a server URL" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_a_mistyped_url_is_an_error_result_over_mcp() -> None:
    server = build_server(lambda: DocragClient("http://localhost:80a0", ""))
    with pytest.raises(ToolError, match="is not a server URL"):
        await server.call_tool("list_documents", {})


# ---- help, and a share's model ------------------------------------------------------------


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
    client = scripted(lambda _: httpx.Response(202, json=report))
    code, out = run(client, "reindex", "--stale")
    assert code == 1
    assert "no original kept, upload again to re-index: leave.md, old.pdf" in out
    assert "older version, upload the current file again: rent.md" in out

    capsys.readouterr()
    code, out = run(client, "--json", "reindex", "--stale")
    assert (code, json.loads(out)) == (1, [])
    notes = capsys.readouterr().err
    assert "leave.md, old.pdf" in notes and "1 deferred" in notes


# ---- ask --questions --since ---------------------------------------------------------------


def _since(
    tmp_path: Path, before: list[dict[str, Any]], now: list[dict[str, Any]], *flags: str
) -> tuple[int, str]:
    saved = tmp_path / "last.json"
    saved.write_text(json.dumps(before), encoding="utf-8")
    argv = ["ask", "--questions", _questions(tmp_path, len(now)), "--since", str(saved), *flags]
    return run(_answering(*now), *argv)


def _cited(chunk_id: str) -> list[dict[str, Any]]:
    return [{"source_number": 1, "filename": "a.md", "page": 1, "chunk_id": chunk_id}]


@pytest.mark.parametrize(
    ("before", "now", "why"),
    [
        ({"answer": "Alice approves [1]."}, {"answer": "Alice  approves [1, 2]."}, None),
        ({"answer": "Alice approves it."}, {"answer": "It is approved by Alice."}, None),
        ({"answer": "45 euros."}, {"answer": "60 euros."}, "other figures"),
        (
            {"answer": "Alice approves it.", "sources": _cited("old")},
            {"answer": "Bob approves it.", "sources": _cited("edited")},
            "from other or edited passages",
        ),
        ({}, {"answer": "Not covered.", "answer_status": "insufficient_context"}, "no longer"),
        ({"answer": "No.", "answer_status": "insufficient_context"}, {}, "answered now"),
        (
            {"answer": "No.", "answer_status": "insufficient_context"},
            {"answer": "Not in the documents.", "answer_status": "insufficient_context"},
            None,
        ),
    ],
)
def test_since_shows_an_answer_that_changed_but_not_one_only_reworded(
    tmp_path: Path, before: dict[str, Any], now: dict[str, Any], why: str | None
) -> None:
    code, out = _since(tmp_path, [_answer("q1?", **before)], [_answer("q1?", **now)])
    if why is None:
        assert (code, out) == (0, "0 changed, 1 the same, 0 not asked before, 0 failed\n")
    else:
        assert code == 4
        assert why in out and "before: " in out and "now: " in out


def test_since_with_json_keeps_every_new_answer_for_the_next_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = [_answer("q1?", answer="It is 7 [1]."), _answer("q2?")]
    code, out = _since(tmp_path, [_answer("q1?", answer="It is 5 [1].")], now, "--json")
    assert (code, json.loads(out)) == (4, now)
    notes = capsys.readouterr().err
    assert "before: It is 5 [1]." in notes and "1 changed, 0 the same, 1 not asked before" in notes


def test_since_calls_a_failed_question_a_failure_not_a_change(tmp_path: Path) -> None:
    failed = {"question": "q1?", "answer": None, "error": "the model failed"}
    code, out = _since(tmp_path, [_answer("q1?")], [failed])
    assert code == 1
    assert "error: the model failed" in out and "0 changed, 0 the same" in out


def test_since_refuses_a_file_it_cannot_compare_before_asking(tmp_path: Path) -> None:
    def never(_: httpx.Request) -> httpx.Response:
        raise AssertionError("asked")

    questions = _questions(tmp_path, 1)
    for text in ("not json", '{"answer": "x"}', "[1]"):
        saved = tmp_path / "bad.json"
        saved.write_text(text, encoding="utf-8")
        argv = ["ask", "--questions", questions, "--since", str(saved)]
        assert run(scripted(never), *argv)[0] == 1
    assert run(scripted(never), "ask", "one?", "--since", str(saved))[0] == 2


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

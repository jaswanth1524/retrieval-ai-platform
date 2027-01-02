"""The CLI's errors and exit codes: one line that says what was wrong, never a traceback."""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from cli.__main__ import main
from cli.__main__ import main as cli_main
from cli.client import DocragClient, DocragError
from cli.mcp_server import build_server
from tests.helpers.cli import run_cli, scripted_client
from tests.test_cli import mock_client, run


def test_the_cli_preview_raises_a_docrag_error_for_an_error_response(tmp_path: object) -> None:
    from pathlib import Path

    from cli.client import DocragClient, DocragError

    file = Path(str(tmp_path)) / "notes.xyz"
    file.write_bytes(b"x")
    http = httpx.Client(
        base_url="http://docrag.test",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"detail": "Unsupported file type."})
        ),
    )
    with pytest.raises(DocragError, match="Unsupported"):
        DocragClient("http://docrag.test", http=http).preview(file)


def test_the_cli_waits_out_a_sane_retry_after_only() -> None:
    from cli.client import MAX_RETRY_AFTER_SECONDS, _retry_after

    def waited(value: str) -> float:
        return _retry_after(httpx.Response(429, headers={"Retry-After": value}))

    assert waited("nan") == 5.0 and waited("inf") == 5.0
    assert waited("86400") == MAX_RETRY_AFTER_SECONDS
    assert waited("2") == 2.0


def test_a_dropped_connection_does_not_end_following_an_import() -> None:
    answers: list[Any] = [
        DocragError("Cannot reach DocRAG"),
        DocragError("restarting", 503),
        {"state": "running"},
        DocragError("restarting", 502),
        {"state": "done", "finished_at": 1.0},
    ]
    following = DocragClient("http://127.0.0.1:1", sleep=lambda _: None)

    def poll(_import_id: str) -> dict[str, Any]:
        answer = answers.pop(0)
        if isinstance(answer, DocragError):
            raise answer
        return dict(answer)

    following.background_import = poll  # type: ignore[method-assign]
    assert following.wait_for_import("i")["state"] == "done"
    answers[:] = [DocragError("gone", 404), {"finished_at": 1.0}]
    with pytest.raises(DocragError, match="gone"):
        following.wait_for_import("i")
    answers[:] = [DocragError("down")] * 3
    with pytest.raises(DocragError, match="down"):
        following.wait_for_import("i")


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

    code, _ = run_cli(scripted_client(handler), "add-url", *argv, "--timeout", "1")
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
    assert run_cli(scripted_client(handler), *argv, *extra)[0] == code


@pytest.mark.parametrize("argv", [["verify"], ["ask", "--questions"]])
def test_a_file_that_isnt_utf8_is_named(
    argv: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "latin1.txt"
    path.write_bytes("Überstunden?\n".encode("latin-1"))
    code, out = run_cli(scripted_client(lambda _: httpx.Response(500)), *argv, str(path))
    assert (code, out) == (1, "")
    said = capsys.readouterr().err
    assert str(path) in said and "UTF-8" in said


def test_text_from_stdin_that_isnt_utf8_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"\xdcber\n"), encoding="utf-8"))
    code, _ = run_cli(scripted_client(lambda _: httpx.Response(500)), "verify", "-")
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


def _run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main(list(argv), client=client, out=out), out.getvalue()


@pytest.mark.parametrize(
    "argv",
    [
        ("backup", "delete", "docrag-20260101-000000.zip", "--dry-run"),
        ("backup", "run", "--dry-run"),
        ("backup", "verify", "docrag-20260101-000000.zip", "--only", "a.txt"),
    ],
)
def test_backup_flags_of_restore_are_refused_elsewhere(
    argv: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    client = DocragClient("http://srv", None, transport=httpx.MockTransport(handler))

    assert _run(client, *argv)[0] == 2
    assert sent == []
    assert "restore only" in capsys.readouterr().err


def test_a_cancelled_extraction_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    job = {"extraction_id": "x", "state": "cancelled", "fields": ["v"], "rows": []}
    client = mock_client(lambda _: httpx.Response(200, json=job))

    assert run(client, "extract", "--field", "v", "--doc", "a.md")[0] == 1
    assert "cancelled" in capsys.readouterr().err


def test_a_key_file_saved_by_notepad_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from cli.__main__ import _flag_key

    path = tmp_path / "key.txt"
    path.write_bytes("\ufeffsecret-key\r\n".encode())
    args = argparse.Namespace(api_key=None, api_key_file=str(path))

    assert _flag_key(args) == "secret-key"


def test_a_workspace_name_no_header_can_carry_is_an_error_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main(["--url", "http://x", "--workspace", "équipe", "status"]) == 1
    assert "No workspace 'équipe'" in capsys.readouterr().err


def test_a_reader_that_stops_early_is_not_an_error() -> None:
    """``docrag completion bash | head -1``."""

    script = (
        "import sys\nfrom unittest import mock\nfrom cli import __main__ as m\n"
        "def flood(client, args, out):\n    for _ in range(200000): print('a line', file=out)\n"
        "    return 0\n"
        "with mock.patch.dict(m.COMMANDS, {'status': flood}):\n"
        "    sys.exit(m.main(['--url', 'http://x', 'status']))\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert child.stdout is not None and child.stderr is not None
    child.stdout.readline()
    child.stdout.close()
    said = child.stderr.read().decode()
    child.stderr.close()

    assert child.wait(30) == 141
    assert "Broken pipe" not in said and "Traceback" not in said


def test_the_client_refuses_the_name_before_sending() -> None:
    with pytest.raises(DocragError, match="No workspace"):
        mock_client(lambda _: httpx.Response(200)).use_workspace("équipe")

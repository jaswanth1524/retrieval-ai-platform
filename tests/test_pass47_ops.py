"""Pass 47: notifications, the watcher, the command line and the eval harness (each test
fails on the code before)."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.rebuild import _tags
from api.workspace_settings import WorkspaceSettingsStore
from api.workspaces import WorkspaceClosingError
from cli.__main__ import main as cli_main
from cli.client import DocragClient, DocragError
from eval.harness import RetrievalExample, partial_path, run_answer_eval
from eval.harness import main as harness_main
from tests.factories import make_test_settings
from tests.helpers.notifications import Webhook, notifier_for
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_cli import mock_client, run
from tests.test_watch import Clock, JobRecorder, retrying_watcher, write


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DocragClient]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None)
    clear_dependency_caches()


# ---- E2-E6: what the server says and keeps -------------------------------------------------


def test_a_notice_that_never_went_out_does_not_hold_back_the_next() -> None:
    webhook, clock = Webhook(status=500), [100.0]
    notifier = notifier_for(webhook, clock)
    try:
        assert notifier.notify("backup_failed", "first") is True
        notifier._pool.submit(lambda: None).result(5)  # the first has been tried
        webhook.status = 200
        clock[0] += 60
        assert notifier.notify("backup_failed", "second") is True
        notifier._pool.submit(lambda: None).result(5)
        clock[0] += 60
        assert notifier.notify("backup_failed", "third") is False  # one did go out now
    finally:
        notifier.close()


def test_settings_that_could_not_be_saved_do_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WorkspaceSettingsStore(str(tmp_path / "settings.sqlite"))
    store.put("legal", {"rerank_min_score": 0.3})

    def full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_connect", full)
    for values in ({"rerank_min_score": 0.9}, {}):
        with pytest.raises(OSError, match="disk full"):
            store.put("legal", values)
        assert store.get("legal") == {"rerank_min_score": 0.3}


def test_a_rebuild_leaves_tags_open_when_none_were_recorded() -> None:
    assert _tags({"uploaded_at": 5.0}) is None  # the front matter's then apply
    assert _tags({"tags": []}) == ()
    assert _tags({"tags": ["hr"]}) == ("hr",)


def test_a_cancelled_retry_is_no_longer_listed_as_retrying(tmp_path: Path) -> None:
    write(tmp_path / "a.txt", "A")
    recorder, clock = JobRecorder(), Clock()
    folder = retrying_watcher(tmp_path, recorder, clock)
    folder.scan_once()
    folder.scan_once()
    recorder.finish("job-1", "failed", "Qdrant is unavailable")
    folder.scan_once()
    clock.now += 10
    assert folder.scan_once()["indexed"] == ["a.txt"]
    recorder.finish("job-2", "failed", "Cancelled", cancelled=True)

    folder.scan_once()

    assert folder.status().retrying == []


def test_the_watcher_waits_out_a_workspace_that_is_closed_for_a_moment(tmp_path: Path) -> None:
    write(tmp_path / "a.txt", "A")
    recorder = JobRecorder()
    folder = retrying_watcher(tmp_path, recorder, Clock())
    recorder.refuse = WorkspaceClosingError("legal")
    folder.scan_once()

    assert folder.scan_once()["deferred"] == ["a.txt"]
    recorder.refuse = None
    assert folder.scan_once()["indexed"] == ["a.txt"]


def test_a_listing_held_behind_a_compressing_proxy_is_a_304(server: DocragClient) -> None:
    tag = server._http.get("/documents").headers["etag"]

    def status(held: str) -> int:
        return server._http.get("/documents", headers={"If-None-Match": held}).status_code

    assert status(f"W/{tag}") == 304
    assert status(f'"other", W/{tag}') == 304
    assert status('W/"other"') == 200


# ---- E7-E9: the command line ---------------------------------------------------------------


def test_a_cancelled_extraction_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    job = {"extraction_id": "x", "state": "cancelled", "fields": ["v"], "rows": []}
    client = mock_client(lambda _: httpx.Response(200, json=job))

    assert run(client, "extract", "--field", "v", "--doc", "a.md")[0] == 1
    assert "cancelled" in capsys.readouterr().err


@pytest.mark.parametrize("member", ["shares.jsonl", "audit.jsonl"])
def test_migrate_verify_reads_the_shares_and_the_audit_log(tmp_path: Path, member: str) -> None:
    bundle = tmp_path / "server.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"migrate_version": 1, "workspaces": []}))
        archive.writestr(member, '{"question": "how long is parental leave"}\n')
    client = mock_client(lambda _: httpx.Response(200, json={}))
    assert run(client, "migrate", "verify", str(bundle))[0] == 0

    data = bytearray(bundle.read_bytes())
    data[bytes(data).index(b"parental")] ^= 0x20
    bundle.write_bytes(bytes(data))

    code, said = run(client, "migrate", "verify", str(bundle))
    assert code == 1 and "can't be read" in said


def test_a_file_renamed_by_case_only_is_indexed_once(server: DocragClient, tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "Report.txt").write_text("Intro\nthe report")
    assert run(server, "sync", str(folder), "--delete")[0] == 0
    (folder / "Report.txt").rename(folder / "report.txt")

    # The new spelling first; the old one goes once the new one is there.
    assert run(server, "sync", str(folder), "--delete")[0] == 0
    assert "report.txt" in server.documents()["filenames"]
    assert run(server, "sync", str(folder), "--delete")[0] == 0

    assert server.documents()["filenames"] == ["report.txt"]
    assert run(server, "sync", str(folder), "--delete")[0] == 0
    assert server.documents()["filenames"] == ["report.txt"]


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


def test_one_unsendable_file_name_does_not_end_the_unchanged_check(tmp_path: Path) -> None:
    from cli.document_commands import HashCache, _unchanged_on_server

    good, bad = tmp_path / "good.txt", tmp_path / "other.txt"
    good.write_text("a")
    bad.write_text("b")
    client = mock_client(lambda _: httpx.Response(200, json={"missing": []}))

    # As os.walk gives a name whose bytes aren't UTF-8.
    names = {good: "good.txt", bad: "caf\udce9.txt"}
    assert _unchanged_on_server(client, [good, bad], HashCache(), names) == {good}


def test_a_dataset_that_is_not_there_is_an_error_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness_main(["validate", str(tmp_path / "missing.jsonl")]) == 2
    assert "missing.jsonl" in capsys.readouterr().err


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


# ---- E10: docrag-mcp's options -------------------------------------------------------------


def test_the_mcp_server_reads_flags_with_an_equals_sign_and_refuses_unknown_ones(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cli import mcp_server

    served: list[tuple[str, int]] = []
    monkeypatch.setenv("DOCRAG_MCP_TOKEN", "t" * 40)
    monkeypatch.setattr(
        "uvicorn.run", lambda app, host, port, **_: served.append((host, port)), raising=True
    )
    monkeypatch.setattr(sys, "argv", ["docrag-mcp", "--http", "--port=9000"])
    mcp_server.main()
    assert served == [("127.0.0.1", 9000)]

    ran: list[str] = []
    monkeypatch.setattr(
        mcp_server, "build_server", lambda **_: SimpleNamespace(run=lambda how: ran.append(how))
    )
    for unknown in ("--allow-write", "--allow_deletes", "--htpp"):
        monkeypatch.setattr(sys, "argv", ["docrag-mcp", unknown])
        with pytest.raises(SystemExit) as stopped:
            mcp_server.main()
        assert stopped.value.code == 2
    assert ran == [] and "unrecognized arguments" in capsys.readouterr().err


# ---- E11: the eval harness -----------------------------------------------------------------


def _collaborators(model: str) -> Any:
    class Broken:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("not reached")

    return SimpleNamespace(
        settings=make_test_settings(llm_model=model),
        repository=Broken(),
        embedding_provider=Broken(),
        reranker=Broken(),
        generator=Broken(),
    )


def test_a_resumed_run_refuses_another_models_answers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "answers.json"
    examples = [RetrievalExample("q", None, frozenset({"a.md"}), frozenset())]
    run_answer_eval(examples, _collaborators("llama3.1:8b"), output)
    first = json.loads(output.read_text())["examples"][0]
    kept = json.dumps({"index": 0, "row": {**first, "error": None, "answer": "from llama"}})
    fingerprint = {"fingerprint": {"llm_model": "ollama_chat/llama3.1:8b"}}
    partial_path(output).write_text(json.dumps(fingerprint) + "\n" + kept + "\n")

    assert run_answer_eval(examples, _collaborators("qwen2.5"), output, resume=True) == 2
    assert "llm_model: ollama_chat/llama3.1:8b (now ollama_chat/qwen2.5)" in capsys.readouterr().err

    run_answer_eval(examples, _collaborators("llama3.1:8b"), output, resume=True)
    assert "resuming: 1 of 1" in capsys.readouterr().out


def test_an_arm_is_refused_for_a_server(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "q", "relevant_filenames": ["a.md"]}\n')
    argv = ["retrieval", str(dataset), "--server", "http://127.0.0.1:9", "--arm", "dense"]

    assert harness_main(argv) == 2
    assert "--arm" in capsys.readouterr().err


def test_the_client_refuses_the_name_before_sending() -> None:
    with pytest.raises(DocragError, match="No workspace"):
        mock_client(lambda _: httpx.Response(200)).use_workspace("équipe")

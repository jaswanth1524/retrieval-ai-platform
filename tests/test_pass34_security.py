"""Pass 34: security hardening (zip documents, MCP files, private files, backups, docs)."""

from __future__ import annotations

import os
import stat
import time
from collections import namedtuple
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_STORED, ZipFile

import pytest

from api.parsers.common import ZIP_DOCUMENT_MAX_ENTRIES, DocumentParseError
from tests.factories import make_test_settings


def _crowded_zip(entries: int) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_STORED) as archive:
        for number in range(entries):
            archive.writestr(f"{number}", b"")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "name",
    ["a.docx", "a.xlsx", "a.pptx", "a.odt", "a.ods", "a.odp", "a.epub"],
)
def test_a_zip_document_of_endless_entries_is_refused_before_it_is_opened(name: str) -> None:
    from api.documents import parse_document_bytes

    content = _crowded_zip(ZIP_DOCUMENT_MAX_ENTRIES + 1)
    with pytest.raises(DocumentParseError, match="more than 10000 files"):
        parse_document_bytes(name, content, make_test_settings())


def test_a_docx_declaring_a_dtd_is_refused() -> None:
    from api.parsers.docx import parse_docx_document

    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><w:document/>',
        )
    with pytest.raises(DocumentParseError, match="DTD"):
        parse_docx_document("bomb.docx", buffer.getvalue())


def test_mcp_refuses_system_and_special_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required

    for system in ("/proc/self/environ", "/dev/null", "/sys/kernel/notes"):
        with pytest.raises(ToolError, match="system file"):
            _readable_file(system)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ToolError, match="not a file"):
        _readable_file(str(fifo))
    plain = tmp_path / "notes.txt"
    plain.write_text("fine")
    assert _readable_file(str(plain)) == plain.resolve()
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert _readable_file(str(empty)) == empty.resolve()


def test_mcp_refuses_a_file_that_says_it_is_empty_but_reads_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As procfs mounted outside /proc (a container's host view): st_size 0, content.
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required

    view = tmp_path / "environ"
    view.write_text("DOCRAG_API_KEY=secret")
    real_stat = Path.stat
    target = str(view.resolve())

    def pseudo_stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        found = real_stat(self, *args, **kwargs)
        if str(self) == target:
            fields = list(found)
            fields[stat.ST_SIZE] = 0
            return os.stat_result(fields)
        return found

    monkeypatch.setattr(Path, "stat", pseudo_stat)
    with pytest.raises(ToolError, match="system file"):
        _readable_file(str(view))


def test_scheduled_backup_files_are_private(tmp_path: Path) -> None:
    from api.scheduled_backup import _private_file

    target = tmp_path / "b.zip.part"
    target.write_bytes(b"old")
    target.chmod(0o644)
    with _private_file(target) as handle:
        handle.write(b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_bytes() == b"new"


def test_the_copy_command_gets_no_secret_looking_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.scheduled_backup import _copy_environment

    monkeypatch.setenv("HF_TOKEN", "x")
    monkeypatch.setenv("GROQ_API_KEY", "x")
    monkeypatch.setenv("DB_PASSWORD", "x")
    monkeypatch.setenv("API_KEY", "x")
    monkeypatch.setenv("GOOGLE_API_KEY", "x")
    monkeypatch.setenv("AZURE_API_KEY", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "kept")
    monkeypatch.setenv("RCLONE_CONFIG_PASS", "kept")
    monkeypatch.setenv("PATH_EXTRA", "kept")
    passed = _copy_environment()
    stripped = {
        "HF_TOKEN",
        "GROQ_API_KEY",
        "DB_PASSWORD",
        "API_KEY",
        "GOOGLE_API_KEY",
        "AZURE_API_KEY",
    }
    assert not stripped & passed.keys()
    assert {"AWS_SECRET_ACCESS_KEY", "RCLONE_CONFIG_PASS", "PATH_EXTRA"} <= passed.keys()


def _scheduler(tmp_path: Path, keep_days: int, clock: list[float]):  # type: ignore[no-untyped-def]
    import threading
    from types import SimpleNamespace

    from api.scheduled_backup import ScheduledBackup

    settings = make_test_settings(backup_dir=str(tmp_path), backup_deleted_keep_days=keep_days)
    return ScheduledBackup(
        settings,
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda: [],
        None,
        threading.Lock(),
        clock=lambda: clock[0],
    )


def test_deleted_workspace_backups_are_removed_after_their_days(tmp_path: Path) -> None:
    now = [time.time()]
    (tmp_path / "team").mkdir()
    (tmp_path / "team" / "docrag-20200101-000000.zip").write_bytes(b"zip")
    scheduler = _scheduler(tmp_path, 2, now)
    scheduler.forget_workspace("team")
    aside = list((tmp_path / ".deleted").iterdir())
    assert len(aside) == 1
    scheduler.run_once()  # set aside just now: kept
    assert aside[0].exists()
    now[0] += 3 * 86400
    scheduler.run_once()
    assert not aside[0].exists()


def test_deleted_workspace_backups_are_kept_by_default_and_doctor_says_so(
    tmp_path: Path,
) -> None:
    from api.doctor import diagnose

    now = [time.time() + 365 * 86400]
    (tmp_path / "team").mkdir()
    scheduler = _scheduler(tmp_path, 0, now)
    scheduler.forget_workspace("team")
    scheduler.run_once()
    assert len(list((tmp_path / ".deleted").iterdir())) == 1
    Usage = namedtuple("Usage", "total used free")
    found = diagnose(
        make_test_settings(backup_dir=str(tmp_path)),
        memory_limit=lambda: None,
        disk_usage=lambda path: Usage(100 * 1024**3, 0, 90 * 1024**3),
        environ={},
        cpu_count=8,
    )
    assert any(f.subject == "BACKUP_DELETED_KEEP_DAYS" for f in found)


def test_cli_downloads_are_private(tmp_path: Path) -> None:
    from cli.client import _owner_only

    target = tmp_path / ".bundle.part"
    with _owner_only(target, append=False) as out:
        out.write(b"a")
    with _owner_only(target, append=True) as out:
        out.write(b"b")
    assert target.read_bytes() == b"ab"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_warns_when_a_key_would_cross_the_network_unencrypted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client

    client._warned_plain_http.clear()
    client._warn_if_plain_http("http://localhost:8000")
    client._warn_if_plain_http("http://127.0.0.1:8000")
    client._warn_if_plain_http("https://docs.example.com")
    assert capsys.readouterr().err == ""
    client._warn_if_plain_http("http://docs.example.com")
    client._warn_if_plain_http("http://docs.example.com/other")
    said = capsys.readouterr().err
    assert said.count("unencrypted") == 1 and "docs.example.com" in said


def test_docs_pages_can_be_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from api.main import create_app

    monkeypatch.setenv("DOCS_ENABLED", "false")
    clear_dependency_caches()
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/openapi.json" in paths
    clear_dependency_caches()

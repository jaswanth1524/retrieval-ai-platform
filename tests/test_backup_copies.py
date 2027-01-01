"""BACKUP_COPY_COMMAND: each backup handed on, a failed copy, and the secrets it never gets."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from qdrant_client import QdrantClient

from api.scheduled_backup import copy_backup
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.routes_http.support import make_settings


def test_each_backup_is_handed_to_the_copy_command_and_a_failed_copy_fails_it(
    tmp_path: Any,
) -> None:
    import sys

    from api.scheduled_backup import copy_backup

    backup = tmp_path / "docrag-1.zip"
    backup.write_bytes(b"zip")
    copies = tmp_path / "offsite"
    copies.mkdir()
    script = tmp_path / "copy.py"
    script.write_text(
        "import shutil, sys\nshutil.copy(sys.argv[2], sys.argv[1])\n", encoding="utf-8"
    )
    ok = make_test_settings(backup_copy_command=f"{sys.executable} {script} {copies}")
    assert copy_backup(ok, backup) is None
    assert (copies / "docrag-1.zip").read_bytes() == b"zip"

    failing = make_test_settings(
        backup_copy_command=f"{sys.executable} -c 'import sys; sys.exit(3)'"
    )
    assert "exit 3" in (copy_backup(failing, backup) or "")
    missing = make_test_settings(backup_copy_command="/no/such/command")
    assert "could not run" in (copy_backup(missing, backup) or "")
    assert copy_backup(make_test_settings(), backup) is None


def test_a_failed_copy_fails_the_backup_after_the_export_lock_is_released(
    tmp_path: Any,
) -> None:
    import sys
    import threading
    import time

    from api.raw_documents import RawDocumentStore
    from api.repository import VectorRepository
    from api.scheduled_backup import ScheduledBackup, WorkspaceTarget

    lock = threading.Lock()
    held: list[bool] = []
    script = tmp_path / "copy.py"
    script.write_text("import sys\nsys.exit(4)\n", encoding="utf-8")
    settings = make_test_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_copy_command=f"{sys.executable} {script}",
    )
    store = RawDocumentStore(str(tmp_path / "raw"))
    store.save("a.txt", b"Intro\nalpha")
    backup = ScheduledBackup(
        settings,
        VectorRepository(QdrantClient(":memory:")),
        lambda: [WorkspaceTarget(settings, store)],
        None,
        lock,
        clock=time.time,
    )
    import api.scheduled_backup as scheduled

    real = scheduled.copy_backup

    def watching(s: Any, path: Any) -> Any:
        held.append(lock.locked())
        return real(s, path)

    scheduled.copy_backup = watching  # type: ignore[assignment]
    try:
        assert backup.run_once()
    finally:
        scheduled.copy_backup = real  # type: ignore[assignment]
    assert held == [False]
    assert backup.last is not None and not backup.last.ok
    assert "exit 4" in (backup.last.error or "")


def _backup_with_copy(tmp_path: Any, command: str) -> Any:
    from api.raw_documents import RawDocumentStore
    from api.repository import VectorRepository
    from api.scheduled_backup import ScheduledBackup
    from api.workspace_target import WorkspaceTarget

    settings = make_test_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_copy_command=command,
    )
    store = RawDocumentStore(str(tmp_path / "raw"))
    store.save("a.txt", b"Intro\nalpha")
    return ScheduledBackup(
        settings,
        VectorRepository(QdrantClient(":memory:")),
        lambda: [WorkspaceTarget(settings, store)],
        None,
        threading.Lock(),
        clock=time.time,
    )


def test_a_failed_backup_copy_is_retried_on_the_next_pass(tmp_path: Any) -> None:
    flag = tmp_path / "failed-once"
    script = tmp_path / "copy.py"
    script.write_text(
        "import pathlib, sys\n"
        f"flag = pathlib.Path({str(flag)!r})\n"
        "if not flag.exists():\n"
        "    flag.write_text('x')\n"
        "    sys.exit(5)\n",
        encoding="utf-8",
    )
    backup = _backup_with_copy(tmp_path, f"{sys.executable} {script}")
    assert backup.run_once()
    assert backup.last is not None and not backup.last.ok and "exit 5" in (backup.last.error or "")
    # Not due for another backup: the pass only retries the copy.
    assert backup.run_once() == []
    assert backup.last.ok and backup.last.error is None
    assert backup.run_once() == []  # copied: nothing more to retry


def test_a_copy_past_its_timeout_is_stopped_with_its_children(tmp_path: Any) -> None:
    from api.scheduled_backup import copy_backup

    child_pid = tmp_path / "child.pid"
    script = tmp_path / "copy.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(child_pid)!r}).write_text(str(child.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    backup = tmp_path / "docrag-1.zip"
    backup.write_bytes(b"zip")
    settings = make_test_settings(
        backup_copy_command=f"{sys.executable} {script}", backup_copy_timeout_seconds=2
    )
    began = time.monotonic()
    assert "ran past" in (copy_backup(settings, backup) or "")
    assert time.monotonic() - began < 20
    pid = int(child_pid.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        raise AssertionError("the copy command's child was left running")


def test_the_copy_command_does_not_get_the_server_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "env.txt"
    script = f"import os,pathlib;pathlib.Path({str(seen)!r}).write_text(chr(10).join(os.environ))"
    secrets_set = [
        "API_KEY",
        "API_READ_KEY",
        "QDRANT_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "ANTHROPIC_API_KEY",
        "NOTIFY_URL",
        "api_key",
    ]
    for name in secrets_set:
        monkeypatch.setenv(name, f"secret-{name}")
    # What a copy tool needs stays.
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "for-the-copy-tool")
    settings = make_settings(
        api_key="k", api_read_key="r", backup_copy_command=f'{sys.executable} -c "{script}"'
    )
    backup = tmp_path / "backup.zip"
    backup.write_bytes(b"zip")
    assert copy_backup(settings, backup) is None
    names = set(seen.read_text().splitlines())
    assert not names & set(secrets_set)
    assert {"AWS_SECRET_ACCESS_KEY", "PATH"} <= names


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


def test_no_secret_setting_reaches_the_backup_copy_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.scheduled_backup import _copy_environment

    secrets = [
        name.upper()
        for name, field in AppSettings.model_fields.items()
        if "SecretStr" in str(field.annotation) or isinstance(field.default, SecretStr)
    ]
    assert "METRICS_KEY" in secrets and len(secrets) >= 10
    for name in secrets:
        monkeypatch.setenv(name, "hidden")
    assert not set(secrets) & set(_copy_environment())

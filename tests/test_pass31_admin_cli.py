"""Pass 31: the CLI's backup, migrate, notify, rebuild and cache commands against a
stand-in client (cli/admin_commands.py)."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import cli.admin_commands as admin
from cli.client import DocragError


def _args(**values: Any) -> argparse.Namespace:
    defaults = {"json": False, "target": None, "output": None, "sample": None}
    return argparse.Namespace(**{**defaults, **values})


def _run(command: Any, client: Any, **values: Any) -> tuple[int, str]:
    out = io.StringIO()
    code = command(client, _args(**values), out)
    return code, out.getvalue()


@pytest.fixture
def followed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def follow(client: Any, import_id: str, args: Any, out: Any) -> int:
        seen.append(import_id)
        return 7

    monkeypatch.setattr(admin, "_follow_import", follow)
    return seen


def test_backup_run_says_it_started_or_prints_json() -> None:
    client = MagicMock()
    client.run_backup.return_value = {"workspace": "default"}
    assert _run(admin.cmd_backup, client, action="run") == (
        0,
        "backup of default started; `docrag backup list` shows it\n",
    )
    code, text = _run(admin.cmd_backup, client, action="run", json=True)
    assert json.loads(text) == {"workspace": "default"}


def test_backup_actions_need_a_target() -> None:
    with pytest.raises(DocragError, match="needs a backup name"):
        _run(admin.cmd_backup, MagicMock(), action="verify")


def test_backup_verify_reads_a_local_file_or_a_stored_backup(tmp_path: Path) -> None:
    client = MagicMock()
    damaged = {"ok": False, "documents": 2, "problems": ["bad zip"], "rejected": ["x.exe"]}
    client.verify_stored_backup.return_value = damaged
    code, text = _run(admin.cmd_backup, client, action="verify", target="nightly.zip")
    assert code == 1
    assert text.startswith("DAMAGED: 2 documents")
    assert "  bad zip" in text and "a restore would refuse 1:" in text
    local = tmp_path / "b.zip"
    local.write_bytes(b"z")
    client.verify_backup.return_value = {"ok": True}
    code, text = _run(admin.cmd_backup, client, action="verify", target=str(local), json=True)
    assert (code, json.loads(text)) == (0, {"ok": True})
    client.verify_backup.assert_called_once_with(local)


def test_backup_download_and_delete(capsys: pytest.CaptureFixture[str]) -> None:
    client = MagicMock()
    client.download.return_value = 12
    assert (
        _run(admin.cmd_backup, client, action="download", target="a b.zip", output="o.zip")[0] == 0
    )
    client.download.assert_called_once_with("/backups/a%20b.zip", Path("o.zip"))
    assert "wrote 12 bytes to o.zip" in capsys.readouterr().err
    client.delete_stored_backup.return_value = {"name": "a.zip"}
    assert _run(admin.cmd_backup, client, action="delete", target="a.zip") == (0, "deleted a.zip\n")
    assert json.loads(_run(admin.cmd_backup, client, action="delete", target="a", json=True)[1])


def test_backup_drill_lists_failures_and_exits_by_its_verdict() -> None:
    client = MagicMock()
    client.drill_stored_backup.return_value = {
        "ok": False,
        "problems": ["slow"],
        "documents": [{"ok": True}, {"ok": False, "filename": "a.pdf", "error": "broken"}],
        "checked": 2,
        "listed": 5,
        "failed": 1,
    }
    code, text = _run(admin.cmd_backup, client, action="drill", target="b", sample=2)
    assert code == 1
    assert text.splitlines() == [
        "problem: slow",
        "FAILED  a.pdf: broken",
        "2 of 5 document(s) read and parsed, 1 failed",
    ]
    client.drill_stored_backup.return_value = {"ok": True, "checked": 1, "listed": 1}
    code, text = _run(admin.cmd_backup, client, action="drill", target="b")
    assert code == 0 and text.endswith(" — the backup restores\n")
    assert _run(admin.cmd_backup, client, action="drill", target="b", json=True)[0] == 0


def test_backup_restore_dry_run_lists_what_it_would_do() -> None:
    client = MagicMock()
    client.restore_stored_backup.return_value = {
        "dry_run": True,
        "would_restore": ["a.md"],
        "skipped": ["b.md"],
        "missing_originals": ["c.md"],
        "rejected": ["typo.md"],
    }
    code, text = _run(admin.cmd_backup, client, action="restore", target="b", dry_run=True)
    assert code == 1
    client.require_feature.assert_called_once_with("restore_dry_run", "a restore dry run")
    assert text.splitlines() == [
        "would restore: a.md",
        "already indexed: b.md",
        "no original kept: c.md",
        "not restored: typo.md",
        "1 would be restored, 1 already indexed, 1 not restored (nothing was changed)",
    ]


def test_a_server_that_ignores_dry_run_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    client = MagicMock()
    client.restore_stored_backup.return_value = {"jobs": [1, 2]}
    assert _run(admin.cmd_backup, client, action="restore", target="b", dry_run=True)[0] == 1
    assert "restored for real: 2 documents queued" in capsys.readouterr().err


def test_backup_restore_reports_jobs_or_follows_a_background_one(followed: list[str]) -> None:
    client = MagicMock()
    client.restore_stored_backup.return_value = {
        "jobs": [1],
        "skipped": [],
        "deferred": [2],
        "rejected": [],
    }
    assert _run(admin.cmd_backup, client, action="restore", target="b") == (
        1,  # one of its documents isn't restored
        "deferred: 2\n1 documents queued, 0 already indexed, 1 deferred\n",
    )
    client.restore_stored_backup.return_value = {"jobs": [], "rejected": ["x"]}
    code, text = _run(admin.cmd_backup, client, action="restore", target="b")
    assert code == 1 and "not restored: x" in text
    assert json.loads(_run(admin.cmd_backup, client, action="restore", target="b", json=True)[1])
    client.restore_stored_backup.return_value = {"import_id": "imp-1"}
    assert _run(admin.cmd_backup, client, action="restore", target="b", background=True)[0] == 7
    assert followed == ["imp-1"]
    client.require_feature.assert_called_with("restore_background", "a background restore")


def test_migrate_unpack_follows_the_import_and_refuses_an_old_server(
    followed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    client = MagicMock()
    client.migrate_unpack.return_value = {"import_id": "m-1", "workspaces": ["default", "hr"]}
    code, text = _run(admin.cmd_migrate, client, action="unpack", file="b.zip")
    assert (code, text, followed) == (7, "unpacking: default, hr\n", ["m-1"])
    client.use_workspace.assert_called_with("")
    client.migrate_unpack.return_value = {}
    assert _run(admin.cmd_migrate, client, action="unpack", file="b.zip")[0] == 1
    assert "didn't start unpacking" in capsys.readouterr().err


def test_notify_test_exits_by_whether_it_was_sent() -> None:
    client = MagicMock()
    client.notify_test.return_value = {"sent": True}
    assert _run(admin.cmd_notify_test, client)[0] == 0
    client.notify_test.return_value = {"sent": False, "error": "404"}
    assert _run(admin.cmd_notify_test, client) == (1, "not sent: 404\n")
    client.notify_test.return_value = {"sent": False}
    assert _run(admin.cmd_notify_test, client, json=True)[0] == 1


def test_rebuild_with_nothing_to_do_or_following_the_import(followed: list[str]) -> None:
    client = MagicMock()
    client.rebuild.return_value = {}
    assert _run(admin.cmd_rebuild, client) == (
        0,
        "nothing to rebuild: every stored original has its document\n",
    )
    assert json.loads(_run(admin.cmd_rebuild, client, json=True)[1]) == {}
    client.rebuild.return_value = {"import_id": "r-1", "originals": 3}
    assert _run(admin.cmd_rebuild, client) == (
        7,
        "rebuilding 3 documents from their originals\n",
    )
    assert followed == ["r-1"]


def test_cache_listing_clearing_and_off() -> None:
    client = MagicMock()
    client.clear_answer_cache.return_value = {"removed": 4}
    assert _run(admin.cmd_cache, client, clear=True) == (0, "removed 4\n")
    client.answer_cache.return_value = {"enabled": False}
    assert _run(admin.cmd_cache, client, clear=False) == (
        0,
        "the answer cache is off (ANSWER_CACHE_SIZE=0)\n",
    )
    client.answer_cache.return_value = {"enabled": True, "entries": []}
    assert json.loads(_run(admin.cmd_cache, client, clear=False, json=True)[1])["enabled"]

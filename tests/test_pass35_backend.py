"""Pass 35: backend fixes (Continue's owner, settings merge, sitemap shutdown, mbox, ...)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.factories import make_test_settings


def test_workspace_settings_update_merges_in_one_step() -> None:
    from api.workspace_settings import WorkspaceSettingsStore

    store = WorkspaceSettingsStore()
    store.put("w", {"answer_language": "fr"})
    merged = {"answer_language": "fr", "rerank_min_score": 0.3}
    assert store.update("w", rerank_min_score=0.3) == merged
    assert store.get("w") == merged


def test_two_backups_in_one_second_both_survive(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.scheduled_backup as module

    class _Stream(list[bytes]):
        originals_missing = 0

        def close(self) -> None:
            pass

    class _Written(Exception):
        pass

    def stop(*_: Any, **__: Any) -> None:
        raise _Written  # the backup is in place: the rest of the run isn't the test's

    monkeypatch.setattr(module, "build_export", lambda *a, **k: _Stream([b"zip"]))
    monkeypatch.setattr(module, "low_on_space", lambda *a: None)
    monkeypatch.setattr(module, "audit", lambda *a, **k: None)
    monkeypatch.setattr(module, "verify_backup", stop)
    holder = SimpleNamespace(
        _clock=lambda: 1_700_000_000.0,
        _repository=SimpleNamespace(forget_listing=lambda settings: None),
        _feedback_store=None,
        _own_settings=None,
    )
    target = SimpleNamespace(settings=make_test_settings(), raw_store=None)
    for _ in range(2):
        with pytest.raises(_Written):
            module.ScheduledBackup._write(holder, target, tmp_path, "w")  # type: ignore[arg-type]
    names = sorted(path.name for path in tmp_path.glob("docrag-*.zip"))
    assert len(set(names)) == 2 and all((tmp_path / name).exists() for name in names)
    assert all(module.BACKUP_NAME_RE.fullmatch(name) for name in names)


def test_a_cancelled_pack_stops_before_writing_a_workspace(tmp_path: Any) -> None:
    import threading

    from api.migrate import PackCancelled, pack

    cancel = threading.Event()
    cancel.set()
    target = SimpleNamespace(settings=make_test_settings(), raw_store=None)
    with pytest.raises(PackCancelled):
        pack(
            make_test_settings(),
            SimpleNamespace(),  # type: ignore[arg-type]
            [target],  # type: ignore[list-item]
            None,
            lambda _: {},
            None,
            tmp_path / "bundle.zip",
            cancel=cancel,
        )


def test_a_bundle_member_bigger_than_the_free_disk_is_refused(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import zipfile
    from collections import namedtuple

    import api.migrate as migrate

    bundle_path = tmp_path / "b.zip"
    with zipfile.ZipFile(bundle_path, "w") as bundle:
        bundle.writestr("workspaces/a/snapshot", b"x" * 4096)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage(10, 9, 1))
    with zipfile.ZipFile(bundle_path) as bundle, pytest.raises(migrate.MigrateError, match="free"):
        migrate._extract(bundle, "workspaces/a/snapshot", tmp_path)
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("docrag-migrate-")]

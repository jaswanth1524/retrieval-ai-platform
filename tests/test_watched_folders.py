"""Several watched folders: workspaces, patterns, and files that come and go."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.startup import watchers
from api.workspaces import WorkspaceClosingError
from tests.factories import wait_until, with_quick_watching
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_watch import Clock, JobRecorder, retrying_watcher, write


def test_watch_dirs_are_parsed_and_overlaps_refused(tmp_path: Any) -> None:
    from api.watch import WatchFolder, watch_folders, watched_workspaces

    a, b = tmp_path / "a", tmp_path / "b"
    settings = make_settings(
        watch_dir=str(a), watch_workspace="hr", watch_dirs=f" {b} => legal ; ;{tmp_path / 'c'}"
    )
    assert watch_folders(settings) == [
        WatchFolder(str(a), "hr"),
        WatchFolder(str(b), "legal"),
        WatchFolder(str(tmp_path / "c"), ""),
    ]
    assert watched_workspaces(settings) == {"", "hr", "legal"}
    # Two folders into the default workspace (WATCH_DIR's and an entry without one).
    for clash in (f"{a}=>x", f"{a / 'inner'}=>x", f"{tmp_path}=>x", "=>x", str(b)):
        with pytest.raises(RuntimeError, match="WATCH_DIRS"):
            watch_folders(make_settings(watch_dir=str(a), watch_dirs=clash))


def test_each_watched_folder_indexes_into_its_own_workspace(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import time

    import api.main as main
    from api.chunking import HeuristicTokenCounter
    from api.repository import VectorRepository
    from api.workspaces import settings_for
    from tests.routes_http.support import FakeEmbeddingProvider

    clear_dependency_caches()
    for name, text in (
        ("hr/policy.txt", "Intro\nLeave rules."),
        ("law/contract.txt", "Intro\nTerms."),
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (time.time() - 60, time.time() - 60))
    settings = with_quick_watching(
        make_settings(
            watch_dir=str(tmp_path / "hr"),
            watch_dirs=f"{tmp_path / 'law'}=>legal",
            workspaces_enabled=True,
        )
    )
    qdrant = QdrantClient(":memory:")
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: qdrant)
    monkeypatch.setattr(watchers, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(watchers, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(watchers, "raw_store_for", lambda _settings: None)
    monkeypatch.setattr(main, "get_app_settings", lambda: settings)
    app = hermetic_app(settings, qdrant)
    repository = VectorRepository(qdrant)
    try:
        with TestClient(app) as client:
            wait_until(lambda: "policy.txt" in repository.filename_metadata(settings), timeout=20)
            legal = settings_for(settings, "legal")
            wait_until(lambda: "contract.txt" in repository.filename_metadata(legal), timeout=20)
            folders = client.get("/watch").json()["folders"]
            assert [(f["workspace"], f["files"]) for f in folders] == [("default", 1), ("legal", 1)]
            assert client.post("/watch/scan").status_code == 202
            assert client.delete("/workspaces/legal").status_code == 409
    finally:
        clear_dependency_caches()


def test_each_watched_folder_can_have_its_own_patterns(tmp_path: object) -> None:
    from pathlib import Path

    from api.watch import WatchFolder, watch_folders
    from tests.routes_http.support import make_settings

    root = Path(str(tmp_path))
    settings = make_settings(
        watch_include="*.md",
        watch_dirs=f"{root / 'a'}=>legal|include=*.pdf, *.docx|exclude=drafts/* ;{root / 'b'}=>hr",
    )
    folders = watch_folders(settings)
    assert folders == [
        WatchFolder(str(root / "a"), "legal", include="*.pdf, *.docx", exclude="drafts/*"),
        WatchFolder(str(root / "b"), "hr"),
    ]
    first = settings.model_copy(update=folders[0].settings_update())
    assert (first.watch_include, first.watch_exclude) == ("*.pdf, *.docx", "drafts/*")
    # No patterns of its own: the global ones.
    assert settings.model_copy(update=folders[1].settings_update()).watch_include == "*.md"
    with pytest.raises(RuntimeError, match="not include"):
        watch_folders(make_settings(watch_dirs=f"{root / 'a'}=>x|only=*.pdf"))


def test_the_watcher_forgets_files_gone_from_the_folder() -> None:
    from api.watch import FolderWatcher

    state = SimpleNamespace(
        _sent={"a.md": (1, 1.0), "gone.md": (1, 1.0)},
        _gave_up={"gone.md": (1, 1.0)},
        _seen={"a.md", "gone.md"},
        _retry={},
    )
    FolderWatcher._forget_gone(state, ["a.md"])  # type: ignore[arg-type]
    assert state._sent.keys() == {"a.md"} and not state._gave_up and state._seen == {"a.md"}


def test_a_watched_file_deleted_while_waiting_for_its_retry_is_forgotten() -> None:
    from api.watch import FolderWatcher

    holder = SimpleNamespace(_sent={}, _gave_up={}, _retry={"gone.txt": object()}, _seen=set())
    FolderWatcher._forget_gone(holder, [])  # type: ignore[arg-type]
    assert holder._retry == {}


def test_watch_status_shows_only_the_keys_workspaces() -> None:
    from types import SimpleNamespace

    from fastapi import HTTPException

    from api.keys import KeyGrant
    from api.routes.watch import _watchers

    hr = SimpleNamespace(workspace="hr")
    finance = SimpleNamespace(workspace="finance")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(watchers=[hr, finance])))
    assert _watchers(request, KeyGrant("h", "read", frozenset({"hr"}))) == [hr]  # type: ignore[arg-type]
    assert _watchers(request, KeyGrant("all", "full")) == [hr, finance]  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as none:
        _watchers(request, KeyGrant("x", "read", frozenset({"legal"})))  # type: ignore[arg-type]
    assert none.value.status_code == 404


def test_the_watcher_waits_out_a_workspace_that_is_closed_for_a_moment(tmp_path: Path) -> None:
    write(tmp_path / "a.txt", "A")
    recorder = JobRecorder()
    folder = retrying_watcher(tmp_path, recorder, Clock())
    recorder.refuse = WorkspaceClosingError("legal")
    folder.scan_once()

    assert folder.scan_once()["deferred"] == ["a.txt"]
    recorder.refuse = None
    assert folder.scan_once()["indexed"] == ["a.txt"]

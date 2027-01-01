"""Pass 45, second review: `docrag sync --delete` beside a folder it can't read, zips the
standard library trips over, and following an import through a dropped connection."""

from __future__ import annotations

import argparse
import io
import os
from pathlib import Path
from typing import Any

import pytest

from cli.client import DocragClient, DocragError
from cli.document_commands import cmd_sync, sync_tag

# ---- docrag sync --delete ----------------------------------------------------------------


class _Server:
    """What ``cmd_sync`` asks of a server that indexed ``a.txt`` and ``b.txt`` from it."""

    def __init__(self, tag: str) -> None:
        self.deleted: list[str] = []
        self._tags = {"a.txt": [tag], "b.txt": [tag]}

    def config(self) -> dict[str, Any]:
        return {"supported_extensions": [".txt"]}

    def documents(self) -> dict[str, Any]:
        return {"filenames": list(self._tags), "tags": self._tags}

    def delete(self, name: str) -> None:
        self.deleted.append(name)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads every folder"
)
def test_sync_deletes_nothing_beside_a_folder_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The folder's documents looked deleted, and were removed from the index (exit 0).
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "docs"
    (root / "team").mkdir(parents=True)
    (root / "team" / "b.txt").write_text("b")
    (root / "c.txt").write_text("c")  # with no file at all, sync stands down already
    server = _Server(sync_tag(root))

    def sync(**given: bool) -> tuple[int, str]:
        options: dict[str, Any] = {
            "directory": str(root),
            **dict.fromkeys(("include", "exclude", "tag"), None),
            **dict.fromkeys(("follow_symlinks", "keep_paths", "adopt", "json"), False),
            **{"delete": True, "force": False, "dry_run": False, **given},
        }
        out = io.StringIO()
        return cmd_sync(server, argparse.Namespace(**options), out), out.getvalue()  # type: ignore[arg-type]

    monkeypatch.setattr("cli.document_commands.cmd_ingest", lambda *_: 0)
    server.set_tags = lambda name, tags: tags  # type: ignore[attr-defined]
    (root / "team").chmod(0)
    try:
        code, said = sync(dry_run=True)
        assert "delete  " not in said and str(root / "team") in said
        code, said = sync()
        assert code == 1 and server.deleted == []
        assert "nothing deleted" in said and str(root / "team") in said
        code, _ = sync(force=True)
        assert server.deleted == ["a.txt", "b.txt"]
    finally:
        (root / "team").chmod(0o755)
    server.deleted.clear()
    assert sync()[0] == 0 and server.deleted == ["a.txt"]


# ---- zips --------------------------------------------------------------------------------


# ---- Markup and RTF the libraries reject ---------------------------------------------------


# ---- Following an import -------------------------------------------------------------------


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

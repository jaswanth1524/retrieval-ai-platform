"""``docrag sync``: what it uploads again and what it never deletes."""

from __future__ import annotations

import argparse
import io
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.__main__ import main as cli_main
from cli.client import DocragClient
from cli.document_commands import cmd_sync, sync_tag
from tests.routes_http.support import hermetic_app, make_settings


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


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, QdrantClient]]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(make_settings(), qdrant)) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None), qdrant
    clear_dependency_caches()


def _run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main(list(argv), client=client, out=out), out.getvalue()


def test_a_failed_upload_does_not_make_a_document_the_syncs_own(
    server: tuple[DocragClient, QdrantClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = server
    folder = tmp_path / "docs"
    folder.mkdir()
    (tmp_path / "guide.txt").write_text("Intro\nuploaded by hand")
    assert _run(client, "ingest", str(tmp_path / "guide.txt"))[0] == 0
    (folder / "guide.txt").write_bytes(b"\x00\x01\x02")  # not text: refused

    code, said = _run(client, "sync", str(folder), "--adopt", "--json")

    assert code == 1
    assert json.loads(said)["sent"] == 0
    assert sync_tag(folder) not in client.documents()["tags"].get("guide.txt", [])

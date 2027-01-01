"""Pass 21: ingest, backup and ops fixes."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import pytest


def test_docrag_migrate_pack_background_works_from_another_workspace(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cli.__main__ import main
    from cli.client import DocragClient
    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait

    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "raw"), workspaces_enabled=True
    ) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        assert client.post("/workspaces", json={"name": "team"}).status_code == 201
        target = tmp_path / "server.zip"
        out = io.StringIO()
        code = main(
            ["migrate", "pack", str(target), "--background"],
            client=DocragClient("http://testserver", None, http=client, workspace="team"),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "manifest.json" in zipfile.ZipFile(target).namelist()


def test_only_the_newest_background_export_is_kept(tmp_path: Any) -> None:
    import api.routes.migrate as migrate_routes

    older, newer = tmp_path / "older.zip", tmp_path / "newer.zip"
    older.write_bytes(b"a")
    newer.write_bytes(b"b")
    migrate_routes._keep_export("older", older)
    migrate_routes._keep_export("newer", newer)
    assert not older.exists() and newer.exists()
    assert list(migrate_routes._background_exports) == ["newer"]
    migrate_routes._forget_export("newer")

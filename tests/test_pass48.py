"""Pass 48: what a hunt after the compute changes found (each test fails on the code before)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_cli import run


@pytest.mark.parametrize("flags", [(), ("--delete",)])
def test_a_file_renamed_by_case_only_keeps_syncing_where_originals_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    # The server refuses "report.txt" beside "Report.txt" there: every sync failed, and
    # the file's changes never arrived.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "Report.txt").write_text("Intro\nthe report")
    app = hermetic_app(
        make_settings(raw_document_dir=str(tmp_path / "raw")), QdrantClient(":memory:")
    )
    with TestClient(app) as http:
        server = DocragClient("http://testserver", None, http=http, sleep=lambda _: None)
        assert server.config()["raw_documents_enabled"] is True
        assert run(server, "sync", str(folder), *flags)[0] == 0
        (folder / "Report.txt").rename(folder / "report.txt")
        assert run(server, "sync", str(folder), *flags)[0] == 0
        (folder / "report.txt").write_text("Intro\nthe report, changed")
        assert run(server, "sync", str(folder), *flags)[0] == 0
        listing = server.documents()
        assert listing["filenames"] == ["Report.txt"]
        assert listing["byte_sizes"]["Report.txt"] == len("Intro\nthe report, changed")
    clear_dependency_caches()


def test_the_mcp_server_says_its_version() -> None:
    from api.version import app_version
    from cli.mcp_server import build_server

    assert build_server().version == app_version()

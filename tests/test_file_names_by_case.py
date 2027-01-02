"""A file renamed by letter case only is still one document."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_cli import run


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DocragClient]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None)
    clear_dependency_caches()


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

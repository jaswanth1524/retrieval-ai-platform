"""The CLI and files whose names hold quotes or aren't UTF-8."""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.client import DocragClient, DocragError
from cli.document_commands import legacy_sync_tag, sync_tag
from tests.helpers.cli import run_cli, scripted_client
from tests.routes_http.support import hermetic_app, make_settings
from tests.test_cli import mock_client


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DocragClient]:
    """The real routes, in process."""

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    app = hermetic_app(make_settings(api_key="full-key"), QdrantClient(":memory:"))
    with TestClient(app) as http:
        yield DocragClient("http://testserver", "full-key", http=http, sleep=lambda _: None)
    clear_dependency_caches()


BAD_NAME = "caf\udce9"  # b"caf\xe9" as Linux lists it; macOS can't hold such a file


def test_one_file_name_that_is_not_utf8_does_not_end_a_folder_upload(
    server: DocragClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.txt", "m.txt", "z.txt"):
        (tmp_path / name).write_text(f"The {name} policy gives 30 days.", encoding="utf-8")

    class Misnamed(type(tmp_path)):  # type: ignore[misc]
        """m.txt as a file whose name is not UTF-8."""

        @property
        def name(self) -> str:
            return f"{BAD_NAME}.txt" if super().name == "m.txt" else super().name

    monkeypatch.setattr(
        "cli.document_commands.ingestible",
        lambda paths, *_args, **_options: ([Misnamed(p) for p in sorted(paths[0].iterdir())], []),
    )
    code, said = run_cli(server, "ingest", str(tmp_path))

    assert code == 1
    assert "not valid UTF-8" in said
    assert server.documents()["filenames"] == ["a.txt", "z.txt"]


@pytest.mark.parametrize("name", [f"{BAD_NAME}/q1.txt", f"{BAD_NAME}.txt"])
def test_a_stored_name_that_is_not_utf8_is_refused_in_words(tmp_path: Path, name: str) -> None:
    path = tmp_path / "q1.txt"
    path.write_text("Text.", encoding="utf-8")
    client = scripted_client(lambda _: pytest.fail("nothing can be sent"))
    with pytest.raises(DocragError, match="not valid UTF-8"):
        client.upload(path, name=name)


def test_a_synced_folder_whose_name_is_not_utf8_has_a_tag_that_can_be_sent() -> None:
    tag = sync_tag(Path("/data") / BAD_NAME)
    assert tag.encode("utf-8")
    assert tag != sync_tag(Path("/data/caf\udce8"))
    assert legacy_sync_tag(Path("/data") / BAD_NAME).encode("utf-8")


def test_sync_delete_keeps_a_file_whose_name_holds_a_quote(
    server: DocragClient, tmp_path: Path
) -> None:
    # httpx percent-encodes a quote in a multipart file name: stored as %22final%22, the
    # next run saw it as gone and deleted it (exit 0).
    folder = tmp_path / "docs"
    folder.mkdir()
    name = 'Q3 "final".md'
    (folder / name).write_text("# Q3\n\nFinal figures.")
    code, _ = run_cli(server, "sync", str(folder), "--delete")
    assert code == 0
    assert server.documents()["filenames"] == [name]
    code, out = run_cli(server, "sync", str(folder), "--delete")
    assert code == 0 and "sync: 0 sent, 1 unchanged, 0 deleted" in out
    assert server.documents()["filenames"] == [name]
    code, out = run_cli(server, "ingest", str(folder), "--skip-unchanged")
    assert code == 0 and "0 indexed, 0 failed, 1 skipped" in out


def test_a_zip_keeps_its_folders_with_keep_paths(server: DocragClient, tmp_path: Path) -> None:
    archive = tmp_path / "docs.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("2023/plan.md", "# Plan\n\nThe plan for 2023.")
        zipped.writestr("2024/plan.md", "# Plan\n\nThe plan for 2024.")
    code, out = run_cli(server, "ingest", str(archive), "--keep-paths")
    assert code == 0, out
    assert sorted(server.documents()["filenames"]) == ["2023/plan.md", "2024/plan.md"]


def test_a_zip_without_keep_paths_still_uses_base_names(
    server: DocragClient, tmp_path: Path
) -> None:
    archive = tmp_path / "docs.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("2023/plan.md", "# Plan\n\nThe plan for 2023.")
    assert run_cli(server, "ingest", str(archive))[0] == 0
    assert server.documents()["filenames"] == ["plan.md"]


def test_one_unsendable_file_name_does_not_end_the_unchanged_check(tmp_path: Path) -> None:
    from cli.document_commands import HashCache, _unchanged_on_server

    good, bad = tmp_path / "good.txt", tmp_path / "other.txt"
    good.write_text("a")
    bad.write_text("b")
    client = mock_client(lambda _: httpx.Response(200, json={"missing": []}))

    # As os.walk gives a name whose bytes aren't UTF-8.
    names = {good: "good.txt", bad: "caf\udce9.txt"}
    assert _unchanged_on_server(client, [good, bad], HashCache(), names) == {good}

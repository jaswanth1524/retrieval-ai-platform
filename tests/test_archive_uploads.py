"""A zip of documents uploaded: what each member becomes, and what is left out."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.routes.documents_write import _silently_skipped
from tests.factories import wait_until
from tests.routes_http.support import hermetic_app, make_settings


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(url_ingest_enabled=True, max_archive_members=10)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as test_client:
        yield test_client
    clear_dependency_caches()


def _job_state(client: TestClient, job_id: str) -> str:
    return str(client.get(f"/documents/jobs/{job_id}").json()["state"])


def _listed(client: TestClient) -> dict[str, Any]:
    return dict(client.get("/documents").json())


def test_a_zip_indexes_each_supported_member_as_its_own_document(client: TestClient) -> None:
    content = _zip(
        {
            "team/guide.md": b"# Guide\nalpha",
            "team/notes.txt": b"Intro\nbeta",
            "other/guide.md": b"# Guide\na second copy",
            "photo.bin": b"\0\1",
            ".DS_Store": b"x",
            "__MACOSX/team/._guide.md": b"x",
            "../escape.txt": b"Intro\nnamed by its base name only",
        }
    )

    response = client.post(
        "/documents/archive",
        files={"file": ("docs.zip", content, "application/zip")},
        data={"tags": ["team"]},
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert sorted(job["filename"] for job in body["jobs"]) == [
        "escape.txt",
        "guide.md",
        "notes.txt",
    ]
    assert {item["name"]: item["reason"] for item in body["skipped"]} == {
        "other/guide.md": "Another file in the zip has the same name.",
        "photo.bin": "Not a supported document type.",
    }
    # The jobs, not the listing: the in-memory Qdrant can't be read while a job writes.
    for job in body["jobs"]:
        wait_until(lambda path=job["job_id"]: _job_state(client, path) == "done")
    assert len(_listed(client)["filenames"]) == 3
    assert _listed(client)["tags"]["notes.txt"] == ["team"]


def test_a_zip_that_is_not_one_or_too_big_is_refused(client: TestClient) -> None:
    bad = client.post("/documents/archive", files={"file": ("x.zip", b"no", "application/zip")})
    assert bad.status_code == 400
    many = _zip({f"f{n}.txt": b"Intro\nx" for n in range(11)})
    refused = client.post("/documents/archive", files={"file": ("m.zip", many, "application/zip")})
    assert refused.status_code == 400 and "MAX_ARCHIVE_MEMBERS" in refused.text


def test_a_member_that_expands_past_the_limit_is_skipped() -> None:
    clear_dependency_caches()
    settings = make_settings(max_upload_bytes=2000)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        bomb = _zip({"big.txt": b"a" * 100_000, "ok.txt": b"Intro\nsmall"})
        body = client.post(
            "/documents/archive", files={"file": ("b.zip", bomb, "application/zip")}
        ).json()
        assert [job["filename"] for job in body["jobs"]] == ["ok.txt"]
        assert body["skipped"][0]["name"] == "big.txt"
    clear_dependency_caches()


def _damaged_zip(compression: int) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("good.txt", "Intro\nfine text")
        archive.writestr("bad.txt", "Intro\n" + "broken text " * 200)
    data = bytearray(buffer.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as archive:
        info = archive.getinfo("bad.txt")
    start = info.header_offset + 30 + len(info.filename) + len(info.extra)
    for offset in range(start + 4, start + 40):
        data[offset] ^= 0x5A
    return bytes(data)


@pytest.fixture
def archive_client() -> object:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, make_settings

    clear_dependency_caches()
    app = hermetic_app(make_settings(max_archive_members=2), QdrantClient(":memory:"))
    with TestClient(app) as client:
        yield client
    clear_dependency_caches()


@pytest.mark.parametrize("compression", ["bzip2", "lzma"])
def test_a_damaged_member_is_listed_not_a_500(archive_client: object, compression: str) -> None:
    import zipfile

    from fastapi.testclient import TestClient

    client = archive_client
    assert isinstance(client, TestClient)
    method = zipfile.ZIP_BZIP2 if compression == "bzip2" else zipfile.ZIP_LZMA
    response = client.post(
        "/documents/archive",
        files={"file": ("docs.zip", _damaged_zip(method), "application/zip")},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert [job["filename"] for job in body["jobs"]] == ["good.txt"]
    assert [item["name"] for item in body["skipped"]] == ["bad.txt"]


def test_the_member_cap_counts_documents_not_finder_metadata(archive_client: object) -> None:
    import io
    import zipfile

    from fastapi.testclient import TestClient

    client = archive_client
    assert isinstance(client, TestClient)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in ("a.txt", "b.txt"):
            archive.writestr(f"docs/{name}", "Intro\ntext")
            archive.writestr(f"__MACOSX/docs/._{name}", b"\x00\x05")
        archive.writestr("docs/.DS_Store", b"\x00")
    response = client.post(
        "/documents/archive", files={"file": ("docs.zip", buffer.getvalue(), "application/zip")}
    )
    assert response.status_code == 202, response.text
    assert len(response.json()["jobs"]) == 2


def test_a_zip_is_budgeted_as_an_import_and_the_cli_goes_on_past_a_refused_one(
    tmp_path: object,
) -> None:
    import io
    import os
    import zipfile
    from pathlib import Path

    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from api.request_guard import UPLOAD_OVERHEAD_BYTES, body_limit
    from cli.__main__ import main
    from cli.client import DocragClient
    from tests.routes_http.support import hermetic_app, make_settings

    settings = make_settings(max_upload_bytes=1000, max_import_bytes=100_000)
    assert body_limit("POST", "/documents/archive", settings) == 100_000 + UPLOAD_OVERHEAD_BYTES

    def write_zip(path: Path, members: dict[str, bytes]) -> Path:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        path.write_bytes(buffer.getvalue())
        return path

    folder = Path(str(tmp_path))
    huge = write_zip(folder / "huge.zip", {"x.txt": os.urandom(200_000)})
    small = write_zip(folder / "small.zip", {"a.txt": b"Intro\nalpha"})
    clear_dependency_caches()
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
        out = io.StringIO()
        assert main(["ingest", str(huge), str(small)], client=docrag, out=out) == 1
        assert "1 indexed, 1 failed" in out.getvalue()
    clear_dependency_caches()


@pytest.mark.parametrize(
    ("name", "skipped"),
    [
        ("notes/.obsidian/templates.md", True),
        (".git/HEAD.txt", True),
        ("a\\.trash\\old.md", True),
        ("__MACOSX/a.md", True),
        ("notes/.hidden.md", True),
        ("./notes/a.md", False),
        ("notes/v1.2/a.md", False),
    ],
)
def test_a_zips_hidden_folders_are_left_out(name: str, skipped: bool) -> None:
    assert _silently_skipped(zipfile.ZipInfo(name)) is skipped

"""A document given another name keeps its text, tags, history and source; a rename that
can't finish leaves the document as it was, or both, never neither."""

from __future__ import annotations

import errno
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import api.rename
from api.dependencies import (
    clear_dependency_caches,
    get_schedule_store,
    get_url_refresh_state_store,
)
from api.ingestion import ingest_sequencer
from api.raw_documents import RawDocumentStore
from api.repository import DocumentMetadata, VectorRepository
from api.scheduled_questions import ScheduleStore
from api.url_refresh_state import RefreshState
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_for_job

TEXT = b"# Leave\n\nParental leave is sixteen weeks.\n"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(
        raw_document_dir=str(tmp_path / "originals"),
        raw_document_versions=3,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    schedules = ScheduleStore(str(tmp_path / "schedules.db"), max_per_workspace=10)
    app.dependency_overrides[get_schedule_store] = lambda: schedules
    with TestClient(app) as test_client:
        yield test_client
    monkeypatch.undo()
    clear_dependency_caches()


def rename(client: TestClient, old: str, new: str) -> dict[str, Any]:
    accepted = client.post(f"/documents/{old}/rename", json={"new_name": new})
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["filename"] == new
    return wait_for_job(client, accepted.json()["job_id"])


def names(client: TestClient) -> list[str]:
    listed: list[str] = client.get("/documents").json()["filenames"]
    return sorted(listed)


def test_a_renamed_document_keeps_what_belongs_to_it(client: TestClient) -> None:
    upload_and_wait(client, "leave.md", b"# Leave\n\nParental leave was twelve weeks.\n")
    upload_and_wait(client, "leave.md", TEXT)
    client.patch("/documents/leave.md/tags", json={"tags": ["hr"]})
    before = client.get("/documents").json()["uploaded_ats"]["leave.md"]

    job = rename(client, "leave.md", "policies/parental-leave.md")

    assert job["state"] == "done" and not job["result"]["warnings"], job
    assert names(client) == ["policies/parental-leave.md"]
    listing = client.get("/documents").json()
    assert listing["tags"]["policies/parental-leave.md"] == ["hr"]
    assert listing["uploaded_ats"]["policies/parental-leave.md"] == before
    new = "/documents/policies/parental-leave.md"
    assert client.get(f"{new}/original").content == TEXT
    versions = client.get(f"{new}/versions").json()["versions"]
    assert len(versions) == 1
    assert client.get("/documents/leave.md/original").status_code == 404
    assert client.get("/documents/leave.md/versions").json().get("versions", []) == []
    found = client.post("/search", json={"query": "parental leave weeks"}).json()
    assert {hit["filename"] for hit in found["results"]} == {"policies/parental-leave.md"}
    assert not ingest_sequencer.in_flight()


@pytest.mark.parametrize(
    ("new", "status", "said"),
    [
        ("leave.md", 409, "already has that name"),
        ("other.md", 409, "already a document"),
        ("Leave.md", 409, "letter case"),
        ("leave.txt", 400, ".md"),
        ("../leave2.md", 400, "not valid"),
        ("other.md/leave.md", 409, "folder"),
    ],
)
def test_a_name_that_cant_be_taken_changes_nothing(
    client: TestClient, new: str, status: int, said: str
) -> None:
    upload_and_wait(client, "leave.md", TEXT)
    upload_and_wait(client, "other.md", b"# Other\n\nOther text.\n")
    refused = client.post("/documents/leave.md/rename", json={"new_name": new})
    assert refused.status_code == status, refused.text
    assert said in refused.json()["detail"]
    assert names(client) == ["leave.md", "other.md"]
    assert not ingest_sequencer.in_flight()


def test_what_cant_be_renamed_is_said(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body = {"new_name": "new.md"}
    assert client.post("/documents/none.md/rename", json=body).status_code == 404
    upload_and_wait(client, "leave.md", TEXT)
    (tmp_path / "originals" / "leave.md").write_bytes(b"# Leave\n\nAn older text.\n")
    assert "Upload the current file" in client.post("/documents/leave.md/rename", json=body).text
    (tmp_path / "originals" / "leave.md").unlink()
    assert client.post("/documents/leave.md/rename", json=body).status_code == 404

    real = VectorRepository.document_metadata

    def watched(self: VectorRepository, settings: Any, name: str) -> DocumentMetadata | None:
        import dataclasses

        meta = real(self, settings, name)
        return dataclasses.replace(meta, watched_from="/docs") if meta else None

    monkeypatch.setattr(VectorRepository, "document_metadata", watched)
    refused = client.post("/documents/leave.md/rename", json=body)
    assert refused.status_code == 409 and "watched folder" in refused.text


def test_a_full_disk_leaves_the_document_under_its_name(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    upload_and_wait(client, "leave.md", TEXT)

    def full(self: RawDocumentStore, filename: str, content: bytes) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(RawDocumentStore, "save", full)
    job = rename(client, "leave.md", "new.md")
    assert job["state"] == "failed" and "keeps its name" in job["error"]
    assert names(client) == ["leave.md"]
    assert client.get("/documents/leave.md/original").content == TEXT
    assert not ingest_sequencer.in_flight()


@pytest.mark.parametrize("step", ["delete_filename", "set_tags", "move_versions"])
def test_a_failure_half_way_leaves_both(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    upload_and_wait(client, "leave.md", TEXT)
    client.patch("/documents/leave.md/tags", json={"tags": ["hr"]})

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("connection lost")

    if step == "set_tags":  # reached only when they were changed meanwhile
        monkeypatch.setattr(api.rename._Move, "_bring_changes", broken)
    else:
        monkeypatch.setattr(
            RawDocumentStore if step == "move_versions" else VectorRepository, step, broken
        )
    job = rename(client, "leave.md", "new.md")
    assert job["state"] == "failed" and "both are there" in job["error"]
    assert "connection lost" not in job["error"]
    assert names(client) == ["leave.md", "new.md"]
    for name in ("leave.md", "new.md"):
        assert client.get(f"/documents/{name}/original").content == TEXT
    assert not ingest_sequencer.in_flight()


def test_changes_made_during_the_rename_are_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tags set, and a new upload sent, while the new name was being indexed."""

    upload_and_wait(client, "leave.md", TEXT)
    real = api.rename._Move._replace_old

    def tagged_first(self: api.rename._Move, digest: str) -> list[str]:
        client.patch("/documents/leave.md/tags", json={"tags": ["late"]})
        return real(self, digest)

    monkeypatch.setattr(api.rename._Move, "_replace_old", tagged_first)
    assert rename(client, "leave.md", "new.md")["state"] == "done"
    assert client.get("/documents").json()["tags"]["new.md"] == ["late"]

    def uploaded_first(self: api.rename._Move, digest: str) -> list[str]:
        upload_and_wait(client, "new.md", b"# Leave\n\nTwenty weeks now.\n")
        return real(self, digest)

    monkeypatch.setattr(api.rename._Move, "_replace_old", uploaded_first)
    job = rename(client, "new.md", "newer.md")
    assert job["state"] == "done" and "Both are kept" in job["result"]["warnings"][0]
    assert names(client) == ["new.md", "newer.md"]
    assert b"Twenty" in client.get("/documents/new.md/original").content


def test_nothing_else_of_the_name_starts_meanwhile(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    upload_and_wait(client, "leave.md", TEXT)
    seen: list[int] = []
    real = api.rename._Move._replace_old

    def busy(self: api.rename._Move, digest: str) -> list[str]:
        for name, new in (("leave.md", "x.md"), ("new.md", "y.md")):
            again = client.post(f"/documents/{name}/rename", json={"new_name": new})
            seen.append(again.status_code)
        seen.append(client.post("/documents/leave.md/reindex").status_code)
        return real(self, digest)

    monkeypatch.setattr(api.rename._Move, "_replace_old", busy)
    assert rename(client, "leave.md", "new.md")["state"] == "done"
    assert seen == [409, 409, 409]


def test_schedules_and_refresh_times_follow(client: TestClient, tmp_path: Path) -> None:
    upload_and_wait(client, "leave.md", TEXT)
    store = ScheduleStore(str(tmp_path / "schedules.db"), max_per_workspace=10)
    made = store.add(
        workspace="", question="How long?", every_hours=24, created_by="x", filenames=["leave.md"]
    )
    moment = store.note_documents("", {"leave.md": "hash"})
    collection = make_settings().qdrant_collection
    states = get_url_refresh_state_store()
    states.record(collection, "leave.md", RefreshState(1.0, "unchanged", 0, 2.0))
    assert rename(client, "leave.md", "new.md")["state"] == "done"

    after = store.get(made.id)
    assert after is not None and after.filenames == ("new.md",)
    # The same document: nothing was added, and nothing went.
    store.note_documents("", {"new.md": "hash"})
    assert store.changed_since("", moment) == frozenset()
    assert set(states.get_all(collection)) == {"new.md"}


def test_the_command_line_renames_and_waits(client: TestClient) -> None:
    from cli.client import DocragClient
    from tests.test_cli import run

    upload_and_wait(client, "leave.md", TEXT)
    code, out = run(
        DocragClient("http://testserver", "", http=client), "rename", "leave.md", "b.md"
    )
    assert (code, out) == (0, "ok    b.md\n")
    assert names(client) == ["b.md"]


def test_register_rows_follow(client: TestClient, tmp_path: Path) -> None:
    """The passages are the same: nothing is read again, and the row keeps its values."""

    from api.dependencies import get_register_store
    from api.extraction import ExtractedValue, ExtractionField, ExtractionRow
    from api.registers import RegisterStore

    store = RegisterStore(str(tmp_path / "registers.db"))
    app: Any = client.app
    app.dependency_overrides[get_register_store] = lambda: store
    upload_and_wait(client, "leave.md", TEXT)
    sha = client.get("/documents").json()["content_sha256s"]["leave.md"]
    row = ExtractionRow("leave.md", values=[ExtractedValue("Weeks", "found", "16")], content=sha)
    kept = store.add(
        workspace="",
        name="Leave",
        fields=[ExtractionField("Weeks", "")],
        created_by="x",
        filenames=["leave.md", "other.md"],
        rows=[row],
    )
    assert rename(client, "leave.md", "new.md")["state"] == "done"
    after = client.get(f"/registers/{kept.id}").json()
    assert after["register_info"]["filenames"] == ["new.md", "other.md"]
    assert [(each["filename"], each["state"]) for each in after["rows"]] == [("new.md", "read")]
    assert after["rows"][0]["values"][0]["value"] == "16"

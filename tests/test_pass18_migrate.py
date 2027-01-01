"""Pass 18: the whole server as one bundle (docrag migrate pack / unpack)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from api.migrate import MIGRATE_VERSION, can_use_snapshot, embedding_setup
from tests.factories import make_test_settings
from tests.helpers.servers import packed_server, running_server
from tests.routes_http.support import wait_until


def test_a_bundle_holds_every_workspace_and_unpacks_on_a_fresh_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = packed_server(tmp_path, monkeypatch)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["migrate_version"] == MIGRATE_VERSION
        assert [w["name"] for w in manifest["workspaces"]] == ["default", "legal"]
        # The embedded Qdrant of tests makes no snapshots: originals only.
        assert [w["snapshot"] for w in manifest["workspaces"]] == [None, None]
        assert manifest["workspaces"][1]["settings"] == {"rerank_min_score": 0.3}
        assert "workspaces/legal/backup.zip" in archive.namelist()

    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "new-raw"), workspaces_enabled=True
    ) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        assert started.status_code == 202, started.text
        assert started.json()["workspaces"] == ["default", "legal"]
        import_id = started.json()["import_id"]
        wait_until(lambda: new.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = new.get(f"/documents/imports/{import_id}").json()
        assert (status["kind"], status["state"], status["queued"]) == ("migrate", "done", 2)
        assert any("indexed from its originals" in note for note in status["problems"])

        wait_until(lambda: new.get("/documents").json()["filenames"] == ["a.txt"])
        assert new.get("/documents").json()["tags"] == {"a.txt": ["hr"]}
        legal = {"X-Workspace": "legal"}
        assert new.get("/workspaces").json()["workspaces"] == ["legal"]
        wait_until(
            lambda: new.get("/documents", headers=legal).json()["filenames"] == ["contract.txt"]
        )
        own = new.get("/workspaces/legal/settings").json()
        assert own["settings"]["rerank_min_score"] == 0.3
        assert new.get("/documents/contract.txt/original", headers=legal).content == (
            b"Intro\nthe contract"
        )


def test_a_workspace_is_left_out_where_workspaces_are_off_and_a_bad_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = packed_server(tmp_path, monkeypatch)
    with running_server(monkeypatch) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        import_id = started.json()["import_id"]
        wait_until(lambda: new.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = new.get(f"/documents/imports/{import_id}").json()
        assert status["failed"] == 1
        assert any("workspaces are off here" in note for note in status["problems"])
        wait_until(lambda: new.get("/documents").json()["filenames"] == ["a.txt"])

        not_zip = new.post("/admin/migrate/import", files={"file": ("x.zip", b"nope")})
        assert not_zip.status_code == 400
        plain = io.BytesIO()
        with zipfile.ZipFile(plain, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"manifest_version": 1, "documents": []}))
        backup = new.post("/admin/migrate/import", files={"file": ("b.zip", plain.getvalue())})
        assert backup.status_code == 400 and "migration manifest" in backup.json()["detail"]


def test_a_snapshot_is_used_only_for_the_same_embedding_setup_into_an_empty_workspace() -> None:
    settings = make_test_settings()
    manifest = {"embedding": embedding_setup(settings)}
    assert can_use_snapshot(manifest, settings, 0) is None
    assert "already holds documents" in str(can_use_snapshot(manifest, settings, 3))
    other = settings.model_copy(update={"embedding_model_tag": "another-model-v2"})
    assert "embedding setup" in str(can_use_snapshot(manifest, other, 0))

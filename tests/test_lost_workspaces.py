"""A workspace whose collection is gone while its originals are kept (a wiped Qdrant):
reported, and rebuilt when asked (api/lost_index.py)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import lost_index
from api.dependencies import clear_dependency_caches, get_workspace_settings_store
from api.glossary import forget_glossary_stores
from api.keys import key_table
from api.raw_documents import RawDocumentStore
from api.startup import recovery
from api.workspaces import list_workspaces, settings_for
from tests.routes_http.support import hermetic_app, upload_and_wait, wait_until
from tests.routes_http.support import make_settings as route_settings
from tests.test_cli import run
from tests.test_import_feed import Server

LEGAL = {"X-Workspace": "legal"}
PARTS = ("settings", "glossary")
OWN_SETTINGS = {"max_context_chunks": 3}


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    clear_dependency_caches()
    yield Server(tmp_path, monkeypatch, workspaces_enabled=True)
    monkeypatch.undo()
    clear_dependency_caches()


def _fill(client: TestClient) -> None:
    for name in ("legal", "empty"):
        assert client.post("/workspaces", json={"name": name}).status_code == 201
    upload_and_wait(client, "home.txt", b"Intro\nat home")
    for n in range(3):
        upload_and_wait(client, f"{n}.txt", f"Intro\ncontract {n}".encode(), headers=LEGAL)


def _wipe(server: Server) -> None:
    for collection in server.qdrant.get_collections().collections:
        server.qdrant.delete_collection(collection.name)


def _wait_for(client: TestClient, import_id: str, headers: dict[str, str]) -> dict[str, Any]:
    path = f"/documents/imports/{import_id}"
    wait_until(lambda: client.get(path, headers=headers).json()["finished_at"], timeout=20)
    status: dict[str, Any] = client.get(path, headers=headers).json()
    return status


def test_a_wiped_workspace_is_reported_and_rebuilt_when_asked(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(recovery, "notify", lambda event, text: sent.append(f"{event} {text}"))
    with server.start() as client:
        _fill(client)
        _wipe(server)
        found = recovery.check_for_lost_index(server.settings)
        assert sorted(found) == ["default", "legal"]  # not the empty one: nothing to lose
        (told,) = [text for text in sent if "'legal'" in text]
        assert "3 stored originals" in told and "docrag rebuild legal" in told
        findings = client.get("/admin/doctor").json()["findings"]
        said = [f["message"] for f in findings if f["subject"] == "Index"]
        assert any("'legal'" in message for message in said) and len(said) == 2
        ready = client.get("/health/ready").json()
        assert sorted(ready["lost_indexes"]) == ["default", "legal"]
        # Looking brought nothing back: only asking does.
        assert "legal" not in list_workspaces(server.qdrant, "api_documents")
        assert client.get("/documents", headers=LEGAL).status_code == 404

        started = client.post("/admin/rebuild", json={"workspace": "legal"})
        assert started.status_code == 202, started.text
        assert started.json()["originals"] == 3
        assert _wait_for(client, started.json()["import_id"], LEGAL)["indexed"] == 3
        listed = client.get("/documents", headers=LEGAL).json()["filenames"]
        assert sorted(listed) == ["0.txt", "1.txt", "2.txt"]
        assert recovery.check_for_lost_index(server.settings) == ["default"]
        # Without a body as before: the request's own workspace.
        started = client.post("/admin/rebuild")
        assert _wait_for(client, started.json()["import_id"], {})["indexed"] == 1
        assert lost_index.still_lost(server.qdrant, server.settings) == []


def test_a_rebuilt_workspace_has_its_settings_and_word_list_again(
    server: Server, tmp_path: Path
) -> None:
    server.settings = server.settings.model_copy(
        update={
            "workspace_settings_path": str(tmp_path / "settings.sqlite3"),
            "glossary_path": str(tmp_path / "words.sqlite3"),
        }
    )
    words = {"entries": [{"term": "NDA", "meaning": "non-disclosure agreement"}]}
    with server.start() as client:
        _fill(client)
        assert client.put("/workspaces/legal/settings", json=OWN_SETTINGS).status_code == 200
        assert client.put("/workspaces/legal/glossary", json=words).status_code == 200
        kept = [client.get(f"/workspaces/legal/{part}").json() for part in PARTS]
    _wipe(server)
    forget_glossary_stores()  # as after a restart: read from their files again
    get_workspace_settings_store.cache_clear()
    with server.start() as client:
        started = client.post("/admin/rebuild", json={"workspace": "legal"}).json()
        _wait_for(client, started["import_id"], LEGAL)
        assert [client.get(f"/workspaces/legal/{part}").json() for part in PARTS] == kept


def test_a_name_with_nothing_kept_is_not_made_into_a_workspace(server: Server) -> None:
    with server.start() as client:
        _fill(client)
        for name, code in (("lgeal", 404), ("../x", 400), ("", 400)):
            answer = client.post("/admin/rebuild", json={"workspace": name})
            assert answer.status_code == code, name
        assert list_workspaces(server.qdrant, "api_documents") == ["empty", "legal"]
        assert not (server.raw / "workspaces" / "lgeal").exists()
        # One that exists is rebuilt as its own header would have it.
        answer = client.post("/admin/rebuild", json={"workspace": "legal"})
        assert (answer.status_code, answer.json()["originals"]) == (202, 0)
        default = client.post("/admin/rebuild", json={"workspace": "default"})
        assert (default.status_code, default.json()["originals"]) == (202, 0)


def test_auto_rebuild_brings_a_wiped_workspace_back(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.settings = server.settings.model_copy(update={"auto_rebuild_lost_index": True})
    with server.start() as client:
        _fill(client)
        _wipe(server)
        assert "legal" in recovery.check_for_lost_index(server.settings)
        wait_until(
            lambda: (
                client.get("/documents", headers=LEGAL).status_code == 200
                and len(client.get("/documents", headers=LEGAL).json()["filenames"]) == 3
            ),
            timeout=20,
        )


def test_a_key_of_other_workspaces_cannot_bring_one_back(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("hr", "hr-key-1", "full", ["default", "empty"])
        + key_table("legal", "legal-key-2", "full", ["default", "legal"])
        + key_table("ops", "ops-key-3", "full", ["*"])
    )
    with server.start() as client:
        _fill(client)
    _wipe(server)
    server.settings = server.settings.model_copy(update={"api_keys_file": str(keys)})
    with server.start() as client:
        body = {"workspace": "legal"}
        # Not even its own, by a key that couldn't have made the workspace.
        for key in ("hr-key-1", "legal-key-2"):
            refused = client.post("/admin/rebuild", json=body, headers={"X-API-Key": key})
            assert refused.status_code == 403, refused.text
        assert "legal" not in list_workspaces(server.qdrant, "api_documents")
        recovery.check_for_lost_index(server.settings)
        # Open to anyone who can reach the port: that something is lost, not what.
        assert client.get("/health/ready").json()["lost_indexes"] == ["(hidden)"]
        ops = {"X-API-Key": "ops-key-3"}

        # By name for a full key, and only what it may use.
        def named(key: str) -> list[tuple[str, int]]:
            answer = client.get("/admin/lost-indexes", headers={"X-API-Key": key}).json()
            return sorted((each["workspace"], each["originals"]) for each in answer["lost"])

        assert named("ops-key-3") == named("legal-key-2")
        assert ("legal", 3) in named("ops-key-3") and "legal" not in dict(named("hr-key-1"))
        assert client.get("/admin/lost-indexes").status_code == 401
        started = client.post("/admin/rebuild", json=body, headers=ops)
        assert (started.status_code, started.json()["originals"]) == (202, 3)
        assert _wait_for(client, started.json()["import_id"], LEGAL | ops)["indexed"] == 3


def test_leftovers_of_other_kinds_are_not_lost_workspaces(tmp_path: Path) -> None:
    server_settings = settings_for(_plain(tmp_path), "")
    client = QdrantClient(":memory:")
    folder = tmp_path / "workspaces"
    (folder / "Not A Name").mkdir(parents=True)
    (folder / "Not A Name" / "a.txt").write_text("x")
    (folder / "only-versions" / ".versions" / "a.txt").mkdir(parents=True)
    (folder / "only-versions" / ".versions" / "a.txt" / "1").write_text("x")
    (folder / "file").write_text("x")
    assert lost_index.lost_workspaces(client, server_settings) == []
    RawDocumentStore(str(folder / "real")).save("a.txt", b"x")
    assert lost_index.lost_workspaces(client, server_settings) == ["real"]
    off = server_settings.model_copy(update={"workspaces_enabled": False})
    assert lost_index.lost_workspaces(client, off) == []


def _plain(tmp_path: Path) -> Any:
    from tests.routes_http.support import make_settings

    return make_settings(raw_document_dir=str(tmp_path), workspaces_enabled=True)


def test_the_cli_names_the_workspace_to_rebuild() -> None:
    from cli.client import DocragClient

    sent: list[bytes] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(202, json={"import_id": None, "originals": 0})

    client = DocragClient("http://test", transport=httpx.MockTransport(answer))
    assert run(client, "rebuild", "legal")[0] == 0
    assert run(client, "rebuild")[0] == 0
    assert json.loads(sent[0]) == {"workspace": "legal"} and sent[1] == b""


def test_a_legacy_workspace_named_default_is_not_deleted_by_that_name() -> None:
    from qdrant_client import models

    from api.workspaces import collection_for

    clear_dependency_caches()
    settings = route_settings(workspaces_enabled=True)
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(settings, qdrant)) as client:
        # Made before "default" was reserved.
        qdrant.create_collection(
            collection_for(str(settings.qdrant_collection), "default"),
            vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE),
        )
        refused = client.delete("/workspaces/default")
        assert refused.status_code == 409
        assert "before the name was reserved" in refused.json()["detail"]
    clear_dependency_caches()

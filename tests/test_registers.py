"""Registers over HTTP (REGISTER_STORE_PATH): keeping an extraction, reading it back,
who may, and what goes with a workspace or a document."""

from __future__ import annotations

import csv
import io
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.audit import set_audit_store
from api.audit_log import AuditLog
from api.dependencies import clear_dependency_caches, get_generator, get_register_store
from api.keys import key_table
from api.request_guard import is_guarded_path, needs_full_key
from api.storage import enabled_store_directories
from tests.factories import make_test_settings
from tests.routes_http.support import FakeGenerator, hermetic_app, make_settings, upload_and_wait

FULL, READ = {"X-API-Key": "full-key"}, {"X-API-Key": "read-key"}
LEGAL = {"X-API-Key": "legal-key"}
FIELDS = [{"name": "rent", "description": "the monthly rent"}, {"name": "start"}]
A = b"# Terms\nThe rent is 4,500 EUR. It starts 1 March 2026."
B = b"# Terms\nThe rent is 900 EUR."


class LeaseReader(FakeGenerator):
    """Answers with what the document in the prompt says; cites it, but for b.md's rent."""

    def __init__(self) -> None:
        super().__init__()
        self.read: list[str] = []

    def complete(self, messages: Sequence[Any], settings: Any) -> str:
        prompt = messages[-1]["content"]
        self.read.append(prompt.split("Document: ")[1].split("\n")[0])
        if "4,500 EUR" in prompt:
            return "rent: 4,500 EUR [1]\nstart: 1 March 2026 [1]"
        return "rent: =900 EUR\nstart: NOT FOUND"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    yield from _client(tmp_path, monkeypatch)


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> Iterator[Any]:
    clear_dependency_caches()
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("boss", FULL["X-API-Key"], "full", ["*"])
        + key_table("bob", READ["X-API-Key"], "read", ["default"])
        + key_table("carol", LEGAL["X-API-Key"], "full", ["legal"])
    )
    given: dict[str, Any] = {
        "register_store_path": str(tmp_path / "registers.db"),
        "extraction_enabled": True,
        "workspaces_enabled": True,
        "api_keys_file": str(keys),
    }
    settings = make_settings(**(given | overrides))
    reader = LeaseReader()
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: reader
    with TestClient(app) as client:
        client.settings = settings  # type: ignore[attr-defined]
        client.reader = reader  # type: ignore[attr-defined]
        yield client
    clear_dependency_caches()


def _extract(client: Any, filenames: list[str], headers: dict[str, str] = FULL) -> str:
    started = client.post(
        "/extractions", json={"fields": FIELDS, "filenames": filenames}, headers=headers
    )
    assert started.status_code == 202, started.text
    extraction_id: str = started.json()["extraction_id"]
    for _ in range(200):
        body = client.get(f"/extractions/{extraction_id}", headers=headers).json()
        if body["state"] == "done":
            return extraction_id
        time.sleep(0.05)
    raise AssertionError("the extraction never finished")


def _keep(client: Any, headers: dict[str, str] = FULL, **scope: Any) -> dict[str, Any]:
    upload_and_wait(client, "a.md", A, headers=headers)
    upload_and_wait(client, "b.md", B, headers=headers)
    body = {"name": " Leases ", "extraction_id": _extract(client, ["a.md", "b.md"], headers)}
    made = client.post("/registers", json=body | scope, headers=headers)
    assert made.status_code == 201, made.text
    register: dict[str, Any] = made.json()
    return register


def _page(client: Any, register: dict[str, Any], **params: Any) -> dict[str, Any]:
    answer = client.get(f"/registers/{register['id']}", params=params, headers=READ)
    assert answer.status_code == 200, answer.text
    page: dict[str, Any] = answer.json()
    return page


def test_an_extraction_is_kept_with_where_each_value_was_read(client: Any) -> None:
    register = _keep(client)
    assert (register["name"], register["created_by"]) == ("Leases", "boss")
    assert register["fields"] == [*FIELDS[:1], {"name": "start", "description": ""}]
    assert (register["filenames"], register["all_documents"]) == (["a.md", "b.md"], False)
    assert (register["documents"], register["waiting"], register["failed"]) == (2, 0, 0)
    assert client.get("/registers", headers=READ).json()["registers"] == [register]

    page = _page(client, register)
    first, second = page["rows"]
    assert (page["total"], page["uncertain"]) == (2, 0)
    assert first["state"] == "read" and len(first["content_sha256"]) == 64
    rent, start = first["values"]
    assert (rent["status"], rent["value"], start["value"]) == ("found", "4,500 EUR", "1 March 2026")
    (source,) = rent["sources"]
    assert source["chunk_id"] and source["page"] == 1
    assert "4,500 EUR" in source["quotes"][0]
    assert [value["status"] for value in second["values"]] == ["unsupported", "not_found"]
    # Nothing was read again, and the passages' text isn't kept.
    assert client.reader.read == ["a.md", "b.md"]
    assert "text" not in source


def test_filtered_sorted_and_paged(client: Any) -> None:
    register = _keep(client)
    page = _page(client, register, filter=["rent >= 4,000 EUR", "start < 2026-04-01"])
    # b.md's rent cites nothing and it names no start: kept, and marked.
    assert [(row["filename"], row["uncertain"]) for row in page["rows"]] == [
        ("a.md", []),
        ("b.md", ["rent", "start"]),
    ]
    assert (page["total"], page["uncertain"]) == (2, 1)
    assert [
        row["filename"] for row in _page(client, register, filter="rent < 100 EUR")["rows"]
    ] == ["b.md"]
    by_start = _page(client, register, sort="START", descending=True)
    assert [row["filename"] for row in by_start["rows"]] == ["a.md", "b.md"]
    second = _page(client, register, offset=1, limit=1)
    assert [row["filename"] for row in second["rows"]] == ["b.md"] and second["total"] == 2
    path = f"/registers/{register['id']}"
    for bad in ({"filter": "rent"}, {"filter": "deposit = 5"}, {"sort": "deposit"}, {"limit": 0}):
        assert client.get(path, params=bad, headers=READ).status_code == 422


def test_the_csv_is_harmless_to_a_spreadsheet_and_says_what_is_unsure(client: Any) -> None:
    register = _keep(client)
    answer = client.get(
        f"/registers/{register['id']}/csv", params={"filter": "rent > 5,000 EUR"}, headers=READ
    )
    assert answer.headers["content-type"].startswith("text/csv")
    assert "Leases.csv" in answer.headers["content-disposition"]
    header, row = csv.reader(io.StringIO(answer.text))
    assert header == ["document", "rent", "start", "rent (source)", "start (source)", "note"]
    assert row == ["b.md", "'=900 EUR", "", "no source cited", "not found", "not compared: rent"]


def test_a_changed_document_is_marked_and_a_deleted_one_is_gone(client: Any) -> None:
    register = _keep(client)
    upload_and_wait(client, "a.md", A.replace(b"4,500", b"5,100"), headers=FULL)
    changed = _page(client, register, filter="rent >= 9,999 EUR")
    assert [(row["filename"], row["state"]) for row in changed["rows"]] == [
        ("a.md", "changed"),
        ("b.md", "read"),
    ]
    assert changed["register_info"]["waiting"] == 1

    assert client.delete("/documents/a.md", headers=FULL).status_code == 200
    assert [row["filename"] for row in _page(client, register)["rows"]] == ["b.md"]
    store = get_register_store(client.settings)
    assert store is not None and set(store.rows(register["id"])) == {"b.md"}


def test_a_tag_or_every_document_can_be_covered(client: Any) -> None:
    client.patch("/documents/a.md/tags", json={"tags": ["lease"]}, headers=FULL)
    everything = _keep(client, all_documents=True)
    assert (everything["filenames"], everything["all_documents"]) == (None, True)
    upload_and_wait(client, "new.md", B, headers=FULL)
    client.patch("/documents/new.md/tags", json={"tags": ["lease"]}, headers=FULL)
    rows = _page(client, everything)["rows"]
    assert [(row["filename"], row["state"]) for row in rows] == [
        ("a.md", "read"),
        ("b.md", "read"),
        ("new.md", "waiting"),
    ]
    tagged = client.post(
        "/registers",
        json={"name": "T", "extraction_id": _extract(client, ["a.md"]), "tags": ["lease"]},
        headers=FULL,
    ).json()
    assert [row["filename"] for row in _page(client, tagged)["rows"]] == ["new.md"]
    both = {"name": "T", "extraction_id": "x", "tags": ["lease"], "all_documents": True}
    assert client.post("/registers", json=both, headers=FULL).status_code == 422


def test_renamed_and_deleted_each_with_an_audit_event(client: Any, tmp_path: Path) -> None:
    log = AuditLog(str(tmp_path / "audit.db"), 100)
    set_audit_store(log)
    register = _keep(client)
    path = f"/registers/{register['id']}"
    renamed = client.patch(path, json={"name": "Shop leases"}, headers=FULL)
    assert renamed.json()["name"] == "Shop leases"
    assert client.patch(path, json={"name": "  "}, headers=FULL).status_code == 422
    assert client.delete(path, headers=FULL).status_code == 204
    assert client.get(path, headers=FULL).status_code == 404
    store = get_register_store(client.settings)
    assert store is not None and store.rows(register["id"]) == {}
    events = [entry.event for entry in log.recent(None)]
    assert {"register.create", "register.rename", "register.delete"} <= set(events)
    set_audit_store(None)


def test_who_may_do_what(client: Any) -> None:
    register = _keep(client)
    path = f"/registers/{register['id']}"
    for method, url in (("POST", "/registers"), ("PATCH", path), ("DELETE", path)):
        body = {"name": "X", "extraction_id": "x"}
        assert client.request(method, url, json=body).status_code == 401
        assert client.request(method, url, json=body, headers=READ).status_code == 403
        assert needs_full_key(method, url)
    for url in ("/registers", path, f"{path}/csv"):
        assert client.get(url).status_code == 401
        assert client.get(url, headers=READ).status_code == 200
        assert is_guarded_path(url) and not needs_full_key("GET", url)
    # Another workspace's key sees none of it, and finds nothing by its id.
    assert client.get("/registers", headers=LEGAL).status_code == 403
    client.post("/workspaces", json={"name": "legal"}, headers=FULL)
    legal = LEGAL | {"X-Workspace": "legal"}
    assert client.get("/registers", headers=legal).json() == {"registers": []}
    for method, url in (("GET", path), ("GET", f"{path}/csv"), ("DELETE", path)):
        assert client.request(method, url, headers=legal).status_code == 404
    assert client.get(path, headers=READ).status_code == 200


def test_deleting_a_workspace_deletes_its_registers(client: Any) -> None:
    client.post("/workspaces", json={"name": "legal"}, headers=FULL)
    legal = FULL | {"X-Workspace": "legal"}
    register = _keep(client, legal)
    for name in ("a.md", "b.md"):
        client.delete(f"/documents/{name}", headers=legal)
    assert client.delete("/workspaces/legal", headers=FULL).status_code == 200
    store = get_register_store(client.settings)
    assert store is not None
    assert store.of_workspace("legal") == [] and store.rows(register["id"]) == {}


def test_only_a_finished_extraction_and_only_so_many(client: Any) -> None:
    unknown = {"name": "X", "extraction_id": "nothing"}
    assert client.post("/registers", json=unknown, headers=FULL).status_code == 404
    from api.routes import extraction

    job = extraction.extraction_store().add(str(client.settings.qdrant_collection), ["a.md"])
    assert job is not None
    running = client.post("/registers", json=unknown | {"extraction_id": job.id}, headers=FULL)
    assert running.status_code == 409 and "still running" in running.json()["detail"]
    # Stopped: kept, the server would go on reading what its user had it leave.
    for state in ("cancelled", "failed"):
        job.state = state
        stopped = client.post("/registers", json=unknown | {"extraction_id": job.id}, headers=FULL)
        assert stopped.status_code == 409 and "didn't finish" in stopped.json()["detail"]
    extraction.extraction_store().discard(job.id)

    store = get_register_store(client.settings)
    assert store is not None
    for number in range(50):
        store.add(workspace="", name=str(number), fields=[], created_by="x")
    body = {"name": "X", "extraction_id": _extract(client, ["nope.md"])}
    full = client.post("/registers", json=body, headers=FULL)
    assert full.status_code == 409 and "already has 50" in full.json()["detail"]


def test_a_failing_register_file_does_not_fail_a_delete(
    client: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _keep(client)
    store = get_register_store(client.settings)

    def broken(*_: Any) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(store, "forget_document", broken)
    assert client.delete("/documents/a.md", headers=FULL).status_code == 200
    assert "registers" in caplog.text


def test_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    off = make_test_settings()
    assert get_register_store(off) is None
    on = make_test_settings(register_store_path=str(tmp_path / "r.db"))
    assert "REGISTER_STORE_PATH" in [name for name, _ in enabled_store_directories(on)]
    for client in _client(tmp_path, monkeypatch, register_store_path=""):
        assert client.get("/registers", headers=FULL).status_code == 404
        assert client.get("/config").json()["registers_enabled"] is False

"""Registers in backups and moves (api/register_backup.py): with their rows, once, and
never over one that is here."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import registers as registers_module
from api.dependencies import clear_dependency_caches, get_generator, get_register_store
from api.extraction import ExtractionField
from api.register_backup import MEMBER, register_lines, restore_registers
from api.registers import Register, RegisterStore, StoredRow
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_until
from tests.test_registers import A, B, LeaseReader

LEGAL = {"X-Workspace": "legal"}


@contextmanager
def server(folder: Path, **overrides: Any) -> Iterator[tuple[TestClient, LeaseReader]]:
    clear_dependency_caches()
    given = {
        "raw_document_dir": str(folder / "raw"),
        "register_store_path": str(folder / "registers.db"),
        "extraction_enabled": True,
        "workspaces_enabled": True,
    }
    settings = make_settings(**(given | overrides))
    reader = LeaseReader()
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: reader
    # Where the originals' store reads its folder from.
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("api.dependencies.get_app_settings", lambda: settings)
        with TestClient(app) as client:
            client.settings = settings  # type: ignore[attr-defined]
            yield client, reader
    clear_dependency_caches()


def keep_leases(client: TestClient, headers: dict[str, str] | None = None) -> str:
    """Two leases and a register of them, as the extraction dialog makes one."""

    for name, text in (("a.md", A), ("b.md", B)):
        upload_and_wait(client, name, text, headers=headers)
    body = {"fields": [{"name": "rent"}, {"name": "start"}], "filenames": ["a.md", "b.md"]}
    extraction = client.post("/extractions", json=body, headers=headers).json()["extraction_id"]
    at = f"/extractions/{extraction}"
    wait_until(lambda: client.get(at, headers=headers).json()["state"] == "done")
    body = {"name": "Leases", "extraction_id": extraction, "all_documents": True}
    made = client.post("/registers", json=body, headers=headers)
    assert made.status_code == 201, made.text
    register_id: str = made.json()["id"]
    return register_id


def registers(client: TestClient, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = client.get("/registers", headers=headers).json()["registers"]
    return found


def rows(client: TestClient, register: str, headers: dict[str, str] | None = None) -> Any:
    return client.get(f"/registers/{register}", headers=headers).json()["rows"]


def backup_of(client: TestClient, headers: dict[str, str] | None = None) -> bytes:
    return client.get("/export", headers=headers).content


def restore(
    client: TestClient, backup: bytes, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    files = {"file": ("b.zip", backup, "application/zip")}
    done: dict[str, Any] = client.post("/import", files=files, headers=headers).json()
    for job in done["jobs"]:
        at = f"/documents/jobs/{job['job_id']}"
        wait_until(lambda at=at: client.get(at, headers=headers).json()["state"] == "done")
    return done


def test_a_backup_puts_a_register_back_with_its_rows(tmp_path: Path) -> None:
    with server(tmp_path / "old") as (old, _):
        register = keep_leases(old)
        (before,), values = registers(old), rows(old, register)
        backup = backup_of(old)
    with server(tmp_path / "new") as (new, reader):
        assert restore(new, backup)["registers_restored"] == 1
        # As it was, each value with the passage it was read from, and nothing read again.
        assert registers(new) == [before]
        assert rows(new, register) == values
        assert [row["state"] for row in values] == ["read", "read"]
        assert reader.read == []

        # Renamed and read on since: a second restore neither doubles nor overwrites it.
        new.patch(f"/registers/{register}", json={"name": "Our leases"})
        assert restore(new, backup)["registers_restored"] == 0
        assert [each["name"] for each in registers(new)] == ["Our leases"]


def test_into_another_workspace_of_the_same_server_it_is_a_copy_of_its_own(tmp_path: Path) -> None:
    with server(tmp_path) as (client, _):
        register = keep_leases(client)
        backup = backup_of(client)
        client.post("/workspaces", json={"name": "legal"})
        assert restore(client, backup, LEGAL)["registers_restored"] == 1
        assert restore(client, backup, LEGAL)["registers_restored"] == 0
        (copy,) = registers(client, LEGAL)
        assert copy["id"] != register
        assert [row["state"] for row in rows(client, copy["id"], LEGAL)] == ["read", "read"]

        # And back again: the first workspace has it already.
        assert restore(client, backup_of(client, LEGAL))["registers_restored"] == 0
        client.delete(f"/registers/{copy['id']}", headers=LEGAL)
        assert [each["id"] for each in registers(client)] == [register]
        assert len(rows(client, register)) == 2


def test_a_move_takes_every_workspaces_registers(tmp_path: Path) -> None:
    with server(tmp_path / "old") as (old, _):
        old.post("/workspaces", json={"name": "legal"})
        ids = [keep_leases(old), keep_leases(old, LEGAL)]
        bundle = old.get("/admin/migrate/export").content

    def unpack(client: TestClient) -> list[str]:
        files = {"file": ("bundle.zip", bundle)}
        started = client.post("/admin/migrate/import", files=files).json()["import_id"]
        at = f"/documents/imports/{started}"
        wait_until(lambda: client.get(at).json()["finished_at"])
        notes: list[str] = client.get(at).json()["problems"]
        return notes

    with server(tmp_path / "new") as (new, _):
        unpack(new)
        assert [registers(new)[0]["id"], registers(new, LEGAL)[0]["id"]] == ids
        assert any("legal: kept the 1 register" in note for note in unpack(new))
    with server(tmp_path / "off", register_store_path="") as (off, _):
        assert any("REGISTER_STORE_PATH" in note for note in unpack(off))


def test_originals_put_straight_back_bring_the_registers_too(tmp_path: Path) -> None:
    """A bundle whose index came back from its snapshot restores no document."""

    from api.migrate import store_originals

    with server(tmp_path / "old") as (old, _):
        register = keep_leases(old)
        backup = tmp_path / "b.zip"
        backup.write_bytes(backup_of(old))
    store, notes = RegisterStore(str(tmp_path / "new.db")), []
    for _ in range(2):
        store_originals(backup, None, 1 << 20, None, "team", registers=store, notes=notes)
    assert [each.id for each in store.of_workspace("team")] == [register]
    assert set(store.rows(register)) == {"a.md", "b.md"}
    assert notes == ["kept the 1 register it already has here"]


def _archive(*lines: object) -> zipfile.ZipFile:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        text = "\n".join(each if isinstance(each, str) else json.dumps(each) for each in lines)
        archive.writestr(MEMBER, text + "\n")
    return zipfile.ZipFile(held)


def _lines(tmp_path: Path, name: str = "one", count: int = 1) -> list[dict[str, Any]]:
    store = RegisterStore(str(tmp_path / f"{name}.db"))
    for number in range(count):
        store.put_back(
            Register(
                id=f"{number:016x}",
                workspace="",
                name=f"{name} {number}",
                fields=(ExtractionField("rent"),),
                filenames=None,
                tags=("lease",),
                created_at=float(number),
                created_by="boss",
            ),
            [
                StoredRow("a.md", "abc", ({"field": "rent", "status": "found", "value": "9 EUR"},)),
                StoredRow("b.md", "def", (), failures=3, error="no"),
            ],
        )
    return [json.loads(line) for line in register_lines(store, "")]


def test_lines_nobody_wrote_are_left_out(tmp_path: Path) -> None:
    register, row = _lines(tmp_path)  # b.md, never read, has none
    bad_id = {"register": {**register["register"], "id": "../x"}}
    other_field = {"row": {**row["row"], "values": [{"field": "x", "status": "found"}]}}
    archive = _archive(
        row, "not json", "[1]", bad_id, row, register, {"row": 3}, other_field, "9" * 2_000_000, row
    )
    store = RegisterStore(str(tmp_path / "new.db"))
    done = restore_registers(archive, archive.getinfo(MEMBER), store, "team")
    assert (done.restored, done.kept, done.left_out) == (1, 0, 1)
    (kept,) = store.of_workspace("team")
    assert (kept.name, kept.tags, kept.created_by) == ("one 0", ("lease",), "boss")
    assert list(store.rows(kept.id)) == ["a.md"]


def test_a_full_workspace_takes_no_more(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _lines(tmp_path, count=4)
    monkeypatch.setattr(registers_module, "MAX_REGISTERS_PER_WORKSPACE", 3)
    archive = _archive(*lines)
    store = RegisterStore(str(tmp_path / "new.db"))
    done = restore_registers(archive, archive.getinfo(MEMBER), store, "")
    assert (done.restored, done.left_out) == (3, 1)
    assert "left out 1 register" in done.notes()[0]


def test_a_register_cut_off_half_way_is_not_taken_for_the_whole(tmp_path: Path) -> None:
    store = RegisterStore(str(tmp_path / "r.db"))
    register = Register("0" * 16, "", "x", (ExtractionField("rent"),), None, (), 1.0, "boss")
    value = ({"field": "rent", "status": "found"},)

    def damaged() -> Iterator[StoredRow]:
        yield StoredRow("a.md", "abc", value)
        raise zipfile.BadZipFile("crc")

    with pytest.raises(zipfile.BadZipFile):
        store.put_back(register, damaged())
    assert store.of_workspace("") == []
    assert store.put_back(register, [StoredRow("a.md", "abc", value)])
    assert list(store.rows(register.id)) == ["a.md"]


def test_a_backup_without_registers_is_as_before(tmp_path: Path) -> None:
    with server(tmp_path) as (client, _):
        upload_and_wait(client, "a.md", A)
        assert get_register_store(client.settings) is not None  # type: ignore[attr-defined]
        with zipfile.ZipFile(io.BytesIO(backup_of(client))) as archive:
            assert MEMBER not in archive.namelist()

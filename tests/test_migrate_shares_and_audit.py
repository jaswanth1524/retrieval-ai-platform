"""Shares and the audit log in a migration bundle."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from api.audit_log import AuditLog
from api.dependencies import get_audit_log
from api.schemas import SharedTurn
from api.shares import ShareStore
from tests.routes_http.support import keyed_client, upload_and_wait

KEY = {"X-API-Key": "shared"}


def test_a_bundle_carries_shares_and_the_audit_log_only_when_asked(tmp_path: Path) -> None:
    import io
    import json
    import zipfile

    def settings(side: str) -> dict[str, object]:
        return {"shares_enabled": True, "share_store_path": str(tmp_path / side / "shares.db")}

    def audit_store(side: str) -> dict[object, object]:
        log = AuditLog(str(tmp_path / side / "audit.db"), 1000)
        return {get_audit_log: lambda: log}

    turn = {"question": "q", "answer": "a"}
    with keyed_client("shared", audit_store("old"), **settings("old")) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha", headers=KEY)
        made = client.post("/shares", json={"title": "t", "turns": [turn]}, headers=KEY)
        share_id = made.json()["id"]
        plain = client.get("/admin/migrate/export", headers=KEY)
        full = client.get(
            "/admin/migrate/export",
            params={"include_shares": True, "include_audit": True},
            headers=KEY,
        )
    assert plain.status_code == full.status_code == 200, full.text
    names = set(zipfile.ZipFile(io.BytesIO(plain.content)).namelist())
    assert not names & {"shares.jsonl", "audit.jsonl"}
    with zipfile.ZipFile(io.BytesIO(full.content)) as bundle:
        assert {"shares.jsonl", "audit.jsonl"} <= set(bundle.namelist())
        events = [json.loads(line)["event"] for line in bundle.read("audit.jsonl").splitlines()]
    assert "share.create" in events

    with keyed_client("shared", audit_store("new"), **settings("new")) as client:
        for _ in range(2):  # importing it twice adds nothing twice
            started = client.post(
                "/admin/migrate/import",
                files={"file": ("b.zip", full.content, "application/zip")},
                headers=KEY,
            )
            assert started.status_code == 202, started.text
            _wait_for_import(client, started.json()["import_id"])
        assert client.get(f"/shares/{share_id}", headers=KEY).json()["title"] == "t"
        assert len(client.get("/shares", headers=KEY).json()["shares"]) == 1
        audit = client.get(
            "/admin/audit", params={"event": "share.create", "all_workspaces": True}, headers=KEY
        ).json()["entries"]
        assert len(audit) == 1


def _wait_for_import(client: object, import_id: str) -> None:
    for _ in range(200):
        status = client.get(f"/documents/imports/{import_id}", headers=KEY).json()  # type: ignore[attr-defined]
        if status["state"] not in ("queued", "running"):
            assert status["state"] == "done", status
            return
        time.sleep(0.05)
    raise AssertionError("the import didn't finish")


@pytest.mark.parametrize(
    "payload",
    [
        ["not a turn"],
        [{"question": "q"}],
        [{"question": "q", "answer": "a", "sources": [{"filename": "a.txt"}]}],
        [],
    ],
)
def test_a_damaged_share_in_a_bundle_is_left_out(tmp_path: Path, payload: list[object]) -> None:
    store = ShareStore(str(tmp_path / "shares.db"), max_per_workspace=5, ttl_seconds=0)
    row = {
        "id": "abc12345xyz",
        "workspace": "default",
        "created_at": 1.0,
        "expires_at": None,
        "created_by": "full",
        "title": "t",
        "payload": payload,
    }
    assert not store.import_row(row)
    assert store.get("abc12345xyz") is None
    # A whole one still imports, and reads as a share.
    assert store.import_row({**row, "payload": [{"question": "q", "answer": "a"}]})
    share = store.get("abc12345xyz")
    assert share is not None and share.turns == 1
    assert [SharedTurn.model_validate(turn).answer for turn in share.payload or []] == ["a"]

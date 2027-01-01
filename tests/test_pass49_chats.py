"""Pass 49: conversations kept on the server (CHAT_HISTORY_ENABLED)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import chat_history
from api.chat_history import ChatHistoryStore, ChatLimitError, StaleRevision
from api.dependencies import clear_dependency_caches
from api.doctor import diagnose
from api.keys import key_table
from api.request_guard import body_limit, is_guarded_path, is_rate_limited, needs_full_key
from tests.factories import make_test_settings
from tests.helpers.servers import running_server
from tests.routes_http.support import hermetic_app, make_settings, wait_until

ALICE, BOB = {"X-API-Key": "alice-key"}, {"X-API-Key": "bob-key"}
CAROL = {"X-API-Key": "carol-key"}


def _chat(chat_id: str = "c1", at: float = 1000, **more: Any) -> dict[str, Any]:
    turns = [{"id": "t1", "role": "user", "content": "How much leave?", "sources": []}]
    return {"id": chat_id, "title": "Leave", "createdAt": 1, "updatedAt": at, "turns": turns} | more


def _put(
    client: TestClient, chat: dict[str, Any], base: int = 0, headers: dict[str, str] | None = None
) -> Any:
    body = {"base_revision": base, "conversation": chat}
    return client.put(f"/chats/{chat['id']}", json=body, headers=headers)


def _client(tmp_path: Path, **overrides: Any) -> Iterator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(
        chat_history_enabled=True, chat_history_path=str(tmp_path / "chats.db"), **overrides
    )
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        yield client
    clear_dependency_caches()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    yield from _client(tmp_path, workspaces_enabled=True)


@pytest.fixture
def keyed(tmp_path: Path) -> Iterator[TestClient]:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("alice", ALICE["X-API-Key"], "full", ["*"])
        + key_table("bob", BOB["X-API-Key"], "read", ["default"])
        + key_table("carol", CAROL["X-API-Key"], "read", ["legal"])
    )
    yield from _client(tmp_path, api_keys_file=str(keys), workspaces_enabled=True)


def test_a_conversation_is_saved_found_changed_and_deleted(client: TestClient) -> None:
    assert _put(client, _chat()).json() == {"revision": 1}
    changes = client.get("/chats").json()
    assert (changes["revision"], changes["more"], changes["shared"]) == (1, False, True)
    assert changes["chats"][0]["conversation"] == _chat()

    assert _put(client, _chat(at=2000, title="Days off"), base=1).json() == {"revision": 2}
    assert client.get("/chats/c1").json()["conversation"]["title"] == "Days off"
    assert client.get("/chats", params={"since": 2}).json()["chats"] == []

    assert client.delete("/chats/c1", params={"at": 3000}).json() == {"revision": 3}
    (gone,) = client.get("/chats", params={"since": 2}).json()["chats"]
    assert gone == {"id": "c1", "revision": 3, "deleted_at": 3000, "conversation": None}
    assert client.delete("/chats/c1", params={"at": 9000}).json() == {"revision": 3}
    assert client.delete("/chats/none", params={"at": 1}).json() == {"revision": 0}
    # Cleared, not deleted: it stays, empty.
    assert _put(client, _chat("c2", turns=[])).status_code == 200


def test_a_save_over_a_change_it_has_not_seen_is_refused(client: TestClient) -> None:
    _put(client, _chat())
    assert _put(client, _chat(at=2000), base=1).status_code == 200
    stale = _put(client, _chat(at=2500, title="Lost?"), base=1)
    assert stale.status_code == 409 and "revision 2" in stale.json()["detail"]
    assert _put(client, _chat(at=2500)).status_code == 409  # one that never saw it at all
    assert client.get("/chats/c1").json()["conversation"]["title"] == "Leave"


def test_a_delete_from_before_an_edit_does_not_take_it(client: TestClient) -> None:
    _put(client, _chat(at=5000, editedAt=6000))
    assert client.delete("/chats/c1", params={"at": 5500}).status_code == 409
    assert client.delete("/chats/c1", params={"at": 6000}).status_code == 200
    # Restored on the device that deleted it: saved over the tombstone it knows.
    assert _put(client, _chat(at=7000), base=2).json() == {"revision": 3}


def test_each_key_has_its_own_history(keyed: TestClient) -> None:
    assert keyed.get("/chats").status_code == 401
    assert _put(keyed, _chat(), headers=ALICE).status_code == 200
    assert _put(keyed, _chat("b1"), headers=BOB).status_code == 200  # a read key keeps its own
    mine = keyed.get("/chats", headers=BOB).json()
    assert (mine["owner"], mine["shared"]) == ("bob", False)
    assert [chat["id"] for chat in mine["chats"]] == ["b1"]
    assert keyed.get("/chats/c1", headers=BOB).status_code == 404
    assert keyed.delete("/chats/c1", params={"at": 9e9}, headers=BOB).json() == {"revision": 0}
    assert keyed.get("/chats/c1", headers=ALICE).status_code == 200
    assert mine["history"] != keyed.get("/chats", headers=ALICE).json()["history"]
    assert _put(keyed, _chat(title="Bob's"), headers=BOB).json() == {"revision": 2}  # another c1
    assert keyed.get("/chats/c1", headers=ALICE).json()["conversation"]["title"] == "Leave"


def test_a_workspace_is_only_for_keys_that_may_use_it(keyed: TestClient) -> None:
    assert keyed.post("/workspaces", json={"name": "legal"}, headers=ALICE).status_code == 201
    assert _put(keyed, _chat(workspace="legal"), headers=BOB).status_code == 403
    assert _put(keyed, _chat(workspace="legal"), headers=ALICE).status_code == 200
    assert _put(keyed, _chat("c2", workspace="nope"), headers=ALICE).status_code == 404
    for bad in ("../x", "Bad Name", "a" * 600, "\\ud83d"):  # was a 500
        body = json.dumps({"base_revision": 0, "conversation": _chat("c3", workspace="@")})
        sent = body.replace('"@"', f'"{bad}"')
        headers = {**ALICE, "content-type": "application/json"}
        assert keyed.put("/chats/c3", content=sent, headers=headers).status_code == 404
    # A key without the default workspace, asking without naming one.
    assert _put(keyed, _chat(workspace="legal"), headers=CAROL).status_code == 200
    assert len(keyed.get("/chats", headers=CAROL).json()["chats"]) == 1
    assert _put(keyed, _chat("c2"), headers=CAROL).status_code == 403


def test_deleting_a_workspace_takes_its_conversations(client: TestClient) -> None:
    client.post("/workspaces", json={"name": "legal"})
    _put(client, _chat("kept"))
    _put(client, _chat("gone", workspace="legal"))
    assert client.delete("/workspaces/legal").status_code == 200
    # No tombstone: the copy in a browser stays.
    assert [chat["id"] for chat in client.get("/chats").json()["chats"]] == ["kept"]


def test_what_is_not_a_conversation_is_refused(client: TestClient) -> None:
    for bad in (
        _chat(turns=["x"]),
        _chat(title=None),
        _chat(updatedAt="now"),
        _chat(workspace=3),
    ):
        assert _put(client, bad).status_code == 422
    body = {"base_revision": 0, "conversation": _chat()}
    assert client.put("/chats/other", json=body).status_code == 422
    assert client.put("/chats/a.b", json={**body, "conversation": _chat("a.b")}).status_code == 422


def test_off_there_is_no_history() -> None:
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as off:
        assert off.get("/config").json()["chat_history_enabled"] is False
        for answer in (off.get("/chats"), _put(off, _chat()), off.get("/chats/c1")):
            assert answer.status_code == 404 and "CHAT_HISTORY_ENABLED" in answer.json()["detail"]
    clear_dependency_caches()


def test_the_guard_knows_the_routes() -> None:
    settings = make_test_settings(chat_history_max_bytes=70_000)
    assert is_guarded_path("/chats") and is_guarded_path("/chats/c1")
    assert not needs_full_key("PUT", "/chats/c1") and not needs_full_key("DELETE", "/chats/c1")
    assert body_limit("PUT", "/chats/c1", settings) == 70_000
    assert not is_rate_limited("PUT", "/chats/c1")


def test_changes_come_in_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_history, "PAGE_BYTES", 500)
    store = ChatHistoryStore(str(tmp_path / "chats.db"), max_conversations=50)
    for number in range(7):
        store.save("alice", f"c{number}", "legal" if number == 3 else "", _chat(f"c{number}"), 0)
    seen: list[str] = []
    since, more = 0, True
    while more:
        page = store.changes("alice", since, lambda name: name != "legal")
        seen += [chat.id for chat in page.chats]
        since, more = page.revision, page.more
    assert seen == ["c0", "c1", "c2", "c4", "c5", "c6"] and since == 7


def test_the_limit_counts_what_is_not_deleted(tmp_path: Path) -> None:
    store = ChatHistoryStore(str(tmp_path / "chats.db"), max_conversations=2)
    for name in ("a", "b"):
        store.save("alice", name, "", _chat(name), 0)
    with pytest.raises(ChatLimitError):
        store.save("alice", "c", "", _chat("c"), 0)
    store.save("alice", "a", "", _chat("a", at=2000), 1)  # a change to one kept still goes in
    store.save("bob", "c", "", _chat("c"), 0)
    store.delete("alice", "b", 5000)
    store.save("alice", "c", "", _chat("c"), 0)


def test_a_forgotten_tombstone_never_gives_its_revision_again(tmp_path: Path) -> None:
    now = [1_000_000.0]
    store = ChatHistoryStore(str(tmp_path / "c.db"), max_conversations=9, clock=lambda: now[0])
    store.save("alice", "a", "", _chat("a"), 0)
    assert store.delete("alice", "a", 5000) == 2
    now[0] += (chat_history.TOMBSTONE_DAYS + 1) * 86400
    assert store.save("alice", "b", "", _chat("b"), 0) == 3
    assert store.get("alice", "a") is None
    with pytest.raises(StaleRevision):
        store.save("alice", "b", "", _chat("b"), 1)


def test_a_migration_bundle_carries_everyones_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on = {"chat_history_enabled": True}
    old_path, new_path = str(tmp_path / "old.db"), str(tmp_path / "new.db")
    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "o"), chat_history_path=old_path, **on
    ) as old:
        _put(old, _chat())
        store = ChatHistoryStore(old_path, max_conversations=9)
        store.save("bob", "b1", "", _chat("b1"), 0)
        store.save("bob", "b2", "elsewhere", _chat("b2", workspace="elsewhere"), 0)
        assert "chats.jsonl" not in _members(old.get("/admin/migrate/export").content)
        bundle = old.get("/admin/migrate/export", params={"include_chats": True}).content
    assert "chats.jsonl" in _members(bundle)
    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "n"), chat_history_path=new_path, **on
    ) as new:
        _put(new, _chat(title="Already here"))
        started = new.post("/admin/migrate/import", files={"file": ("b.zip", bundle)}).json()
        path = f"/documents/imports/{started['import_id']}"
        wait_until(lambda: new.get(path).json()["state"] not in ("queued", "running"))
        assert new.get("/chats/c1").json()["conversation"]["title"] == "Already here"
        moved = ChatHistoryStore(new_path, max_conversations=9)
        assert moved.get("bob", "b1") is not None and moved.get("bob", "b2") is None


def _members(bundle: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        return archive.namelist()


def test_a_damaged_row_of_a_bundle_is_left_out(tmp_path: Path) -> None:
    store = ChatHistoryStore(str(tmp_path / "chats.db"), max_conversations=9)
    good = {"owner": "alice", "workspace": "", "conversation": _chat()}
    assert store.import_row(good) and not store.import_row(good)
    for bad in ({}, {**good, "owner": ""}, {**good, "conversation": {"id": "x"}}):
        assert not store.import_row(bad)
    assert [json.loads(line)["owner"] for line in store.export_lines()] == ["alice"]


def test_doctor_says_when_everyone_shares_one_history() -> None:
    def subjects(**settings: Any) -> list[str]:
        return [f.subject for f in diagnose(make_test_settings(**settings))]

    assert "CHAT_HISTORY_ENABLED" in subjects(chat_history_enabled=True)
    assert "CHAT_HISTORY_ENABLED" not in subjects()
    assert "CHAT_HISTORY_ENABLED" not in subjects(
        chat_history_enabled=True, api_keys_file="/nowhere/keys.toml"
    )


def test_a_lost_or_restored_store_is_told_apart(tmp_path: Path) -> None:
    def anyone(_: str) -> bool:
        return True

    store = ChatHistoryStore(str(tmp_path / "a.db"), max_conversations=9)
    first = store.changes("alice", 0, anyone)
    assert (first.chats, first.revision) == ([], 0)
    store.save("alice", "a", "", _chat("a"), 0)
    assert store.changes("alice", 0, anyone).history == first.history
    # An older copy of the file put back: its revision is below the one asked from.
    assert store.changes("alice", 40, anyone).revision == 1
    lost = ChatHistoryStore(str(tmp_path / "b.db"), max_conversations=9)
    assert lost.changes("alice", 0, anyone).history != first.history


def test_half_an_emoji_is_kept_and_a_number_json_lacks_is_refused(client: TestClient) -> None:
    """Text the browser cut by length can end in half a character: the 500 it met stopped
    the sync there, and no later chat was ever saved."""

    body = '{"base_revision": 0, "conversation": {"id": "c1", "title": "Hi \\ud83d", '
    json_type = {"content-type": "application/json"}
    good = client.put(
        "/chats/c1", content=body + '"turns": [], "updatedAt": 1}}', headers=json_type
    )
    assert good.status_code == 200, good.text
    (chat,) = client.get("/chats").json()["chats"]
    assert chat["conversation"]["title"] == "Hi \ufffd"
    for number in ("NaN", "1e999"):
        bad = client.put(
            "/chats/c1",
            content=body + f'"turns": [], "updatedAt": 1, "x": {number}}}}}',
            headers=json_type,
        )
        assert bad.status_code == 422


def test_numbers_past_what_a_browser_sends_are_refused_not_a_server_error(
    client: TestClient,
) -> None:
    assert _put(client, _chat(at=10**400)).status_code == 422
    assert client.get(f"/chats?since={10**30}").status_code == 422
    assert _put(client, _chat()).status_code == 200
    # Stored, it read back as "not deleted" with nothing in it.
    assert client.delete("/chats/c1?at=inf").status_code == 422

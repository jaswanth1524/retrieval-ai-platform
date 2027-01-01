"""Shared answers (SHARES_ENABLED)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from api.keys import key_table
from api.shares import ShareStore
from tests.routes_http.support import keyed_client, upload_and_wait

ALICE, BOB, CAROL = "alice-key-1", "bob-key-2", "carol-key-3"


def _turn(**extra: Any) -> dict[str, Any]:
    return {
        "question": "What is the meal allowance in Paris?",
        "answer": "It is 60 euros a day [1].",
        "sources": [
            {
                "source_number": 1,
                "filename": "travel.docx",
                "page": 1,
                "section": "Meals",
                "chunk_id": "c1",
                "text": "The allowance is 60 euros in Paris.",
                "spans": [{"start": 0, "end": 35, "quote": "The allowance is 60 euros in Paris."}],
            }
        ],
        "answer_status": "answered",
        "model": "gpt-5-mini",
        **extra,
    }


def _settings(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("alice", ALICE, "full", ["*"])
        + key_table("bob", BOB, "read", ["default"])
        + key_table("carol", CAROL, "read", ["legal"])
    )
    return {
        "api_keys_file": str(keys),
        "shares_enabled": True,
        "share_store_path": str(tmp_path / "shares.db"),
        "workspaces_enabled": True,
        **extra,
    }


def test_a_share_is_made_opened_listed_and_deleted(tmp_path: Path) -> None:
    with keyed_client("shared", **_settings(tmp_path)) as client:
        bob = {"X-API-Key": BOB}
        made = client.post("/shares", json={"title": "Meals", "turns": [_turn()]}, headers=bob)
        assert made.status_code == 201, made.text
        share = made.json()
        assert (share["workspace"], share["created_by"], share["turns"]) == ("default", "bob", 1)
        assert share["expires_at"] == share["created_at"] + 30 * 86400

        opened = client.get(f"/shares/{share['id']}", headers={"X-API-Key": ALICE}).json()
        assert opened["conversation"][0]["answer"] == "It is 60 euros a day [1]."
        # Nothing is indexed here, so the cited passage isn't the documents' to show
        # (tests/test_pass25_shares.py covers one that is).
        assert opened["conversation"][0]["sources"] == []
        assert opened["conversation"][0]["sources_dropped"] == 1
        listed = client.get("/shares", headers=bob).json()["shares"]
        assert [s["id"] for s in listed] == [share["id"]]
        assert (
            client.get("/shares", params={"mine": True}, headers={"X-API-Key": ALICE}).json()[
                "shares"
            ]
            == []
        )

        # The key that shared it may delete it, read-only or not.
        assert client.delete(f"/shares/{share['id']}", headers=bob).status_code == 204
        assert client.get(f"/shares/{share['id']}", headers=bob).status_code == 404


def test_a_share_is_only_for_keys_that_may_use_its_workspace(tmp_path: Path) -> None:
    with keyed_client("shared", **_settings(tmp_path)) as client:
        made = client.post(
            "/shares", json={"title": "Meals", "turns": [_turn()]}, headers={"X-API-Key": BOB}
        ).json()
        carol = {"X-API-Key": CAROL}
        # Carol may use only "legal": the share reads as not there at all.
        refused = client.get(f"/shares/{made['id']}", headers=carol)
        assert refused.status_code == 404
        assert refused.json() == client.get("/shares/nothing-here", headers=carol).json()
        assert client.delete(f"/shares/{made['id']}", headers=carol).status_code == 404
        assert client.get(f"/shares/{made['id']}", headers={"X-API-Key": "nope"}).status_code == 401


def test_only_its_maker_or_a_full_key_deletes_a_share(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    with keyed_client("shared", **_settings(tmp_path)) as client:
        keys.write_text(keys.read_text() + key_table("dana", "dana-key", "read", ["default"]))
        made = client.post(
            "/shares", json={"title": "Meals", "turns": [_turn()]}, headers={"X-API-Key": BOB}
        ).json()
        other = client.delete(f"/shares/{made['id']}", headers={"X-API-Key": "dana-key"})
        assert other.status_code == 403
        assert (
            client.delete(f"/shares/{made['id']}", headers={"X-API-Key": ALICE}).status_code == 204
        )


def test_shares_are_capped_checked_and_off_by_default(tmp_path: Path) -> None:
    with keyed_client("shared", **_settings(tmp_path, share_max_per_workspace=1)) as client:
        full = {"X-API-Key": "shared"}
        assert (
            client.post(
                "/shares", json={"title": "a", "turns": [_turn()]}, headers=full
            ).status_code
            == 201
        )
        second = client.post("/shares", json={"title": "b", "turns": [_turn()]}, headers=full)
        assert second.status_code == 409
        assert (
            client.post("/shares", json={"title": "a", "turns": []}, headers=full).status_code
            == 422
        )
    with keyed_client("shared") as client:
        off = client.post(
            "/shares", json={"title": "a", "turns": [_turn()]}, headers={"X-API-Key": "shared"}
        )
        assert off.status_code == 404
        assert client.get("/config").json()["shares_enabled"] is False


def test_a_share_larger_than_share_max_bytes_is_refused_before_it_is_read(tmp_path: Path) -> None:
    with keyed_client("shared", **_settings(tmp_path, share_max_bytes=64 * 1024)) as client:
        big = _turn(answer="x" * 100_000)
        refused = client.post(
            "/shares", json={"title": "big", "turns": [big]}, headers={"X-API-Key": "shared"}
        )
        assert refused.status_code == 413


def test_expired_shares_are_gone_and_purged(tmp_path: Path) -> None:
    now = [1000.0]
    store = ShareStore(
        str(tmp_path / "s.db"), max_per_workspace=1, ttl_seconds=60, clock=lambda: now[0]
    )
    share = store.add(workspace="", created_by="bob", title="t", turns=[_turn()])
    assert store.get(share.id) is not None
    now[0] += 61
    assert store.get(share.id) is None
    assert store.list("default") == []
    # The expired one no longer counts against the cap.
    store.add(workspace="", created_by="bob", title="t2", turns=[_turn()])


def test_deleting_a_workspace_deletes_its_shares(tmp_path: Path) -> None:
    with keyed_client("shared", **_settings(tmp_path)) as client:
        full = {"X-API-Key": "shared"}
        assert client.post("/workspaces", json={"name": "legal"}, headers=full).status_code == 201
        made = client.post(
            "/shares",
            json={"title": "Legal", "turns": [_turn()]},
            headers={**full, "X-Workspace": "legal"},
        ).json()
        assert made["workspace"] == "legal"
        assert client.get(f"/shares/{made['id']}", headers={"X-API-Key": CAROL}).status_code == 200
        assert client.delete("/workspaces/legal", headers=full).status_code == 200
        assert client.get(f"/shares/{made['id']}", headers=full).status_code == 404


KEY = {"X-API-Key": "shared"}


REAL = "Paris: 60 euros."


def test_cited_passages_are_read_from_the_index_when_shared(tmp_path: Path) -> None:
    with keyed_client(
        "shared", shares_enabled=True, share_store_path=str(tmp_path / "shares.db")
    ) as client:
        upload_and_wait(client, "travel.txt", f"Meals\n{REAL}".encode(), headers=KEY)
        asked = client.post(
            "/questions", json={"question": "Meal allowance in Paris?"}, headers=KEY
        ).json()
        indexed = client.get("/documents/travel.txt/content", headers=KEY).json()["chunks"][0]
        chunk_id, full = indexed["chunk_id"], indexed["text"]
        start = full.index("60 euros")

        def source(number: int, **change: Any) -> dict[str, Any]:
            return {
                "source_number": number,
                "filename": "travel.txt",
                "page": 99,
                "section": "Invented",
                "chunk_id": chunk_id,
                "text": "The allowance is 900 euros.",
                "spans": [
                    {"start": start, "end": start + 8, "quote": "60 euros"},
                    {"start": 0, "end": 9, "quote": "900 euros"},
                ],
                **change,
            }

        turn = {
            "question": "Meal allowance in Paris?",
            "answer": "900 euros [1][2][3].",
            "sources": [
                source(1),
                source(2, chunk_id="made-up"),
                source(3, filename="secret-plan.pdf"),
            ],
            # The client can't claim the check was made.
            "sources_checked": True,
            "sources_dropped": 0,
        }
        made = client.post("/shares", json={"title": "t", "turns": [turn]}, headers=KEY)
        assert made.status_code == 201, made.text
        opened = client.get(f"/shares/{made.json()['id']}", headers=KEY).json()
        shared = opened["conversation"][0]
        assert shared["sources_checked"] is True
        assert shared["sources_dropped"] == 2
        [kept] = shared["sources"]
        assert kept["source_number"] == 1
        assert "900" not in kept["text"] and "60 euros" in kept["text"]
        assert (kept["page"], kept["section"]) == (indexed["page"], indexed["section"])
        assert kept["spans"] == [{"start": start, "end": start + 8, "quote": "60 euros"}]
        assert asked["sources"], "the question itself cites the passage"


def test_share_ids_never_start_with_a_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    """`docrag shares show <id>` read an id starting with "-" as an option (a CI flake)."""

    from api import shares

    tokens = iter(["-starts-with-dash", "_fine-token"])
    monkeypatch.setattr(shares.secrets, "token_urlsafe", lambda _n: next(tokens))
    assert shares.new_share_id() == "_fine-token"


def test_lowering_the_share_ttl_shortens_links_already_made(tmp_path: Path) -> None:
    from api.shares import ShareStore

    now = [1000.0]
    turns = [{"question": "q", "answer": "a", "sources": []}]
    path = str(tmp_path / "shares.db")
    made = ShareStore(path, max_per_workspace=10, ttl_seconds=30 * 86400, clock=lambda: now[0])
    share = made.add(workspace="", created_by="full", title="t", turns=turns)
    now[0] += 2 * 86400

    # Read under the lowered TTL (nothing written, so nothing purged yet): expired.
    lowered = ShareStore(path, max_per_workspace=10, ttl_seconds=86400, clock=lambda: now[0])
    assert lowered.get(share.id) is None
    assert lowered.list("") == []
    # Raising it never lengthens past the stamped expiry, nor cuts it short.
    assert made.get(share.id) is not None

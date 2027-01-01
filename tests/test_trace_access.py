"""Which traces a key may see."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from api.keys import key_table
from tests.factories import make_test_settings
from tests.routes_http.support import keyed_client, upload_and_wait

ALICE, BOB, DANA = "alice-key-1", "bob-key-2", "dana-key-3"


def _keys(tmp_path: Path) -> str:
    path = tmp_path / "keys.toml"
    path.write_text(
        key_table("alice", ALICE, "full", ["*"])
        + key_table("bob", BOB, "read", ["*"])
        + key_table("dana", DANA, "read", ["*"])
    )
    return str(path)


def _ask(client: Any, key: str, route: str) -> str:
    # A question per key: the same one again is answered from the cache, with the
    # first asker's trace id (which the second key then can't open).
    question = f"What is alpha, says {key}?"
    response = client.post(route, json={"question": question}, headers={"X-API-Key": key})
    assert response.status_code == 200, response.text
    if route.endswith("/stream"):
        import json

        frames = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        return str(next(f["trace_id"] for f in frames if f.get("trace_id")))
    return str(response.json()["trace_id"])


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("route", ["/questions", "/questions/stream"])
def test_a_read_key_sees_only_its_own_traces(tmp_path: Path, route: str, archived: bool) -> None:
    extra: dict[str, Any] = {}
    if archived:
        extra["trace_store_path"] = str(tmp_path / "traces.db")
    with keyed_client("shared", api_keys_file=_keys(tmp_path), **extra) as client:
        upload_and_wait(client, "a.txt", b"Intro\nAlpha is first.", headers={"X-API-Key": "shared"})
        bobs = _ask(client, BOB, route)
        danas = _ask(client, DANA, route)

        def listed(key: str) -> set[str]:
            body = client.get("/traces", headers={"X-API-Key": key}).json()
            return {row["trace_id"] for row in body["traces"]}

        assert listed(BOB) == {bobs}
        assert listed(DANA) == {danas}
        assert listed(ALICE) == listed("shared") == {bobs, danas}

        bob = {"X-API-Key": BOB}
        assert client.get(f"/traces/{bobs}", headers=bob).status_code == 200
        assert client.get(f"/traces/{danas}", headers=bob).status_code == 404
        assert client.get(f"/traces/{bobs}/diff/{danas}", headers=bob).status_code == 404
        rerun = client.post(f"/traces/{danas}/rerun", json={}, headers=bob)
        assert rerun.status_code == 404
        what_if = client.post(
            "/traces/what-if", json={"rerank_min_score": 0.1, "only_unanswered": False}, headers=bob
        )
        assert what_if.status_code == 200, what_if.text
        assert [item["trace_id"] for item in what_if.json()["items"]] == [bobs]
        assert client.get(f"/traces/{danas}", headers={"X-API-Key": ALICE}).status_code == 200


def test_a_read_key_gets_no_report_decided_by_ratings() -> None:
    from fastapi import HTTPException

    from api.keys import KeyGrant
    from api.routes.traces import trace_score_report

    with pytest.raises(HTTPException) as refused:
        trace_score_report(
            owner="alice",
            grant=KeyGrant("alice", "read"),
            trace_store=None,  # type: ignore[arg-type]
            settings=make_test_settings(),
            feedback=None,
            labels="feedback",
        )
    assert refused.value.status_code == 403

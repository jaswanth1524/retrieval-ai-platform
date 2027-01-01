"""Pass 34: backend bugs and speed (snapshots, widening, sitemap imports, watcher)."""

from __future__ import annotations

import datetime
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import api.migrate as migrate
from tests.factories import make_test_settings

# --- migrate snapshots -------------------------------------------------------------


def _iso(at: float) -> str:
    return datetime.datetime.fromtimestamp(at, datetime.UTC).replace(tzinfo=None).isoformat()


class _Snapshots:
    def __init__(self, listed: list[Any], fail_create: bool = True) -> None:
        self.listed, self.fail_create = listed, fail_create
        self.deleted: list[str] = []

    def create_snapshot(self, collection_name: str, wait: bool) -> Any:
        raise TimeoutError("timed out")

    def list_snapshots(self, collection_name: str) -> list[Any]:
        return self.listed

    def delete_snapshot(self, collection_name: str, snapshot_name: str) -> None:
        self.deleted.append(snapshot_name)


def test_a_failed_snapshot_removes_the_one_qdrant_went_on_to_make() -> None:
    now = time.time()
    client = _Snapshots(
        [
            SimpleNamespace(name="old", creation_time=_iso(now - 3600)),
            SimpleNamespace(name="just-made", creation_time=_iso(now + 1)),
        ]
    )
    settings = make_test_settings(qdrant_url="http://qdrant:6333")
    snapshots = migrate.QdrantSnapshots(client, settings)  # type: ignore[arg-type]
    assert snapshots.write("docs", __import__("io").BytesIO()) is False
    assert client.deleted == ["just-made"]


def test_a_server_snapshot_is_asked_for_with_the_long_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdrant_client.qdrant_remote import QdrantRemote

    asked: list[Any] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        asked.append((url, kwargs["timeout"]))
        return httpx.Response(
            200, json={"result": {"name": "snap-9"}}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(migrate.httpx, "post", post)
    client = SimpleNamespace(_client=object.__new__(QdrantRemote))
    settings = make_test_settings(qdrant_url="http://qdrant:6333/")
    made = migrate.QdrantSnapshots(client, settings)._create("docs")  # type: ignore[arg-type]
    assert made.name == "snap-9"
    assert asked == [("http://qdrant:6333/collections/docs/snapshots", migrate._SNAPSHOT_TIMEOUT)]


def test_an_export_being_sent_outlives_its_removal(tmp_path: Path) -> None:
    from api.routes.migrate import _held_copy

    bundle = tmp_path / "docrag-migrate-1.zip"
    bundle.write_bytes(b"bundle")
    held = _held_copy(bundle)
    assert held is not None and held != bundle
    bundle.unlink()
    assert held.read_bytes() == b"bundle"
    assert _held_copy(bundle) is None
    # A link a download left (the client went away) is swept by a later download.
    bundle.write_bytes(b"again")
    (tmp_path / "docrag-sending-1000-abc.zip").write_bytes(b"old")
    fresh = _held_copy(bundle)
    assert fresh is not None and fresh.exists()
    assert not (tmp_path / "docrag-sending-1000-abc.zip").exists()
    assert held.exists()  # its time is now: still being sent


# --- widening passages together ----------------------------------------------------


# --- sitemap imports ---------------------------------------------------------------


# --- reads -------------------------------------------------------------------------

"""Qdrant snapshots in a migration bundle, and reading its manifest (api/migrate.py)."""

from __future__ import annotations

import datetime
import io
import json
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import api.migrate as migrate
from api.restore import BackupImportError
from tests.factories import make_test_settings


class _Client:
    def __init__(self, made: Any = None, fail_create: bool = False, fail_delete: bool = False):
        self.made, self.fail_create, self.fail_delete = made, fail_create, fail_delete
        self.deleted: list[str] = []

    def create_snapshot(self, collection_name: str, wait: bool) -> Any:
        if self.fail_create:
            raise RuntimeError("embedded Qdrant has no snapshots")
        return self.made

    def delete_snapshot(self, collection_name: str, snapshot_name: str) -> None:
        if self.fail_delete:
            raise RuntimeError("gone")
        self.deleted.append(snapshot_name)


def _snapshots(client: _Client, key: str = "") -> migrate.QdrantSnapshots:
    settings = make_test_settings(qdrant_url="http://qdrant:6333/", qdrant_api_key=key)
    return migrate.QdrantSnapshots(client, settings)  # type: ignore[arg-type]


def _streams(monkeypatch: pytest.MonkeyPatch, blocks: list[bytes], status: int = 200) -> list[Any]:
    seen: list[Any] = []

    @contextmanager
    def stream(method: str, url: str, headers: dict[str, str], timeout: float) -> Iterator[Any]:
        seen.append((method, url, headers))
        request = httpx.Request(method, url)
        response = httpx.Response(status, request=request)

        def iter_bytes(size: int) -> Iterator[bytes]:
            yield from blocks

        yield SimpleNamespace(raise_for_status=response.raise_for_status, iter_bytes=iter_bytes)

    monkeypatch.setattr(migrate.httpx, "stream", stream)
    return seen


def test_no_snapshot_when_qdrant_cannot_make_one() -> None:
    out = io.BytesIO()
    assert _snapshots(_Client(fail_create=True)).write("c", out) is False
    assert _snapshots(_Client(made=None)).write("c", out) is False
    assert out.getvalue() == b""


def test_a_snapshot_is_downloaded_then_deleted_from_qdrant(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _streams(monkeypatch, [b"ab", b"cd"])
    client = _Client(made=SimpleNamespace(name="snap-1"))
    out = io.BytesIO()
    assert _snapshots(client, key="secret").write("docs", out) is True
    assert out.getvalue() == b"abcd"
    assert seen == [
        ("GET", "http://qdrant:6333/collections/docs/snapshots/snap-1", {"api-key": "secret"})
    ]
    assert client.deleted == ["snap-1"]


def test_a_failed_download_is_an_error_and_the_snapshot_still_goes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _streams(monkeypatch, [], status=500)
    client = _Client(made=SimpleNamespace(name="snap-2"))
    with pytest.raises(migrate.MigrateError, match="download the snapshot of docs"):
        _snapshots(client).write("docs", io.BytesIO())
    assert client.deleted == ["snap-2"]
    # A snapshot Qdrant won't delete is only logged.
    _streams(monkeypatch, [b"x"])
    assert _snapshots(_Client(SimpleNamespace(name="s"), fail_delete=True)).write("d", io.BytesIO())


def test_recover_uploads_the_snapshot_and_reports_a_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot = tmp_path / "snap"
    snapshot.write_bytes(b"data")
    sent: list[Any] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        sent.append((url, kwargs["params"], kwargs["files"]["snapshot"][1].read()))
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr(migrate.httpx, "post", post)
    status = 200
    _snapshots(_Client()).recover("docs", snapshot)
    assert sent == [
        (
            "http://qdrant:6333/collections/docs/snapshots/upload",
            {"priority": "snapshot", "wait": "true"},
            b"data",
        )
    ]
    status = 400
    with pytest.raises(migrate.MigrateError, match="could not recover docs"):
        _snapshots(_Client()).recover("docs", snapshot)
    with pytest.raises(migrate.MigrateError):
        _snapshots(_Client()).recover("docs", tmp_path / "missing")


def _bundle(members: dict[str, bytes]) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


@pytest.mark.parametrize(
    ("members", "message"),
    [
        ({}, "no manifest.json"),
        ({"manifest.json": b"{not json"}, "can't be read"),
        ({"manifest.json": b"[]"}, "not a migration manifest"),
        (
            {"manifest.json": json.dumps({"workspaces": [], "migrate_version": 999}).encode()},
            "Unsupported",
        ),
    ],
)
def test_a_bad_manifest_is_refused_with_a_reason(members: dict[str, bytes], message: str) -> None:
    with pytest.raises(migrate.MigrateError, match=message):
        migrate.read_manifest(_bundle(members))


def test_an_oversized_manifest_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate, "_MANIFEST_MAX_BYTES", 4)
    with pytest.raises(migrate.MigrateError, match="too large"):
        migrate.read_manifest(_bundle({"manifest.json": b'{"workspaces": []}'}))


def test_extra_lines_skip_long_broken_and_non_object_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate, "_MAX_EXTRA_LINE_BYTES", 20)
    content = b'{"a": 1}\n' + b'{"long": "' + b"x" * 60 + b'"}\n' + b"nope\n[1]\n" + b'{"b": 2}\n'
    bundle = _bundle({"shares.jsonl": content})
    assert list(migrate.extra_lines(bundle, "shares.jsonl")) == [{"a": 1}, {"b": 2}]
    assert list(migrate.extra_lines(bundle, "audit.jsonl")) == []


def test_a_workspace_without_its_backup_member_is_refused(tmp_path: Path) -> None:
    bundle = _bundle({"w/backup.zip": b"zip"})
    with pytest.raises(BackupImportError):
        migrate.backup_of(bundle, {"backup": "w/other.zip"}, tmp_path)
    with pytest.raises(BackupImportError):
        migrate.backup_of(bundle, {}, tmp_path)
    copy = migrate.backup_of(bundle, {"backup": "w/backup.zip"}, tmp_path)
    assert copy.read_bytes() == b"zip"


def test_a_failed_extract_leaves_no_temporary_file(tmp_path: Path) -> None:
    bundle = _bundle({"a": b"x"})
    with pytest.raises(KeyError):
        migrate._extract(bundle, "missing", tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_recover_workspace_uploads_then_forgets_the_cached_collection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recovered: list[tuple[str, bytes]] = []
    forgotten: list[str] = []

    class Snapshots:
        def recover(self, collection: str, snapshot: Path) -> None:
            recovered.append((collection, snapshot.read_bytes()))

    monkeypatch.setattr(migrate, "forget_collection", lambda client, s: forgotten.append("c"))
    monkeypatch.setattr(migrate, "forget_metadata", lambda client, name: forgotten.append(name))
    target = SimpleNamespace(settings=make_test_settings(qdrant_collection="ws_docs"))
    bundle = _bundle({"ws/snapshot": b"snap"})
    migrate.recover_workspace(
        bundle, {"snapshot": "ws/snapshot"}, target, None, Snapshots(), tmp_path
    )  # type: ignore[arg-type]
    assert recovered == [("ws_docs", b"snap")]
    assert forgotten == ["c", "ws_docs"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("label", "settings", "existing", "note"),
    [
        ("Not A Name!", {}, [], "not a workspace name"),
        ("hr", {"workspaces_enabled": False}, [], "workspaces are off here"),
        ("hr", {"workspaces_enabled": True}, "full", "workspaces can exist; left out"),
    ],
)
def test_a_workspace_that_cant_exist_here_is_noted_and_skipped(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    settings: dict[str, object],
    existing: object,
    note: str,
) -> None:
    from types import SimpleNamespace

    import api.routes.migrate as migrate_routes
    from api.imports import BackgroundImport
    from tests.factories import make_test_settings

    names = [f"w{index}" for index in range(migrate_routes.MAX_WORKSPACES)]
    monkeypatch.setattr(
        migrate_routes, "list_workspaces", lambda *_: names if existing == "full" else []
    )
    status = BackgroundImport(
        id="i", kind="migrate", name="b", workspace="", collection="c", started_at=0.0
    )
    server = SimpleNamespace(settings=make_test_settings(**settings), client=None)
    migrate_routes._unpack_workspace(
        None,
        {},
        {"name": label},
        server,
        None,
        None,
        status,  # type: ignore[arg-type]
    )
    assert status.failed == 1
    assert note in status.problems[0]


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

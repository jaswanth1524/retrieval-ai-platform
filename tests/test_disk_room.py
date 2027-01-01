"""Writes are refused before they fill the disk."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient

from tests.helpers.servers import server_and_qdrant
from tests.routes_http.support import upload_and_wait


def test_a_nearly_full_disk_refuses_writes_before_they_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import namedtuple

    usage = namedtuple("usage", "total used free")
    free = {"bytes": 10 * 1024 * 1024}
    monkeypatch.setattr(
        "api.storage.shutil.disk_usage", lambda path: usage(10**12, 10**12, free["bytes"])
    )
    raw = tmp_path / "raw"
    with server_and_qdrant(
        monkeypatch, raw_document_dir=str(raw), min_free_bytes=100 * 1024 * 1024
    ) as (
        client,
        _,
    ):
        monkeypatch.setattr(
            "api.storage.shutil.disk_usage", lambda path: usage(10**12, 10**12, free["bytes"])
        )
        refused = client.post("/documents", files={"file": ("a.txt", b"Intro\nalpha")})
        assert refused.status_code == 507
        assert "MIN_FREE_BYTES" in refused.json()["detail"] and "10 MB" in refused.json()["detail"]
        assert client.post("/import", files={"file": ("b.zip", b"PK")}).status_code == 507
        assert client.get("/documents").json()["filenames"] == []
        free["bytes"] = 10**9
        upload_and_wait(client, "a.txt", b"Intro\nalpha")


def test_an_upload_bigger_than_the_room_where_it_is_received_is_refused_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import api.request_guard as guard
    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    monkeypatch.setattr(guard, "receiving_room", lambda directory: 2 * 1024 * 1024)
    with TestClient(hermetic_app(route_settings(), QdrantClient(":memory:"))) as client:
        big = client.post("/import", files={"file": ("b.zip", b"x" * (3 * 1024 * 1024))})
        assert big.status_code == 507 and "API_TMPDIR" in big.json()["detail"]
        small = client.post("/documents", files={"file": ("a.txt", b"Intro\nalpha")})
        assert small.status_code == 202
    clear_dependency_caches()


def test_an_unsized_upload_that_fills_the_room_left_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without Content-Length the room was never checked: a chunked body filled a tmpfs
    # /tmp (the container's memory) instead of getting a 507.
    from fastapi.testclient import TestClient

    import api.request_guard as guard
    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    mb = 1024 * 1024
    clear_dependency_caches()

    def chunks(count: int) -> Any:
        # A file part that keeps going, so the form parser keeps spooling it.
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="b.zip"\r\n\r\n'
        for _ in range(count):
            yield b"x" * mb

    with TestClient(hermetic_app(route_settings(), QdrantClient(":memory:"))) as client:
        # Plenty of room: a chunked body goes through to the route (which refuses the
        # junk for itself), however small the room is next to a check interval.
        monkeypatch.setattr(guard, "receiving_room", lambda directory: 16 * mb)
        fits = client.post(
            "/import",
            content=chunks(4),
            headers={"content-type": "multipart/form-data; boundary=b"},
        )
        assert fits.status_code != 507
        # All but full: refused.
        monkeypatch.setattr(guard, "receiving_room", lambda directory: mb // 2)
        refused = client.post(
            "/import",
            content=chunks(4),
            headers={"content-type": "multipart/form-data; boundary=b"},
        )
        assert refused.status_code == 507 and "API_TMPDIR" in refused.json()["detail"]
    # As the room shrinks the checks come closer together (half the room left), and the
    # body is refused only once less than 1 MB is free.
    room = iter([6 * mb, 3 * mb, mb // 2])
    monkeypatch.setattr(guard, "receiving_room", lambda directory: next(room))
    assert guard._unsized_spool_room(2 * mb) == (None, 5 * mb)
    assert guard._unsized_spool_room(5 * mb + 1) == (None, 6 * mb + 1 + mb // 2)
    refusal, again = guard._unsized_spool_room(7 * mb)
    assert refusal is not None and again is None
    clear_dependency_caches()

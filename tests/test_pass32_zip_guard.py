"""Pass 32: the zip entry guard (api/zip_safety.py) can't be skipped by an end record
whose count says "see the zip64 record" when there is none.

zipfile reads the central directory by its byte size and never looks at the count, so
an end record claiming 0xFFFF entries over a real directory of millions had the guard
give up (no zip64 record found) and zipfile build every entry: the ~1.5 GB, minute-long
request the guard exists to refuse."""

from __future__ import annotations

import io
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.zip_safety import central_directory, too_many_entries
from tests.routes_http.support import hermetic_app, make_settings


def _plain(count: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index in range(count):
            archive.writestr(f"f{index}", b"")
    return buffer.getvalue()


def _sentinel(data: bytes, *, count: bool = True, size: bool = False) -> bytes:
    """``data`` with its end record's count and/or directory size set to the zip64
    "look elsewhere" values, and no zip64 record anywhere."""

    crafted = bytearray(data)
    at = crafted.rfind(b"PK\x05\x06")
    if count:
        struct.pack_into("<HH", crafted, at + 8, 0xFFFF, 0xFFFF)
    if size:
        struct.pack_into("<L", crafted, at + 12, 0xFFFFFFFF)
    return bytes(crafted)


def test_a_sentinel_count_with_no_zip64_record_is_still_capped() -> None:
    plain = _plain(3000)
    crafted = _sentinel(plain)
    # zipfile ignores the count: it builds every entry the directory holds.
    assert len(zipfile.ZipFile(io.BytesIO(crafted)).infolist()) == 3000
    entries, directory_bytes = central_directory(io.BytesIO(crafted)) or (0, 0)
    assert entries == 0xFFFF
    assert directory_bytes == central_directory(io.BytesIO(plain))[1]  # type: ignore[index]
    assert too_many_entries(io.BytesIO(crafted), 1000)
    assert not too_many_entries(io.BytesIO(_plain(5)), 1000)


def test_a_sentinel_directory_size_with_no_zip64_record_is_refused() -> None:
    crafted = _sentinel(_plain(5), count=False, size=True)
    assert too_many_entries(io.BytesIO(crafted), 1000)


def test_a_zip64_locator_with_no_readable_record_keeps_the_end_records_values() -> None:
    plain = _plain(3000)
    at = plain.rfind(b"PK\x05\x06")
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, 0, 1)  # points at no record
    crafted = _sentinel(plain[:at] + locator + plain[at:])
    assert too_many_entries(io.BytesIO(crafted), 1000)


@pytest.mark.parametrize(
    ("data", "expected"),
    [(b"", None), (b"not a zip at all", None), (b"PK\x05\x06short", None)],
)
def test_not_a_zip_is_left_to_zipfile(data: bytes, expected: object) -> None:
    assert central_directory(io.BytesIO(data)) == expected
    assert not too_many_entries(io.BytesIO(data), 1)


def test_the_position_is_left_at_the_start_even_when_seeking_fails() -> None:
    class Unseekable(io.BytesIO):
        def seek(self, *args: object) -> int:
            raise OSError("not seekable")

    assert central_directory(Unseekable(_plain(2))) is None
    stream = io.BytesIO(_plain(2))
    stream.seek(7)
    central_directory(stream)
    assert stream.tell() == 0


def test_every_upload_route_refuses_the_crafted_zip(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.restore as restore
    import api.routes.backup as backup_routes
    import api.routes.migrate as migrate_routes

    # Caps small enough for a few thousand entries to cross them.
    monkeypatch.setattr(backup_routes, "MAX_MEMBERS", 1000)
    monkeypatch.setattr(restore, "MAX_MEMBERS", 1000)
    monkeypatch.setattr(migrate_routes, "BUNDLE_MAX_MEMBERS", 1000)
    crafted = _sentinel(_plain(3000))
    clear_dependency_caches()
    app = hermetic_app(make_settings(max_archive_members=5), QdrantClient(":memory:"))
    with TestClient(app) as client:
        for path, needle in (
            ("/documents/archive", "MAX_ARCHIVE_MEMBERS"),
            ("/import", "more than 1000 entries"),
            ("/admin/migrate/import", "more than 1000 entries"),
        ):
            response = client.post(path, files={"file": ("x.zip", crafted, "application/zip")})
            assert response.status_code == 400, (path, response.status_code, response.text[:200])
            assert needle in response.text, (path, response.text[:200])
    clear_dependency_caches()

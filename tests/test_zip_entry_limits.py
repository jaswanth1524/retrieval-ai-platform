"""The zip entry guard (api/zip_safety.py): how many entries a zip may list, whatever its
records claim."""

from __future__ import annotations

import io
import struct
import zipfile
from collections.abc import Iterator
from io import BytesIO
from typing import Any
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.documents import parse_document_bytes
from api.parsers.common import ZIP_DOCUMENT_MAX_ENTRIES, DocumentParseError
from api.zip_safety import central_directory, too_many_entries
from tests.factories import make_test_settings
from tests.helpers.files import zip_of
from tests.routes_http.support import hermetic_app, make_settings


def test_a_zips_directory_is_sized_before_it_is_read() -> None:
    from api.zip_safety import central_directory, too_many_entries

    small = io.BytesIO(zip_of({f"f{i}.txt": b"" for i in range(40)}))
    entries, size = central_directory(small) or (0, 0)
    assert entries == 40 and size > 40 * 46 and small.tell() == 0
    assert not too_many_entries(small, 40) and too_many_entries(small, 39)
    # A count that lies is caught by the directory's size.
    lying = bytearray(small.getvalue())
    at = lying.rfind(b"PK\x05\x06")
    lying[at + 8 : at + 12] = (1).to_bytes(2, "little") * 2
    assert too_many_entries(io.BytesIO(bytes(lying)), 5, name_bytes=8)
    assert central_directory(io.BytesIO(b"not a zip")) is None


def test_an_archive_listing_far_more_entries_than_documents_is_refused_unread() -> None:
    clear_dependency_caches()
    app = hermetic_app(make_settings(max_archive_members=2), QdrantClient(":memory:"))
    with TestClient(app) as client:
        huge = zip_of({f"__MACOSX/f{i}": b"" for i in range(60)})
        refused = client.post(
            "/documents/archive", files={"file": ("huge.zip", huge, "application/zip")}
        )
        assert refused.status_code == 400 and "MAX_ARCHIVE_MEMBERS" in refused.json()["detail"]
        # A Finder zip (an entry of metadata per file) is still taken.
        finder = zip_of({"a.txt": b"Intro\nalpha", "__MACOSX/._a.txt": b"x", "docs/": b""})
        taken = client.post(
            "/documents/archive", files={"file": ("ok.zip", finder, "application/zip")}
        )
        assert taken.status_code == 202 and len(taken.json()["jobs"]) == 1
    clear_dependency_caches()


def test_a_zip64_record_claiming_more_entries_than_the_end_record_is_caught() -> None:
    import struct
    import zipfile

    from api.zip_safety import central_directory, too_many_entries
    from tests.helpers.files import zip_of

    plain = zip_of({"a.txt": b"a", "b.txt": b"b"})
    at = plain.rfind(b"PK\x05\x06")
    directory_size, directory_offset = struct.unpack_from("<LL", plain, at + 12)
    claimed = 5_000_000
    record = struct.pack(
        "<4sQHHLLQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        claimed,
        claimed,
        directory_size,
        directory_offset,
    )
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, at, 1)
    # The end record still says 2 entries; zipfile believes the zip64 record.
    crafted = plain[:at] + record + locator + plain[at:]
    # zipfile takes the zip64 record's directory, as the guard now does.
    assert len(zipfile.ZipFile(io.BytesIO(crafted)).infolist()) == 2
    entries, _ = central_directory(io.BytesIO(crafted)) or (0, 0)
    assert entries == claimed
    assert too_many_entries(io.BytesIO(crafted), 1000)
    assert not too_many_entries(io.BytesIO(plain), 1000)


def test_a_migration_bundle_with_too_many_entries_is_refused_before_it_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.routes.migrate as migrate_routes
    from tests.helpers.files import zip_of
    from tests.helpers.servers import running_server

    with running_server(monkeypatch) as client:
        monkeypatch.setattr(migrate_routes, "BUNDLE_MAX_MEMBERS", 10)
        bundle = zip_of({f"f{i}": b"" for i in range(20)})
        response = client.post(
            "/admin/migrate/import", files={"file": ("bundle.zip", bundle, "application/zip")}
        )
        assert response.status_code == 400 and "more than 10 entries" in response.text


def test_a_zip64_locator_pointing_at_junk_does_not_hide_the_record_zipfile_reads() -> None:
    # Python 3.12's zipfile reads the zip64 record right before its locator, whatever
    # offset the locator gives: a guard that read only at that offset kept the end
    # record's small count while zipfile built every entry the record claimed.
    from api.zip_safety import central_directory, too_many_entries
    from tests.helpers.files import zip_of

    plain = zip_of({"a.txt": b"a", "b.txt": b"b"})
    at = plain.rfind(b"PK\x05\x06")
    directory_size, directory_offset = struct.unpack_from("<LL", plain, at + 12)
    claimed = 5_000_000
    record = struct.pack(
        "<4sQHHLLQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        claimed,
        claimed,
        directory_size,
        directory_offset,
    )
    # The locator's offset points at the first local header, not at the record.
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, 0, 1)
    crafted = plain[:at] + record + locator + plain[at:]
    # Python 3.12 up to its later patch releases accepts it and believes the record
    # (3.12.5 does); newer ones refuse it as corrupt. The guard must catch it either way.
    try:
        zipfile.ZipFile(io.BytesIO(crafted))
    except zipfile.BadZipFile:
        pass
    entries, _ = central_directory(io.BytesIO(crafted)) or (0, 0)
    assert entries == claimed
    assert too_many_entries(io.BytesIO(crafted), 1000)
    assert not too_many_entries(io.BytesIO(plain), 1000)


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


def _crowded_zip(entries: int) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_STORED) as archive:
        for number in range(entries):
            archive.writestr(f"{number}", b"")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "name",
    ["a.docx", "a.xlsx", "a.pptx", "a.odt", "a.ods", "a.odp", "a.epub"],
)
def test_a_zip_document_of_endless_entries_is_refused_before_it_is_opened(name: str) -> None:
    from api.documents import parse_document_bytes

    content = _crowded_zip(ZIP_DOCUMENT_MAX_ENTRIES + 1)
    with pytest.raises(DocumentParseError, match="more than 10000 files"):
        parse_document_bytes(name, content, make_test_settings())


def _zip(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return out.getvalue()


def _future_version(content: bytes) -> bytes:
    """A directory entry asking for a zip version no reader has: NotImplementedError."""

    raw = bytearray(content)
    raw[raw.find(b"PK\x01\x02") + 6] = 200
    return bytes(raw)


def _undecodable_name(content: bytes) -> bytes:
    """A name flagged UTF-8 that isn't: UnicodeDecodeError."""

    raw = bytearray(content)
    at = raw.find(b"PK\x01\x02")
    raw[at + 9] |= 0x08
    raw[at + 46] = 0xFF
    return bytes(raw)


_DAMAGE = [_future_version, _undecodable_name]


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as test_client:
        yield test_client
    clear_dependency_caches()


@pytest.mark.parametrize("damage", _DAMAGE)
@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/documents/archive", {}),
        ("/documents/archive", {"background": "true"}),
        ("/import", {}),
        ("/import", {"background": "true"}),
        ("/admin/migrate/import", {}),
    ],
)
def test_a_zip_the_library_trips_over_is_refused(
    client: TestClient, path: str, data: dict[str, str], damage: Any
) -> None:
    # Each was a 500.
    content = damage(_zip({"manifest.json": b"{}"}))
    response = client.post(path, files={"file": ("a.zip", content, "application/zip")}, data=data)
    assert response.status_code == 400 and "isn't a zip" in response.text


@pytest.mark.parametrize("damage", _DAMAGE)
def test_verifying_such_a_backup_says_so(client: TestClient, damage: Any) -> None:
    content = damage(_zip({"manifest.json": b"{}"}))
    response = client.post("/backups/verify", files={"file": ("a.zip", content)})
    assert response.status_code == 200 and response.json()["ok"] is False


@pytest.mark.parametrize("damage", _DAMAGE)
@pytest.mark.parametrize("suffix", ["docx", "pptx", "xlsx", "odt", "ods", "odp", "epub"])
def test_such_a_document_is_a_document_error(suffix: str, damage: Any) -> None:
    with pytest.raises(DocumentParseError):
        parse_document_bytes(f"a.{suffix}", damage(_zip({"content.xml": b"<a/>"})))

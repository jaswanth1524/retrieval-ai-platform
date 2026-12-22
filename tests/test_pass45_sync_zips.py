"""Pass 45, second review: zips and markup the standard library trips over."""

from __future__ import annotations

import argparse
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.documents import parse_document_bytes
from api.parsers.common import DocumentParseError
from cli.admin_commands import verify_bundle
from tests.routes_http.support import hermetic_app, make_settings

# ---- zips --------------------------------------------------------------------------------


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


def _damaged_member(content: bytes, name: bytes) -> bytes:
    raw = bytearray(content)
    at = raw.find(name) + len(name)
    raw[at : at + 12] = b"\xff" * 12
    return bytes(raw)


def test_verifying_a_damaged_bundle_reports_it(tmp_path: Path) -> None:
    # zlib.error: the command ended in a traceback.
    listed = json.dumps({"documents": [{"original": "o/a.txt"}]}).encode()
    backup = _damaged_member(_zip({"manifest.json": listed, "o/a.txt": b"text " * 400}), b"o/a.txt")
    manifest = {"migrate_version": 1, "workspaces": [{"name": "hr", "backup": "hr.zip"}]}
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("hr.zip", backup)
    out = io.StringIO()
    assert verify_bundle(bundle, argparse.Namespace(json=False), out) == 1
    assert "problem: hr:" in out.getvalue()


# ---- Markup and RTF the libraries reject ---------------------------------------------------


@pytest.mark.parametrize("name", ["a.html", "a.xml"])
def test_markup_the_parser_rejects_is_read_without_it(name: str) -> None:
    # A browser takes "<![x>" for a comment; the whole page was refused.
    content = b"<div><p>Before</p><![x><p>After</p><p>5 < 6</div>"
    text = " ".join(s.text for s in parse_document_bytes(name, content))
    assert "Before" in text and "After" in text


@pytest.mark.parametrize("code", ["99999999999", "-99999", "1114112"])
def test_an_impossible_rtf_character_is_one_unknown_character(code: str) -> None:
    sections = parse_document_bytes("a.rtf", rb"{\rtf1 one \u" + code.encode() + b"? two}")
    assert sections[0].text == "one \ufffd two"

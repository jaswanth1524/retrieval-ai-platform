"""Verifying a backup or a migration bundle before it is needed."""

from __future__ import annotations

import argparse
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from cli.admin_commands import verify_bundle
from tests.test_cli import mock_client, run


def test_verify_reports_what_restore_would_refuse() -> None:
    import io
    import json
    import zipfile

    from api.restore import verify_backup

    documents = [
        {"filename": "ok.txt", "original": "originals/ok.txt", "tags": ["a"]},
        {"filename": "big.txt", "original": "originals/big.txt"},
        {"filename": "moved.txt", "original": "elsewhere/moved.txt"},
        {
            "filename": "tags.txt",
            "original": "originals/tags.txt",
            "tags": ["t"] * 0 + [f"tag{n}" for n in range(30)],
        },
        {"filename": "notes.md", "original": "originals/notes.md", "versions": ["../x"]},
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        archive.writestr("originals/ok.txt", "Intro\nfine")
        archive.writestr("originals/big.txt", "x" * 5000)
        archive.writestr("elsewhere/moved.txt", "Intro\nmoved")
        archive.writestr("originals/tags.txt", "Intro\ntags")
        archive.writestr("originals/notes.md", "Intro\nversioned")

    check = verify_backup(io.BytesIO(buffer.getvalue()), max_original_bytes=1000)

    # Not damage: reported, and the backup is still ok.
    assert not check.problems and check.ok
    assert check.would_restore == 2
    reasons = dict(item.split(": ", 1) for item in check.rejected)
    assert set(reasons) == {"big.txt", "moved.txt", "tags.txt", "notes.md"}
    assert "version id" in reasons["notes.md"]
    assert reasons["big.txt"] == "larger than MAX_UPLOAD_BYTES"


def test_verify_does_not_decompress_a_member_bigger_than_restore_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import json
    import zipfile

    from api import restore

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"manifest_version": 1, "documents": []}),
        )
        archive.writestr("feedback.jsonl", b"\0" * 4096)
        archive.writestr("originals/big.txt", b"\0" * 512)
    buffer.seek(0)
    monkeypatch.setattr(restore, "VERIFY_MAX_MEMBER_BYTES", 1024)
    read: list[str] = []
    real_open = zipfile.ZipFile.open

    def spy(self: zipfile.ZipFile, name: object, *args: object, **kwargs: object) -> object:
        read.append(getattr(name, "filename", str(name)))
        return real_open(self, name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(zipfile.ZipFile, "open", spy)
    check = restore.verify_backup(buffer, 256)
    # Past the check's own cap: not decompressed, and said so.
    assert "feedback.jsonl" not in read
    assert any("more than a check reads" in problem for problem in check.problems)
    # Past the upload cap: restore refuses it by size; not decompressed, not "damage".
    assert "originals/big.txt" not in read
    assert not any("big.txt" in problem for problem in check.problems)


def test_migrate_verify_reads_a_bundle_through_and_finds_damage(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import argparse
    import io
    import json

    from cli.admin_commands import verify_bundle
    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait

    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "raw")) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha beta gamma")
        bundle = tmp_path / "server.zip"
        bundle.write_bytes(client.get("/admin/migrate/export").content)
    out = io.StringIO()
    args = argparse.Namespace(json=True)
    assert verify_bundle(bundle, args, out) == 0, out.getvalue()
    report = json.loads(out.getvalue())
    assert report["ok"] and report["workspaces"][0]["originals"] == 1

    # One byte of the stored original flipped: the backup's checksum no longer holds.
    data = bytearray(bundle.read_bytes())
    at = bytes(data).index(b"alpha beta gamma")
    data[at] ^= 0x20
    damaged = tmp_path / "damaged.zip"
    damaged.write_bytes(bytes(data))
    out = io.StringIO()
    assert verify_bundle(damaged, args, out) == 1
    assert json.loads(out.getvalue())["problems"]

    out = io.StringIO()
    (tmp_path / "not.zip").write_bytes(b"nope")
    assert verify_bundle(tmp_path / "not.zip", argparse.Namespace(json=False), out) == 1


def test_verifying_a_bundle_counts_the_originals_it_holds(tmp_path: Path) -> None:
    import argparse
    import json
    import zipfile

    from cli.admin_commands import MIGRATE_VERSION, verify_bundle

    def bundle(manifest: object) -> Path:
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as backup:
            backup.writestr("manifest.json", json.dumps(manifest))
            backup.writestr("originals/a.txt", b"a")
        path = tmp_path / "bundle.zip"
        with zipfile.ZipFile(path, "w") as outer:
            outer.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "migrate_version": MIGRATE_VERSION,
                        "workspaces": [{"name": "default", "backup": "default.zip"}],
                    }
                ),
            )
            outer.writestr("default.zip", inner.getvalue())
        return path

    def verify(path: Path) -> dict[str, Any]:
        out = io.StringIO()
        verify_bundle(path, argparse.Namespace(json=True), out)
        result: dict[str, Any] = json.loads(out.getvalue())
        return result

    listed = [{"original": "originals/a.txt"}, {"original": "originals/b.txt"}, {}]
    found = verify(bundle({"documents": listed}))
    assert found["workspaces"][0]["originals"] == 1
    assert not found["ok"] and "originals/b.txt" in found["problems"][0]
    assert not verify(bundle(["not an object"]))["ok"]


def test_migrate_verify_refuses_a_manifest_past_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    import cli.admin_commands as admin

    monkeypatch.setattr(admin, "_MANIFEST_MAX_BYTES", 16)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", "{" + " " * 1000 + "}")
    with zipfile.ZipFile(buffer) as bundle, pytest.raises(ValueError, match="over"):
        admin._capped_member(bundle, "manifest.json")


def _zip(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return out.getvalue()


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


@pytest.mark.parametrize("member", ["shares.jsonl", "audit.jsonl"])
def test_migrate_verify_reads_the_shares_and_the_audit_log(tmp_path: Path, member: str) -> None:
    bundle = tmp_path / "server.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"migrate_version": 1, "workspaces": []}))
        archive.writestr(member, '{"question": "how long is parental leave"}\n')
    client = mock_client(lambda _: httpx.Response(200, json={}))
    assert run(client, "migrate", "verify", str(bundle))[0] == 0

    data = bytearray(bundle.read_bytes())
    data[bytes(data).index(b"parental")] ^= 0x20
    bundle.write_bytes(bytes(data))

    code, said = run(client, "migrate", "verify", str(bundle))
    assert code == 1 and "can't be read" in said

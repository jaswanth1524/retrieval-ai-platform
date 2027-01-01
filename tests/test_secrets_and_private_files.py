"""Secrets that are never printed, and files only their owner may read."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from tests.routes_http.support import make_settings


def test_printing_the_settings_shows_no_secret() -> None:
    names = (
        "api_key",
        "api_read_key",
        "qdrant_api_key",
        "openai_api_key",
        "openai_compatible_api_key",
        "anthropic_api_key",
    )
    settings = make_settings(**{name: f"sentinel-{name}" for name in names})
    shown = f"{settings!r} {settings} {settings.model_dump()} {settings.model_dump_json()}"
    assert "sentinel-" not in shown


def test_scheduled_backup_files_are_private(tmp_path: Path) -> None:
    from api.scheduled_backup import _private_file

    target = tmp_path / "b.zip.part"
    target.write_bytes(b"old")
    target.chmod(0o644)
    with _private_file(target) as handle:
        handle.write(b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_bytes() == b"new"


def test_cli_downloads_are_private(tmp_path: Path) -> None:
    from cli.client import _owner_only

    target = tmp_path / ".bundle.part"
    with _owner_only(target, append=False) as out:
        out.write(b"a")
    with _owner_only(target, append=True) as out:
        out.write(b"b")
    assert target.read_bytes() == b"ab"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_sqlite_stores_are_created_owner_only(tmp_path: Any) -> None:
    import stat

    from api.sqlite_store import enable_wal

    path = tmp_path / "store.db"
    enable_wal(str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

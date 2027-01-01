"""Pass 20: ingest, backup and ops fixes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_the_settings_check_says_when_the_temp_directory_is_too_small_for_an_import() -> None:

    from api.doctor import diagnose
    from tests.factories import make_test_settings

    settings = make_test_settings(max_migrate_bytes=4 * 1024**3)
    small = diagnose(
        settings,
        disk_usage=lambda path: SimpleNamespace(free=2 * 1024**3, total=4 * 1024**3, used=0),
    )
    notes = [f for f in small if f.subject == "TMPDIR"]
    assert notes and "two copies" in notes[0].message and notes[0].level == "note"
    roomy = diagnose(
        settings,
        disk_usage=lambda path: SimpleNamespace(free=100 * 1024**3, total=200 * 1024**3, used=0),
    )
    assert not [f for f in roomy if f.subject == "TMPDIR"]


def test_the_settings_check_warns_when_the_temp_path_is_too_long_for_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile

    from api.doctor import diagnose
    from tests.factories import make_test_settings

    settings = make_test_settings(parse_timeout_seconds=60)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/private/tmp/" + "x" * 100)
    warned = [f for f in diagnose(settings) if f.subject == "TMPDIR" and f.level == "warning"]
    assert warned and "AF_UNIX" in warned[0].message
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/tmp")
    assert not [f for f in diagnose(settings) if f.level == "warning" and f.subject == "TMPDIR"]

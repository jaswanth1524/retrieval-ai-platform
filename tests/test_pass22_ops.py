"""Pass 22: ingest, ops, CLI and MCP fixes."""

from __future__ import annotations

from tests.helpers.backup_admin import admin  # noqa: F401 - the fixture


def test_a_background_bundle_download_counts_against_the_rate_limit() -> None:
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/admin/migrate/export/abc123")
    assert not is_rate_limited("GET", "/admin/migrate/exports")

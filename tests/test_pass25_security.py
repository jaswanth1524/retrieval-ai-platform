"""Pass 25: small security fixes."""

from __future__ import annotations

from pathlib import Path

import pytest

import api.dependencies as dependencies
from api.keys import key_table
from tests.routes_http.support import keyed_client, make_settings


def test_shared_keys_are_compared_as_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    # compare_digest on the raw keys can show their length by timing.
    lengths: list[tuple[int, int]] = []
    real = dependencies.secrets.compare_digest

    def watching(first: bytes, second: bytes) -> bool:
        lengths.append((len(first), len(second)))
        return real(first, second)

    monkeypatch.setattr(dependencies.secrets, "compare_digest", watching)
    settings = make_settings(api_key="a-long-full-key", api_read_key="read")
    assert dependencies.key_access(settings, b"a-long-full-key") == "full"
    assert dependencies.key_access(settings, b"read") == "read"
    assert dependencies.key_access(settings, b"x") == "none"
    assert dependencies.key_access(settings, "naïve".encode()) == "none"
    assert lengths and set(lengths) == {(32, 32)}


def test_a_workspace_limited_key_cannot_send_a_test_notification(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(key_table("carol", "carol-key", "full", ["legal"]))
    with keyed_client("shared", api_keys_file=str(keys), workspaces_enabled=True) as client:
        refused = client.post("/admin/notify-test", headers={"X-API-Key": "carol-key"})
        assert refused.status_code == 403
        # A key with every workspace gets as far as "notifications are off".
        allowed = client.post("/admin/notify-test", headers={"X-API-Key": "shared"})
        assert allowed.status_code == 404


@pytest.mark.asyncio
async def test_the_mcp_server_deletes_only_with_allow_deletes() -> None:
    from cli.mcp_server import build_server

    async def names(**flags: bool) -> set[str]:
        return {tool.name for tool in await build_server(**flags).list_tools()}

    assert "delete_document" not in await names(allow_writes=True)
    assert "tag_document" in await names(allow_writes=True)
    only_delete = await names(allow_deletes=True)
    assert "delete_document" in only_delete and "add_url" not in only_delete


def test_one_request_is_judged_by_one_look_at_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The keys file may change between the guard's check and the route's.
    keys = tmp_path / "keys.toml"
    keys.write_text(key_table("carol", "carol-key", "full", ["*"]))
    looked: list[bytes] = []
    real = dependencies.key_ring

    def watching(*args: object) -> object:
        ring = real(*args)  # type: ignore[arg-type]
        looked.append(b"x")
        return ring

    monkeypatch.setattr(dependencies, "key_ring", watching)
    with keyed_client("shared", api_keys_file=str(keys)) as client:
        headers = {"X-API-Key": "carol-key"}
        assert client.get("/documents", headers=headers).status_code == 200
        assert len(looked) == 1
        # The next request looks again: a removed key stops working.
        keys.write_text(key_table("dana", "dana-key", "full", ["*"]))
        assert client.get("/documents", headers=headers).status_code == 401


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

"""Pass 35: security hardening (cross-site guard, ...)."""

from __future__ import annotations

from typing import Any

import pytest

from api.request_guard import cross_site_refusal
from tests.factories import make_test_settings
from tests.test_request_guard import _run, _status


def _refusal(method: str, **headers: str) -> tuple[int, str] | None:
    settings: dict[str, Any] = {"allowed_hosts": [], "cors_allow_origins": []}
    return cross_site_refusal(
        method,
        {key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        make_test_settings(**settings),
    )


@pytest.mark.parametrize(
    "host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "192.168.1.5", "app.localhost"]
)
def test_local_names_and_addresses_pass(host: str) -> None:
    assert _refusal("GET", host=host) is None
    assert _refusal("POST", host=host) is None


def test_an_unknown_host_name_is_refused_as_rebinding() -> None:
    refused = _refusal("GET", host="evil.example:8000")
    assert refused is not None and refused[0] == 400
    assert "ALLOWED_HOSTS" in refused[1]


def test_allowed_hosts_and_cors_origins_let_a_name_through() -> None:
    settings = make_test_settings(
        allowed_hosts=["Docs.Example.com"], cors_allow_origins=["https://ui.example.org"]
    )
    for host in ("docs.example.com", "docs.example.com.", "ui.example.org:443"):
        assert cross_site_refusal("GET", {b"host": host.encode()}, settings) is None
    star = make_test_settings(allowed_hosts=["*"])
    assert cross_site_refusal("GET", {b"host": b"anything.example"}, star) is None


def test_a_change_from_another_site_is_refused() -> None:
    for headers in (
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"sec_fetch_site": "cross-site"},
        {"origin": "http://localhost:9999"},
    ):
        refused = _refusal("POST", host="localhost:8000", **headers)
        assert refused is not None and refused[0] == 403, headers


def test_a_same_origin_change_and_a_client_without_origin_pass() -> None:
    assert _refusal("POST", host="localhost:5173", origin="http://localhost:5173") is None
    assert _refusal("DELETE", host="localhost:8000", sec_fetch_site="same-origin") is None
    # The CLI, MCP and curl send no Origin.
    assert _refusal("POST", host="127.0.0.1:8000") is None
    # Reads aren't judged by their Origin (a cross-site page can't read the reply).
    assert _refusal("GET", host="localhost:8000", origin="https://evil.example") is None


def test_the_guard_turns_a_cross_site_upload_away_before_its_body() -> None:
    settings = make_test_settings(allowed_hosts=[])
    downstream, sent, reads = _run(
        settings,
        headers=[(b"host", b"127.0.0.1:8000"), (b"origin", b"https://evil.example")],
        chunks=[b"x" * 10],
    )
    assert _status(sent) == 403 and not downstream.called and reads == 0
    downstream, sent, _ = _run(settings, headers=[(b"host", b"rebound.example:8000")])
    assert _status(sent) == 400 and not downstream.called
    off = make_test_settings(allowed_hosts=[], cross_site_guard=False)
    downstream, sent, _ = _run(off, headers=[(b"origin", b"https://evil.example")])
    assert downstream.called


def test_downloads_are_trimmed_from_the_audit_log_before_a_delete(tmp_path: Any) -> None:
    from api.audit_log import AuditEntry, AuditLog

    log = AuditLog(str(tmp_path / "audit.db"), max_rows=3)
    log.add(AuditEntry(1.0, "", "workspace.delete", "full", None, {}, "full"))
    for at in range(150):
        log.add(AuditEntry(2.0 + at, "", "document.download", "read", None, {}, "read"))
    assert [e.event for e in log.recent(None, event="workspace.delete")] == ["workspace.delete"]


@pytest.mark.parametrize("address", ["::7f00:1", "::a9fe:a9fe", "::a00:1"])
def test_ipv4_compatible_addresses_are_judged_by_their_ipv4_host(address: str) -> None:
    from api.url_fetch import is_public_address

    assert not is_public_address(address)


def test_sqlite_stores_are_created_owner_only(tmp_path: Any) -> None:
    import stat

    from api.sqlite_store import enable_wal

    path = tmp_path / "store.db"
    enable_wal(str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_mcp_add_file_refuses_a_type_the_server_does_not_index(tmp_path: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _refuse_unsupported

    class _Client:
        def config(self) -> dict[str, Any]:
            return {"supported_extensions": [".md", ".txt"]}

    secret = tmp_path / "id_ed25519"
    secret.write_text("key")
    with pytest.raises(ToolError, match="isn't a type the server indexes"):
        _refuse_unsupported(secret, _Client())  # type: ignore[arg-type]
    note = tmp_path / "note.MD"
    _refuse_unsupported(note, _Client())  # type: ignore[arg-type]


def test_a_named_profile_never_gets_the_environment_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text(
        '[profiles.staging]\nurl = "http://staging:8000"\nkey_env = "STAGING_KEY"\n'
        '[profiles.bare]\nurl = "http://bare:8000"\n'
    )
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.setenv("STAGING_KEY", "staging-key")
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Client:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Client)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "staging", "access"]) == 0
    assert cli_main.main(["--profile", "bare", "access"]) == 0
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n")
    assert cli_main.main(["--profile", "bare", "--api-key-file", str(key_file), "access"]) == 0
    assert made == [
        ("http://staging:8000", "staging-key"),
        ("http://bare:8000", ""),
        ("http://bare:8000", "from-file"),
    ]

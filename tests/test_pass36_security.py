"""Pass 36: security hardening (cross-site reads, parse blow-up, MCP files, CLI keys, ...)."""

from __future__ import annotations

import io
from typing import Any

import pytest

from api.request_guard import cross_site_refusal
from tests.factories import make_test_settings


def _read(path: str, **headers: str) -> tuple[int, str] | None:
    settings = make_test_settings(allowed_hosts=[], cors_allow_origins=["https://ui.example.org"])
    return cross_site_refusal(
        "GET",
        {
            b"host": b"127.0.0.1:8000",
            **{key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        },
        settings,
        path,
    )


def test_a_cross_site_read_that_is_not_a_page_load_is_refused() -> None:
    # <img src=".../admin/migrate/export"> on another site.
    image = _read("/admin/migrate/export", sec_fetch_site="cross-site", sec_fetch_mode="no-cors")
    assert image is not None and image[0] == 403
    fetched = _read("/documents", sec_fetch_site="cross-site", sec_fetch_mode="cors")
    assert fetched is not None and fetched[0] == 403


def test_following_a_link_still_opens_but_never_an_export() -> None:
    assert (
        _read("/documents/a.pdf/original", sec_fetch_site="cross-site", sec_fetch_mode="navigate")
        is None
    )
    for path in ("/export", "/traces/export", "/admin/migrate/export", "/backups/docrag-1.zip"):
        refused = _read(path, sec_fetch_site="cross-site", sec_fetch_mode="navigate")
        assert refused is not None and refused[0] == 403, path


def test_same_site_reads_and_cors_origins_pass() -> None:
    assert _read("/export", sec_fetch_site="same-origin", sec_fetch_mode="cors") is None
    assert _read("/export") is None  # the CLI: no Sec-Fetch headers at all
    assert (
        _read(
            "/documents",
            sec_fetch_site="cross-site",
            sec_fetch_mode="cors",
            origin="https://ui.example.org",
        )
        is None
    )


def test_open_host_check_is_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    from api.startup.config_checks import warn_on_open_host_check

    warn_on_open_host_check(make_test_settings(allowed_hosts=["*"]))
    assert "turns off DNS-rebinding protection" in caplog.text


def test_a_parse_that_expands_far_past_its_file_is_refused() -> None:
    from api.parse_isolation import ParseOutputTooLargeError, _parse

    bomb = ("H" * 65_536 + "\n" + "\n".join("x" for _ in range(2_000))).encode()
    with pytest.raises(ParseOutputTooLargeError, match="expands to more than"):
        _parse("bomb.csv", bomb, make_test_settings())
    wide = (
        ",".join(f"column_{i:02d}" for i in range(30))
        + "\n"
        + "\n".join(",".join("1" for _ in range(30)) for _ in range(200))
    )
    assert _parse("wide.csv", wide.encode(), make_test_settings())


def test_a_read_keys_own_change_outlives_a_download_flood(tmp_path: Any) -> None:
    from api.audit_log import AuditEntry, AuditLog

    log = AuditLog(str(tmp_path / "audit.db"), max_rows=3)
    log.add(AuditEntry(1.0, "", "share.delete", "read", None, {}, "read"))
    for at in range(150):
        log.add(AuditEntry(2.0 + at, "", "document.download", "read", None, {}, "read"))
    assert [e.event for e in log.recent(None, event="share.delete")] == ["share.delete"]


class _Client:
    def __init__(self, extensions: list[str]) -> None:
        self._extensions = extensions

    def config(self) -> dict[str, Any]:
        return {"supported_extensions": self._extensions}


def test_mcp_add_file_refuses_hidden_files_under_its_root(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    (tmp_path / ".docker").mkdir()
    secret = tmp_path / ".docker" / "config.json"
    secret.write_text("{}")
    plain = tmp_path / "notes.md"
    plain.write_text("# notes")
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    with pytest.raises(ToolError, match="hidden"):
        _readable_file(str(secret))
    assert _readable_file(str(plain)) == plain.resolve()


def test_mcp_add_file_refuses_client_settings_and_files_holding_the_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file, _refuse_key_inside, _refuse_unsupported

    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", "/")  # pass 37: a root is required
    folder = tmp_path / "Application Support" / "Claude"
    folder.mkdir(parents=True)
    config = folder / "claude_desktop_config.json"
    config.write_text("{}")
    with pytest.raises(ToolError, match="settings file"):
        _readable_file(str(config))
    other = folder / "anything.json"
    other.write_text("{}")
    with pytest.raises(ToolError, match="settings file"):
        _readable_file(str(other))

    monkeypatch.setenv("DOCRAG_API_KEY", "k" * 40)
    leaked = tmp_path / "env.txt"
    leaked.write_bytes(b"x" * (1024 * 1024 - 5) + b"KEY=" + b"k" * 40)  # across a block
    with pytest.raises(ToolError, match="contains this server's API key"):
        _refuse_key_inside(leaked)
    notes = tmp_path / "notes.md"
    notes.write_text("no key here")
    _refuse_key_inside(notes)

    # A server that lists no types is no reason to send anything.
    with pytest.raises(ToolError, match="isn't a type"):
        _refuse_unsupported(notes, _Client([]))  # type: ignore[arg-type]


def test_a_profiles_key_never_goes_to_another_server(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text('[profiles.prod]\nurl = "http://prod:8000"\nkey_env = "PROD_KEY"\n')
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("PROD_KEY", "prod-key")
    monkeypatch.delenv("DOCRAG_API_KEY", raising=False)
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Made:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Made)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "prod", "--url", "http://other:8000", "access"]) == 0
    assert cli_main.main(["--profile", "prod", "--url", "HTTP://PROD:8000/", "access"]) == 0
    monkeypatch.setenv("DOCRAG_URL", "http://elsewhere:8000")
    assert cli_main.main(["--profile", "prod", "access"]) == 0
    assert made == [
        ("http://other:8000", ""),
        ("HTTP://PROD:8000/", "prod-key"),
        (None, ""),
    ]


def test_a_key_from_stdin_leaves_the_rest_of_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse

    from cli.__main__ import _flag_key

    stdin = io.StringIO("the-key\nWhat is covered?\n")
    monkeypatch.setattr("sys.stdin", stdin)
    assert _flag_key(argparse.Namespace(api_key_file="-", api_key=None)) == "the-key"
    assert stdin.read() == "What is covered?\n"


def test_a_bad_webhook_url_is_a_notify_error_and_unreachable_addresses_fall_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    import api.notify as notify

    bad = notify.Notifier(
        make_test_settings(notify_url="https://hooks.example:99999/x"), check_address=lambda _: []
    )
    with pytest.raises(notify.NotifyError, match="not a usable URL"):
        bad.send("test", "hi")

    tried: list[str] = []

    def pinned(url: str, address: str, **_: Any) -> httpx.Response:
        tried.append(address)
        if ":" in address:
            raise httpx.ConnectError("no route")
        return httpx.Response(200)

    monkeypatch.setattr(notify, "_pinned_post", pinned)
    good = notify.Notifier(
        make_test_settings(notify_url="https://hooks.example/x"),
        check_address=lambda _: ["2001:db8::1", "93.184.216.34"],
    )
    good.send("test", "hi")
    assert tried == ["2001:db8::1", "93.184.216.34"]


def test_a_read_key_gets_no_report_decided_by_ratings() -> None:
    from fastapi import HTTPException

    from api.keys import KeyGrant
    from api.routes.traces import trace_score_report

    with pytest.raises(HTTPException) as refused:
        trace_score_report(
            owner="alice",
            grant=KeyGrant("alice", "read"),
            trace_store=None,  # type: ignore[arg-type]
            settings=make_test_settings(),
            feedback=None,
            labels="feedback",
        )
    assert refused.value.status_code == 403


def test_watch_status_shows_only_the_keys_workspaces() -> None:
    from types import SimpleNamespace

    from fastapi import HTTPException

    from api.keys import KeyGrant
    from api.routes.watch import _watchers

    hr = SimpleNamespace(workspace="hr")
    finance = SimpleNamespace(workspace="finance")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(watchers=[hr, finance])))
    assert _watchers(request, KeyGrant("h", "read", frozenset({"hr"}))) == [hr]  # type: ignore[arg-type]
    assert _watchers(request, KeyGrant("all", "full")) == [hr, finance]  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as none:
        _watchers(request, KeyGrant("x", "read", frozenset({"legal"})))  # type: ignore[arg-type]
    assert none.value.status_code == 404

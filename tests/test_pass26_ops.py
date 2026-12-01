"""Pass 26: operations — metrics, rate limits, key expiry, doctor, downloads."""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from api.audit_log import AuditLog
from api.dependencies import get_audit_log
from api.doctor import diagnose
from api.keys import KeyFileError, hash_key, key_table, parse_key_file
from api.metrics import auth_failures_total, http_request_seconds
from api.rate_limit import client_bucket
from api.schemas import SharedTurn
from api.shares import ShareStore
from tests.routes_http.support import (
    keyed_client,
    make_settings,
    raw_storage_client,
    upload_and_wait,
)

KEY = {"X-API-Key": "shared"}


def _requests(route: str, status: str, method: str = "GET") -> float:
    for metric in http_request_seconds.collect():
        for sample in metric.samples:
            if sample.name.endswith("_count") and sample.labels == {
                "method": method,
                "route": route,
                "status": status,
            }:
                return sample.value
    return 0.0


def _failures(reason: str) -> float:
    return auth_failures_total.labels(reason=reason)._value.get()


def test_requests_are_counted_by_route_template_never_by_path() -> None:
    before = _requests("/documents/{filename:path}/outline", "4xx")
    unmatched = _requests("unmatched", "4xx")
    with keyed_client("shared") as client:
        client.get("/documents/secret-plan.pdf/outline", headers=KEY)
        client.get("/no/such/route", headers=KEY)
    assert _requests("/documents/{filename:path}/outline", "4xx") == before + 1
    assert _requests("unmatched", "4xx") == unmatched + 1
    labels = {
        sample.labels.get("route", "")
        for metric in http_request_seconds.collect()
        for sample in metric.samples
    }
    assert not any("secret-plan" in label for label in labels)


def test_refused_keys_are_counted_and_logged_once_a_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = {r: _failures(r) for r in ("missing", "invalid", "read_only")}
    with keyed_client("shared", api_read_key="reader") as client:
        with caplog.at_level(logging.WARNING, logger="api.request_guard"):
            assert client.get("/documents").status_code == 401
            for _ in range(3):
                assert client.get("/documents", headers={"X-API-Key": "no"}).status_code == 401
            assert client.get("/export", headers={"X-API-Key": "reader"}).status_code == 403
    assert _failures("missing") == before["missing"] + 1
    assert _failures("invalid") == before["invalid"] + 3
    assert _failures("read_only") == before["read_only"] + 1
    warned = [r for r in caplog.records if "refused" in r.getMessage()]
    assert len(warned) == 1


@pytest.mark.parametrize(
    ("address", "bucket"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::2", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("unknown", "unknown"),
    ],
)
def test_ipv6_clients_share_a_bucket_per_64(address: str, bucket: str) -> None:
    assert client_bucket(address) == bucket


def _keys(tmp_path: Path, extra: str = "") -> str:
    path = tmp_path / "keys.toml"
    path.write_text(
        key_table("bob", "bob-key", "full", ["*"])
        + "rate_per_minute = 2\n"
        + key_table("dana", "dana-key", "full", ["*"])
        + extra
    )
    return str(path)


def test_a_named_key_has_its_own_bucket_and_may_have_its_own_rate(tmp_path: Path) -> None:
    with keyed_client("shared", api_keys_file=_keys(tmp_path), rate_limit_per_minute=3) as client:

        def post(key: str) -> int:
            return client.post(
                "/search", json={"query": "q"}, headers={"X-API-Key": key}
            ).status_code

        assert [post("bob-key") for _ in range(3)][-1] == 429
        # Same address, another key: its own bucket, at the server's rate.
        assert [post("dana-key") == 429 for _ in range(4)] == [False, False, False, True]
        assert post("shared") != 429


def test_a_keys_own_rate_applies_with_the_server_limit_off(tmp_path: Path) -> None:
    with keyed_client("shared", api_keys_file=_keys(tmp_path)) as client:
        codes = [
            client.post(
                "/search", json={"query": "q"}, headers={"X-API-Key": "bob-key"}
            ).status_code
            for _ in range(3)
        ]
        assert codes[-1] == 429


def test_keys_expire_can_be_disabled_and_rotate_with_two_hashes(tmp_path: Path) -> None:
    yesterday, tomorrow = date.today() - timedelta(days=1), date.today() + timedelta(days=2)
    old, new = hash_key("old-secret"), hash_key("new-secret")
    text = (
        key_table("gone", "gone-key", "read", ["*"])
        + f"expires = {yesterday.isoformat()}\n"
        + key_table("soon", "soon-key", "read", ["*"])
        + f"expires = {tomorrow.isoformat()}\n"
        + key_table("off", "off-key", "read", ["*"])
        + "disabled = true\n"
        + f'[[key]]\nname = "rot"\nsha256 = ["{old}", "{new}"]\n'
    )
    ring = parse_key_file(text)
    assert ring.match(b"gone-key") is None
    assert ring.match(b"off-key") is None
    assert ring.match(b"soon-key") is not None
    for secret in (b"old-secret", b"new-secret"):
        grant = ring.match(secret)
        assert grant is not None and grant.name == "rot"
    for bad, message in [
        ('expires = "tomorrow"\n', "expires"),
        ("disabled = 1\n", "disabled"),
        ("rate_per_minute = 0\n", "rate_per_minute"),
    ]:
        with pytest.raises(KeyFileError, match=message):
            parse_key_file(key_table("a", "k", "full", ["*"]) + bad)
    with pytest.raises(KeyFileError, match="sha256"):
        parse_key_file('[[key]]\nname = "x"\nsha256 = []\n')


def test_the_doctor_reports_key_use_and_expiry(tmp_path: Path) -> None:
    soon = date.today() + timedelta(days=3)
    path = _keys(tmp_path, key_table("old", "old-key", "read", ["*"]) + "expires = 2020-01-01\n")
    Path(path).write_text(
        Path(path).read_text()
        + key_table("temp", "t", "read", ["*"])
        + f"expires = {soon.isoformat()}\n"
    )
    Path(path).chmod(0o600)
    with keyed_client("shared", api_keys_file=path) as client:
        assert client.get("/documents", headers={"X-API-Key": "bob-key"}).status_code == 200
    messages = " ".join(
        f.message
        for f in diagnose(make_settings(api_keys_file=path), environ={})
        if f.subject == "API_KEYS_FILE"
    )
    assert "old" in messages and "expired" in messages
    assert "temp" in messages and "expires" in messages
    assert "bob" in messages and "last used" in messages


def test_the_doctor_flags_risky_settings() -> None:
    risky = make_settings(
        api_key="short",
        url_ingest_enabled=True,
        url_ingest_allow_private=True,
        cors_allow_origins=["*"],
        qdrant_url="http://qdrant.example.com:6333",
    )
    found = {f.subject for f in diagnose(risky, environ={"FORWARDED_ALLOW_IPS": "*"})}
    assert {
        "FORWARDED_ALLOW_IPS",
        "API_KEY_LENGTH",
        "URL_INGEST_ALLOW_PRIVATE",
        "CORS_ALLOW_ORIGINS",
        "QDRANT_API_KEY",
    } <= found
    safe = make_settings(api_key="k" * 32, qdrant_url="http://qdrant:6333")
    quiet = {f.subject for f in diagnose(safe, environ={})}
    assert not quiet & {
        "FORWARDED_ALLOW_IPS",
        "API_KEY_LENGTH",
        "URL_INGEST_ALLOW_PRIVATE",
        "CORS_ALLOW_ORIGINS",
        "QDRANT_API_KEY",
    }


def test_downloading_an_original_is_audited_and_counted_by_the_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with raw_storage_client(tmp_path, monkeypatch) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        with caplog.at_level(logging.INFO, logger="api.audit"):
            assert client.get("/documents/a.txt/original").status_code == 200
        assert any("document.download" in r.getMessage() for r in caplog.records)
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/documents/folder/a.txt/original")
    assert not is_rate_limited("GET", "/documents/a.txt/outline")
    assert not is_rate_limited("GET", "/documents")


def test_a_bundle_carries_shares_and_the_audit_log_only_when_asked(tmp_path: Path) -> None:
    import io
    import json
    import zipfile

    def settings(side: str) -> dict[str, object]:
        return {"shares_enabled": True, "share_store_path": str(tmp_path / side / "shares.db")}

    def audit_store(side: str) -> dict[object, object]:
        log = AuditLog(str(tmp_path / side / "audit.db"), 1000)
        return {get_audit_log: lambda: log}

    turn = {"question": "q", "answer": "a"}
    with keyed_client("shared", audit_store("old"), **settings("old")) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha", headers=KEY)
        made = client.post("/shares", json={"title": "t", "turns": [turn]}, headers=KEY)
        share_id = made.json()["id"]
        plain = client.get("/admin/migrate/export", headers=KEY)
        full = client.get(
            "/admin/migrate/export",
            params={"include_shares": True, "include_audit": True},
            headers=KEY,
        )
    assert plain.status_code == full.status_code == 200, full.text
    names = set(zipfile.ZipFile(io.BytesIO(plain.content)).namelist())
    assert not names & {"shares.jsonl", "audit.jsonl"}
    with zipfile.ZipFile(io.BytesIO(full.content)) as bundle:
        assert {"shares.jsonl", "audit.jsonl"} <= set(bundle.namelist())
        events = [json.loads(line)["event"] for line in bundle.read("audit.jsonl").splitlines()]
    assert "share.create" in events

    with keyed_client("shared", audit_store("new"), **settings("new")) as client:
        for _ in range(2):  # importing it twice adds nothing twice
            started = client.post(
                "/admin/migrate/import",
                files={"file": ("b.zip", full.content, "application/zip")},
                headers=KEY,
            )
            assert started.status_code == 202, started.text
            _wait_for_import(client, started.json()["import_id"])
        assert client.get(f"/shares/{share_id}", headers=KEY).json()["title"] == "t"
        assert len(client.get("/shares", headers=KEY).json()["shares"]) == 1
        audit = client.get(
            "/admin/audit", params={"event": "share.create", "all_workspaces": True}, headers=KEY
        ).json()["entries"]
        assert len(audit) == 1


def _wait_for_import(client: object, import_id: str) -> None:
    for _ in range(200):
        status = client.get(f"/documents/imports/{import_id}", headers=KEY).json()  # type: ignore[attr-defined]
        if status["state"] not in ("queued", "running"):
            assert status["state"] == "done", status
            return
        time.sleep(0.05)
    raise AssertionError("the import didn't finish")


def test_the_xml_parser_refuses_entity_bombs_and_external_entities() -> None:
    # The parsers read untrusted XML with the standard library (S314): this holds them
    # to the protection that makes that safe.
    from xml.etree import ElementTree

    entities = ['<!ENTITY a0 "' + "a" * 64 + '">']
    entities += [f'<!ENTITY a{i} "' + f"&a{i - 1};" * 10 + '">' for i in range(1, 10)]
    bomb = f"<!DOCTYPE l [{''.join(entities)}]><l>&a9;</l>"
    external = '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/hosts">]><r>&x;</r>'
    for document in (bomb, external):
        with pytest.raises(ElementTree.ParseError):
            ElementTree.fromstring(document)


def test_importing_old_events_never_pushes_this_servers_newer_ones_out(tmp_path: Path) -> None:
    # The log keeps its newest AUDIT_LOG_MAX_ROWS by when things happened: events from
    # a bundle are stored last but are old.
    log = AuditLog(str(tmp_path / "audit.db"), max_rows=100)

    def row(at: float, event: str) -> dict[str, object]:
        return {"created_at": at, "workspace": "default", "event": event, "key": "full"}

    for i in range(60):
        assert log.import_entry(row(2_000_000 + i, "local.event"))
    for i in range(150):
        log.import_entry(row(1_000 + i, "imported.old"))
    assert log.import_entry(row(3_000_000, "local.event"))
    # Enough further imports that the log trims again.
    for i in range(150, 350):
        log.import_entry(row(1_000 + i, "imported.old"))
    entries = log.recent(None, limit=1_000)
    # Every one of this server's: fewer than the cap, and all newer than any imported.
    assert sum(entry.event == "local.event" for entry in entries) == 61
    # Trimmed every so often, so it may hold a little over the cap, never far over.
    assert 100 <= len(entries) <= 200
    # The room left goes to the newest of the imported ones.
    old = [entry.created_at for entry in entries if entry.event == "imported.old"]
    assert max(old) == 1_349 and min(old) > 1_150


@pytest.mark.parametrize(
    "payload",
    [
        ["not a turn"],
        [{"question": "q"}],
        [{"question": "q", "answer": "a", "sources": [{"filename": "a.txt"}]}],
        [],
    ],
)
def test_a_damaged_share_in_a_bundle_is_left_out(tmp_path: Path, payload: list[object]) -> None:
    store = ShareStore(str(tmp_path / "shares.db"), max_per_workspace=5, ttl_seconds=0)
    row = {
        "id": "abc12345xyz",
        "workspace": "default",
        "created_at": 1.0,
        "expires_at": None,
        "created_by": "full",
        "title": "t",
        "payload": payload,
    }
    assert not store.import_row(row)
    assert store.get("abc12345xyz") is None
    # A whole one still imports, and reads as a share.
    assert store.import_row({**row, "payload": [{"question": "q", "answer": "a"}]})
    share = store.get("abc12345xyz")
    assert share is not None and share.turns == 1
    assert [SharedTurn.model_validate(turn).answer for turn in share.payload or []] == ["a"]

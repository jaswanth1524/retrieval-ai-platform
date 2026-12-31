"""People signed in through the proxy, each with the level and workspaces a ``[[user]]``
table of API_KEYS_FILE gives them."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.doctor import _key_file_findings
from api.keys import KeyFileError, key_table, parse_key_file
from tests.routes_http.support import keyed_client, make_settings

SECRET = "s" * 40
ADMIN = {"X-API-Key": "shared"}
PEOPLE = """
[[user]]
name = "alice@example.com"
level = "full"
workspaces = ["*"]

[[user]]
name = "bob"
level = "read"
workspaces = ["legal"]

[[user]]
name = "carol"
level = "full"
workspaces = ["default", "hr"]

[[user]]
name = "dave"
disabled = true
"""


def signed_in(name: str, **more: str) -> dict[str, str]:
    return {"Remote-User": name, "X-DocRAG-Proxy-Secret": SECRET, **more}


@contextmanager
def server(tmp_path: Path, people: str, **settings: Any) -> Generator[tuple[TestClient, Path]]:
    path = tmp_path / "keys.toml"
    path.write_text(people)
    with keyed_client(
        "shared",
        api_keys_file=str(path),
        workspaces_enabled=True,
        trusted_header_user="Remote-User",
        trusted_header_secret=SECRET,
        **settings,
    ) as client:
        for name in ("legal", "hr"):
            assert client.post("/workspaces", json={"name": name}, headers=ADMIN).status_code == 201
        yield client, path


def test_a_person_is_kept_to_their_level_and_workspaces(tmp_path: Path) -> None:
    with server(tmp_path, PEOPLE, trusted_header_level="full") as (client, _):

        def status(name: str, workspace: str, method: str = "GET", path: str = "/documents") -> int:
            headers = signed_in(name, **({"X-Workspace": workspace} if workspace else {}))
            return client.request(method, path, headers=headers).status_code

        everywhere = ("", "legal", "hr")
        assert [status("alice@example.com", w) for w in everywhere] == [200, 200, 200]
        assert [status("bob", w) for w in everywhere] == [403, 200, 403]
        assert [status("carol", w) for w in everywhere] == [200, 403, 200]
        # Bob reads only, whatever TRUSTED_HEADER_LEVEL says.
        assert status("bob", "legal", "DELETE", "/documents/a.md") == 403
        assert status("carol", "hr", "DELETE", "/documents/a.md") == 404
        # What spans every workspace needs somebody who may use them all.
        for path in ("/admin/doctor", "/metrics"):
            assert status("alice@example.com", "", path=path) == 200
            assert status("carol", "", path=path) == 403
        listed = client.get("/workspaces", headers=signed_in("bob")).json()["workspaces"]
        assert listed == ["legal"]
        assert client.get("/access", headers=signed_in("bob")).json() == {
            "access": "read",
            "key_name": "user:bob",
            "workspaces": ["legal"],
        }


def test_once_people_are_listed_nobody_else_is_let_in(tmp_path: Path) -> None:
    with server(tmp_path, PEOPLE) as (client, path):
        for name in ("mallory", "Bob", "dave", "*"):
            refused = client.get("/documents", headers=signed_in(name))
            assert refused.status_code == 403, name
            assert "API_KEYS_FILE" not in refused.text
        # A key still works beside the sign-in, and stays the judge of its request.
        assert client.get("/documents", headers=signed_in("mallory", **ADMIN)).status_code == 200

        path.write_text(PEOPLE + '\n[[user]]\nname = "*"\nlevel = "read"\nworkspaces = ["hr"]\n')
        hr = {"X-Workspace": "hr"}
        assert client.get("/documents", headers=signed_in("mallory", **hr)).status_code == 200
        assert client.get("/documents", headers=signed_in("mallory")).status_code == 403
        # Switched off by name: not let back in as anyone.
        assert client.get("/documents", headers=signed_in("dave", **hr)).status_code == 403
        access = client.get("/access", headers=signed_in("mallory")).json()
        assert access["key_name"] == "user:mallory"


def test_a_file_that_no_longer_reads_lets_no_one_in_by_name(tmp_path: Path) -> None:
    """Everyone would otherwise get every workspace the moment somebody mistyped it."""

    with server(tmp_path, PEOPLE) as (client, path):
        path.write_text(PEOPLE + "\nnonsense = [")
        assert client.get("/documents", headers=signed_in("bob")).status_code == 403
        assert client.get("/documents", headers=signed_in("alice@example.com")).status_code == 403
        assert client.get("/documents", headers=ADMIN).status_code == 200


def test_a_file_of_keys_alone_changes_nothing_for_people(tmp_path: Path) -> None:
    with server(tmp_path, key_table("ci", "ci-key", "read", ["hr"])) as (client, _):
        assert client.get("/documents", headers=signed_in("anyone")).status_code == 200
        assert client.delete("/documents/a.md", headers=signed_in("anyone")).status_code == 403


def test_people_dont_see_each_others_chats(tmp_path: Path) -> None:
    people = PEOPLE + '\n[[user]]\nname = "erin"\nworkspaces = ["hr"]\n'
    chats = {"chat_history_enabled": True, "chat_history_path": str(tmp_path / "chats.db")}
    with server(tmp_path, people, **chats) as (client, _):
        hr = {"X-Workspace": "hr"}
        turns = [{"id": "t1", "role": "user", "content": "How much leave?", "sources": []}]
        chat = {"id": "c1", "title": "Pay", "createdAt": 1, "updatedAt": 1, "turns": turns}
        chat["workspace"] = "hr"
        body = {"base_revision": 0, "conversation": chat}
        saved = client.put("/chats/c1", json=body, headers=signed_in("erin", **hr))
        assert saved.status_code in (200, 201), saved.text
        assert "c1" in [
            each["id"]
            for each in client.get("/chats", headers=signed_in("erin", **hr)).json()["chats"]
        ]
        assert "c1" not in [
            each["id"]
            for each in client.get("/chats", headers=signed_in("carol", **hr)).json()["chats"]
        ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[[user]]\nlevel = 'read'\n", "name"),
        ("[[user]]\nname = 'a'\n[[user]]\nname = 'a'\n", "twice"),
        ("[[user]]\nname = 'a'\nlevel = 'admin'\n", "level"),
        ("[[user]]\nname = 'a'\nworkspaces = 'hr'\n", "workspaces"),
        ("[[user]]\nname = 'a'\nsha256 = 'x'\n", "unknown field"),
        ("[user]\nname = 'a'\n", r"\[\[user\]\]"),
        ("[[person]]\nname = 'a'\n", "unknown table"),
    ],
)
def test_a_wrong_entry_is_said(text: str, message: str) -> None:
    with pytest.raises(KeyFileError, match=message):
        parse_key_file(text)


def test_the_doctor_says_when_the_list_does_nothing(tmp_path: Path) -> None:
    path = tmp_path / "keys.toml"
    path.write_text(PEOPLE)
    path.chmod(0o600)
    found = _key_file_findings(make_settings(api_keys_file=str(path)))
    said = " ".join(finding.message for finding in found)
    assert "TRUSTED_HEADER_USER" in said
    assert "WORKSPACES_ENABLED" in said and "carol" in said

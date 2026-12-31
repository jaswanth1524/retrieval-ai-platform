"""``docrag registers`` and ``docrag extract --keep-as``, over a server's routes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.test_cli import mock_client, run

REGISTER = {
    "id": "g1",
    "name": "Contracts",
    "fields": [{"name": "value"}, {"name": "start"}],
    "tags": ["supplier"],
    "all_documents": False,
    "documents": 3,
    "waiting": 1,
    "failed": 1,
    "updating": True,
}
ROWS: list[dict[str, Any]] = [
    {
        "filename": "a.pdf",
        "state": "changed",
        "values": [
            {
                "field": "value",
                "status": "found",
                "value": "40,000 EUR",
                "sources": [{"page": 3, "section": "", "chunk_id": "c"}],
            },
            {"field": "start", "status": "not_found"},
        ],
    },
    {"filename": "b.pdf", "state": "waiting", "uncertain": ["value"]},
    {"filename": "c.pdf", "state": "failed", "error": "no table came", "uncertain": ["value"]},
]


class Server:
    def __init__(self, *registers: dict[str, Any], page: int = 500) -> None:
        self.registers = list(registers)
        self.page = page
        self.calls: list[tuple[str, str, str]] = []
        self.bodies: list[dict[str, Any]] = []
        self.extraction_state = "done"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path, request.url.query.decode()))
        if request.content:
            self.bodies.append(json.loads(request.content))
        if path == "/extractions":
            return httpx.Response(202, json={"extraction_id": "x1", "total": 1})
        if path.startswith("/extractions/"):
            job = {"state": self.extraction_state, "fields": ["value"], "rows": [], "total": 1}
            return httpx.Response(200, json={"extraction_id": "x1", "done": 0, **job})
        if path == "/registers" and request.method == "POST":
            return httpx.Response(201, json=REGISTER)
        if path == "/registers":
            return httpx.Response(200, json={"registers": self.registers})
        if path.endswith("/csv"):
            return httpx.Response(200, text="document,value\r\na.pdf,é\r\n")
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.method == "GET":
            offset = int(request.url.params["offset"])
            body = {"rows": ROWS[offset : offset + self.page], "total": 3, "uncertain": 2}
            return httpx.Response(200, json={"register_info": REGISTER, **body})
        return httpx.Response(202, json={**REGISTER, "name": "Suppliers"})


def test_the_list_says_what_each_covers_and_what_waits() -> None:
    code, out = run(mock_client(Server(REGISTER)), "registers")
    assert code == 0
    assert out.splitlines() == [
        "g1  Contracts",
        "  fields: value, start",
        "  3 document(s) tagged supplier, 1 to read, 1 couldn't be read",
    ]
    assert run(mock_client(Server()), "registers")[1] == "no registers in this workspace\n"
    assert json.loads(run(mock_client(Server(REGISTER)), "registers", "--json")[1]) == [REGISTER]


def test_one_is_shown_filtered_by_its_name_with_what_could_not_be_compared() -> None:
    server = Server(REGISTER)
    code, out = run(
        mock_client(server),
        *("registers", "show", "contracts", "--filter", "value >= 40,000 EUR"),
        *("--filter", "start<2026-04-01", "--sort", "value", "--desc"),
    )
    assert code == 0
    query = httpx.QueryParams(server.calls[-1][2])
    assert query.get_list("filter") == ["value >= 40,000 EUR", "start<2026-04-01"]
    assert (query["sort"], query["descending"]) == ("value", "true")
    assert out.splitlines() == [
        "a.pdf (changed since, to be read again)",
        "  value: 40,000 EUR (p. 3)",
        "  start: not found",
        "b.pdf (not read yet)",
        "  not compared: value",
        "c.pdf (not read: no table came)",
        "  not compared: value",
        "3 document(s); 2 couldn't be compared and stay listed",
    ]


def test_every_page_is_read_and_json_is_whole() -> None:
    server = Server(REGISTER, page=2)
    code, out = run(mock_client(server), "registers", "show", "g1", "--json")
    assert code == 0
    assert [row["filename"] for row in json.loads(out)["rows"]] == ["a.pdf", "b.pdf", "c.pdf"]
    offsets = [httpx.QueryParams(call[2])["offset"] for call in server.calls if call[2]]
    assert offsets == ["0", "2"]


def test_the_csv_is_the_servers() -> None:
    server = Server(REGISTER)
    code, out = run(
        mock_client(server), "registers", "show", "g1", "--csv", "--filter", "value ~ EUR"
    )
    assert (code, out) == (0, "document,value\na.pdf,é\n")
    assert server.calls[-1][1:] == ("/registers/g1/csv", "filter=value+~+EUR")


def test_renamed_read_again_and_deleted() -> None:
    server = Server(REGISTER)
    client = mock_client(server)
    assert run(client, "registers", "rename", "Contracts", "Suppliers") == (
        0,
        "renamed g1: Suppliers\n",
    )
    assert server.bodies == [{"name": "Suppliers"}]
    assert run(client, "registers", "run", "g1")[0] == 0
    assert run(client, "registers", "delete", "g1") == (0, "deleted g1\n")
    assert json.loads(run(client, "registers", "delete", "g1", "--json")[1]) == {"deleted": "g1"}
    changes = [call[:2] for call in server.calls if call[0] != "GET"]
    assert changes[:3] == [
        ("PATCH", "/registers/g1"),
        ("POST", "/registers/g1/run"),
        ("DELETE", "/registers/g1"),
    ]


def test_a_name_two_registers_have_is_not_guessed(capsys: pytest.CaptureFixture[str]) -> None:
    server = Server(REGISTER, {**REGISTER, "id": "g2", "name": "CONTRACTS"})
    assert run(mock_client(server), "registers", "delete", "Contracts")[0] == 1
    assert "g1, g2" in capsys.readouterr().err
    assert run(mock_client(server), "registers", "delete", "Leases")[0] == 1
    assert all(call[0] == "GET" for call in server.calls)


@pytest.mark.parametrize(
    "arguments",
    [
        ("show",),
        ("rename", "g1"),
        ("list", "g1"),
        ("show", "g1", "extra"),
        ("list", "--filter", "value > 1"),
        ("delete", "g1", "--sort", "value"),
        ("run", "g1", "--csv"),
        ("show", "g1", "--desc"),
        ("show", "g1", "--csv", "--json"),
    ],
)
def test_what_an_action_does_not_take_is_refused(arguments: tuple[str, ...]) -> None:
    server = Server(REGISTER)
    assert run(mock_client(server), "registers", *arguments)[0] == 2
    assert server.calls == []


EXTRACT = ("extract", "--field", "value", "--doc", "a.pdf", "--poll", "0")


def test_an_extraction_is_kept(capsys: pytest.CaptureFixture[str]) -> None:
    server = Server()
    code, _ = run(mock_client(server), *EXTRACT, "--keep-as", "Contracts", "--keep-tag", "supplier")
    assert code == 0
    assert server.bodies[-1] == {"name": "Contracts", "extraction_id": "x1", "tags": ["supplier"]}
    assert "g1" in capsys.readouterr().err
    run(mock_client(server), *EXTRACT, "--keep-as", "Contracts", "--keep-all")
    assert server.bodies[-1] == {
        "name": "Contracts",
        "extraction_id": "x1",
        "all_documents": True,
    }


def test_registers_being_off_is_said_before_a_model_call_is_spent() -> None:
    calls: list[str] = []

    def off(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(404, json={"detail": "Registers are off (REGISTER_STORE_PATH)."})

    assert run(mock_client(off), *EXTRACT, "--keep-as", "Contracts")[0] == 1
    assert calls == ["/registers"]


def test_an_unfinished_extraction_is_not_kept(capsys: pytest.CaptureFixture[str]) -> None:
    server = Server()
    server.extraction_state = "cancelled"
    assert run(mock_client(server), *EXTRACT, "--keep-as", "Contracts")[0] == 1
    assert ("POST", "/registers", "") not in server.calls
    assert "not kept" in capsys.readouterr().err


@pytest.mark.parametrize(
    "flags",
    [
        ("--keep-all",),
        ("--keep-tag", "hr"),
        ("--keep-as", "C", "--keep-all", "--keep-tag", "hr"),
    ],
)
def test_what_to_cover_needs_a_register_and_one_answer(flags: tuple[str, ...]) -> None:
    server = Server()
    assert run(mock_client(server), *EXTRACT, *flags)[0] == 2
    assert server.calls == []

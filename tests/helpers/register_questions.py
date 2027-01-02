"""Questions answered with a register's rows, over four small leases."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.extraction_types import ExtractionField
from api.generation import ChatMessage
from api.question_registers import SYSTEM_PROMPT
from api.registers import Register, RegisterStore, StoredRow, register_store
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

LEASES = {
    "oak.txt": ("Oak Ltd", "31 March 2027", "12,000 EUR"),
    "elm.txt": ("Elm GmbH", "30 June 2028", "48,000 EUR"),
    "ash.txt": ("Ash SA", "15 May 2027", "9,500 EUR"),
    "fig.txt": ("Fig BV", None, "20,000 EUR"),
}
FIELDS = (
    ExtractionField("tenant", "who rents"),
    ExtractionField("end date", "when it ends"),
    ExtractionField("rent", "a year"),
)
QUESTION = "Which leases end in 2027?"
PLAN: dict[str, Any] = {
    "table": "Leases",
    "filters": [{"field": "end date", "test": "=", "value": "2027"}],
    "show": [],
    "missing": [],
}
ANSWER = "Oak Ltd [1] and Ash SA [2]."


def lease(name: str) -> bytes:
    tenant, end, rent = LEASES[name]
    ends = f"The lease ends on {end}." if end else "The lease runs until further notice."
    return f"The tenant is {tenant}. {ends} The rent is {rent} a year.".encode()


class RegisterGenerator:
    """Fills in ``plan`` when asked for a filter, and otherwise answers."""

    def __init__(self, plan: Any = PLAN, answer: str = ANSWER) -> None:
        self.plan, self.answer = plan, answer
        self.planned: list[str] = []
        self.prompts: list[str] = []

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if messages[0]["content"] == SYSTEM_PROMPT:
            self.planned.append(messages[-1]["content"])
            if isinstance(self.plan, Exception):
                raise self.plan
            return self.plan if isinstance(self.plan, str) else json.dumps(self.plan)
        self.prompts.append(messages[-1]["content"])
        return self.answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        yield self.complete(messages, settings)


def stored_row(name: str, chunk_id: str, content: bytes | None = None) -> StoredRow:
    """What was read of a lease, from ``content`` (its text as it is, by default)."""

    sha = hashlib.sha256(content or lease(name)).hexdigest()
    values = []
    for field, value in zip(FIELDS, LEASES[name], strict=True):
        source = {"page": 1, "section": None, "chunk_id": chunk_id, "quotes": [value]}
        values.append(
            {
                "field": field.name,
                "status": "found" if value else "not_found",
                "value": value,
                "sources": [source] if value else [],
            }
        )
    return StoredRow(name, content=sha, values=tuple(values), read_at=time.time(), tried=sha)


class Leases:
    """A server with the leases and their register."""

    def __init__(self, client: TestClient, store: RegisterStore) -> None:
        self.client, self.store = client, store

    def chunk_id(self, name: str) -> str:
        chunks = self.client.get(f"/documents/{name}/content").json()["chunks"]
        return str(chunks[0]["chunk_id"])

    def keep(self, *rows: StoredRow, documents: Sequence[str] = tuple(LEASES)) -> None:
        register = Register(
            "leases1", "", "Leases", FIELDS, tuple(documents), (), time.time(), "someone"
        )
        assert self.store.put_back(register, list(rows))

    def ask(self, question: str = QUESTION, **body: Any) -> dict[str, Any]:
        response = self.client.post("/questions", json={"question": question, **body})
        assert response.status_code == 200, response.text
        return dict(response.json())

    def events(self, question: str = QUESTION, **body: Any) -> list[dict[str, Any]]:
        response = self.client.post("/questions/stream", json={"question": question, **body})
        lines = response.text.splitlines()
        return [json.loads(line[5:]) for line in lines if line.startswith("data:")]


@contextmanager
def leases(
    tmp_path: Path, generator: RegisterGenerator, *, register: bool = True, **settings: Any
) -> Iterator[Leases]:
    clear_dependency_caches()
    tmp_path.mkdir(exist_ok=True)
    path = str(tmp_path / "registers.db")
    values = {
        "register_answers": True,
        "register_store_path": path,
        "chunk_size_tokens": 200,
        **settings,
    }
    app = hermetic_app(made := make_settings(**values), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: generator
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api.main.get_app_settings", lambda: made)
        patch.setattr("api.dependencies.get_app_settings", lambda: made)
        with TestClient(app) as client:
            # The server's own store, which counts the changes its cache goes by.
            assert (store := register_store(path)) is not None
            world = Leases(client, store)
            for name in LEASES:
                assert upload_and_wait(client, name, lease(name))["state"] == "done"
            if register:
                world.keep(*(stored_row(name, world.chunk_id(name)) for name in LEASES))
            yield world
    clear_dependency_caches()

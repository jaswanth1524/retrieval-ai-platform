"""Questions that are worked out over a small sales sheet."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.generation import ChatMessage
from api.question_calculations import SYSTEM_PROMPT
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app, make_settings

SALES = b"Region,Month,Q1\nNorth,Jan,1200.5\nSouth,Jan,300\nNorth,Feb,99.5\nNorth,Mar,n/a\n"


PLAN: dict[str, Any] = {
    "calculate": True,
    "sheet": None,
    "operation": "sum",
    "column": "Q1",
    "filters": [{"column": "Region", "test": "equals", "value": "North"}],
    "group_by": None,
}


QUESTION = "What is the total of Q1 for the North region?"


ANSWER = "The total of Q1 for the North region is 1,300 [1]."


class PlanningGenerator:
    """Fills in ``plan`` when asked to, and otherwise answers."""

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


@contextmanager
def asking(tmp_path: Path, generator: PlanningGenerator, **settings: Any) -> Iterator[TestClient]:
    clear_dependency_caches()
    values = {
        "raw_document_dir": str(tmp_path / "raw"),
        "spreadsheet_calculations": True,
        "chunk_size_tokens": 200,
        **settings,
    }
    app = hermetic_app(made := make_settings(**values), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: generator
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api.main.get_app_settings", lambda: made)
        patch.setattr("api.dependencies.get_app_settings", lambda: made)
        with TestClient(app) as client:
            yield client
    clear_dependency_caches()


def ask_about_sales(client: TestClient, question: str = QUESTION, **body: Any) -> dict[str, Any]:
    response = client.post("/questions", json={"question": question, **body})
    assert response.status_code == 200, response.text
    return dict(response.json())


def stream_events(client: TestClient, question: str = QUESTION) -> list[dict[str, Any]]:
    response = client.post("/questions/stream", json={"question": question})
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]

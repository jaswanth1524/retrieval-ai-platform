"""Checking a pasted text against the documents, sentence by sentence."""

from __future__ import annotations

from typing import Any

import pytest
from qdrant_client import QdrantClient


def test_a_pasted_text_is_checked_sentence_by_sentence_against_the_documents() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    with TestClient(hermetic_app(route_settings(), QdrantClient(":memory:"))) as client:
        assert (
            upload_and_wait(
                client, "leave.txt", b"Leave\nStaff get 28 days of annual leave each year."
            )["state"]
            == "done"
        )
        text = (
            "Staff get 28 days of annual leave. Staff get 30 days of annual leave [1]. "
            "The moon is made of green cheese. Hi."
        )
        response = client.post("/questions/verify", json={"text": text})
        assert response.status_code == 200
        checks = response.json()["sentences"]
        assert [c["status"] for c in checks] == [
            "supported",
            "numbers_differ",
            "unsupported",
            "no_claim",
        ]
        assert checks[0]["filename"] == "leave.txt" and "28 days" in checks[0]["quote"]
        assert checks[1]["missing_numbers"] == ["30"]
        assert client.post("/questions/verify", json={"text": "  "}).status_code in (400, 422)
    clear_dependency_caches()


def test_docrag_verify_prints_each_sentence_and_fails_on_an_unsupported_one(
    tmp_path: Any,
) -> None:
    import argparse
    import io

    from cli.question_commands import cmd_verify

    class _Client:
        def verify(self, text: str, filenames: Any, tags: Any) -> dict[str, Any]:
            return {
                "sentences": [
                    {
                        "sentence": "Leave is 28 days.",
                        "status": "supported",
                        "filename": "a.md",
                        "page": 1,
                        "section": "Leave",
                        "quote": "28 days of leave",
                    },
                    {
                        "sentence": "Pay is 9 euros.",
                        "status": "numbers_differ",
                        "filename": "a.md",
                        "page": 2,
                        "section": "Pay",
                        "quote": "Pay is 10 euros",
                        "missing_numbers": ["9"],
                    },
                ],
                "more": False,
            }

    draft = tmp_path / "draft.txt"
    draft.write_text("Leave is 28 days. Pay is 9 euros.", encoding="utf-8")
    out = io.StringIO()
    code = cmd_verify(
        _Client(),  # type: ignore[arg-type]
        argparse.Namespace(path=str(draft), file=None, tag=None, json=False),
        out,
    )
    assert code == 1
    text = out.getvalue()
    assert "ok  Leave is 28 days." in text and "not in it: 9" in text


def test_a_verify_whose_client_left_stops_before_the_next_sentence() -> None:
    from api.verify import VerifyAbandoned, verify_text

    searched: list[str] = []
    asked = iter([False, True])

    def search(sentence: str) -> list[Any]:
        searched.append(sentence)
        return []

    with pytest.raises(VerifyAbandoned):
        verify_text(
            "Staff get 28 days of leave. Pay is monthly on the 25th.",
            search,
            lambda: next(asked),
        )
    assert searched == ["Staff get 28 days of leave."]


def _passage(text: str) -> Any:
    from api.reranking import RerankedChunk

    return RerankedChunk("p1", "leave.txt", 1, "Leave", "c1", text, 0.5, 0.9)


def test_verify_finds_a_number_in_the_matched_passages_neighbours() -> None:
    from api.verify import check_sentence

    passage = _passage("Staff take annual leave days after the first year of service.")
    sentence = "Staff take 42 annual leave days after the first year."
    alone = check_sentence(sentence, lambda _: [passage])
    assert alone.status == "numbers_differ" and alone.missing_numbers == ("42",)
    widened = check_sentence(
        sentence, lambda _: [passage], lambda chunk: chunk.text + " The allowance is 42 days."
    )
    assert widened.status == "supported"


def test_verify_searches_a_repeated_sentence_once() -> None:
    from api.verify import verify_text

    searched: list[str] = []

    def search(sentence: str) -> list[Any]:
        searched.append(sentence)
        return []

    checks, _ = verify_text(
        "Staff get leave every year. Staff get leave every year. Pay is monthly here.",
        search,
    )
    assert len(checks) == 3
    assert searched == ["Staff get leave every year.", "Pay is monthly here."]


def test_verify_with_a_scope_naming_no_document_says_so_and_searches_nothing() -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        text = {"text": "Alpha beta gamma delta are documented here."}
        typo = client.post("/questions/verify", json={**text, "filenames": ["gide.txt"]}).json()
        assert typo == {"sentences": [], "more": False, "empty_scope": True}
        scoped = client.post("/questions/verify", json={**text, "filenames": ["guide.txt"]})
        assert scoped.json()["empty_scope"] is False and scoped.json()["sentences"]
    clear_dependency_caches()

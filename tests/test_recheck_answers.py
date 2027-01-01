"""A saved answer checked again against the documents as they are now."""

from __future__ import annotations

from typing import Any

import pytest

from api.dependencies import clear_dependency_caches
from api.verify import recheck
from tests.helpers.answers import LEAVE_DOC, answering_client, bare_passage, policy_passage
from tests.routes_http.support import keyed_client, upload_and_wait


def test_a_saved_answer_is_rechecked_against_the_documents_as_they_are_now() -> None:
    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    with answering_client(answer, chunk_size_tokens=200) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        asked = client.post("/questions", json={"question": "leave?"}).json()
        sources = [
            {k: s[k] for k in ("source_number", "filename", "chunk_id")} for s in asked["sources"]
        ]
        body = {"answer": asked["answer"], "sources": sources}

        same = client.post("/questions/recheck", json=body).json()
        assert [s["state"] for s in same["sources"]] == ["unchanged"]
        assert same["still_holds"] is True and same["sentences"][0]["status"] == "supported"

        changed_doc = LEAVE_DOC.replace(b"28", b"35")
        assert upload_and_wait(client, "leave.txt", changed_doc)["state"] == "done"
        changed = client.post("/questions/recheck", json=body).json()
        assert [s["state"] for s in changed["sources"]] == ["changed"]
        assert changed["sentences"][0]["status"] == "numbers_differ"
        assert changed["still_holds"] is False

        assert client.delete("/documents/leave.txt").status_code in (200, 204)
        gone = client.post("/questions/recheck", json=body).json()
        assert [s["state"] for s in gone["sources"]] == ["deleted"]
        assert gone["sentences"][0]["status"] == "unsupported" and gone["still_holds"] is False
    clear_dependency_caches()


def _saved(client: Any, answer: str) -> dict[str, Any]:
    asked = client.post("/questions", json={"question": "leave?"}).json()
    sources = [
        {k: s[k] for k in ("source_number", "filename", "chunk_id")} for s in asked["sources"]
    ]
    return {"answer": answer, "sources": sources}


def test_a_recheck_searches_a_changed_document_once_per_sentence(monkeypatch: Any) -> None:
    from api.pipeline_core import PipelineCore

    calls: list[str] = []
    original = PipelineCore.retrieve

    def counting(self: Any, question: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(question)
        return original(self, question, *args, **kwargs)

    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    with answering_client(answer, chunk_size_tokens=200) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        body = _saved(client, answer)
        # The same changed passage cited under many numbers: one search, not one each.
        source = body["sources"][0]
        body["sources"] = [{**source, "source_number": n} for n in range(1, 11)]
        assert (
            upload_and_wait(client, "leave.txt", LEAVE_DOC.replace(b"28", b"35"))["state"] == "done"
        )
        monkeypatch.setattr(PipelineCore, "retrieve", counting)
        changed = client.post("/questions/recheck", json=body).json()
        assert [s["state"] for s in changed["sources"]] == ["changed"] * 10
        assert changed["sentences"][0]["status"] == "numbers_differ"
        assert len(calls) == 1
    clear_dependency_caches()


def test_a_recheck_says_when_it_left_sentences_unchecked() -> None:
    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    with answering_client(answer, chunk_size_tokens=200) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        body = _saved(client, " ".join([answer] * 25))
        result = client.post("/questions/recheck", json=body).json()
        assert len(result["sentences"]) == 20 and result["more"] is True
        assert result["still_holds"] is False
        short = client.post("/questions/recheck", json=_saved(client, answer)).json()
        assert short["more"] is False and short["still_holds"] is True
    clear_dependency_caches()


def test_a_recheck_flags_a_citation_to_no_source_as_the_self_check_does() -> None:
    text = "Staff take annual leave of 28 days after asking their manager."
    checks, _ = recheck(f"{text[:-1]} [9].", {1: [bare_passage(text)]})
    assert [check.status for check in checks] == ["unsupported"]


def test_a_recheck_of_five_documents_searches_only_the_one_that_changed(
    monkeypatch: Any,
) -> None:
    from api.pipeline_core import PipelineCore

    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    scopes: list[Any] = []
    original = PipelineCore.retrieve

    def watching(self: Any, question: str, *args: Any, **kwargs: Any) -> Any:
        scopes.append(kwargs.get("filenames"))
        return original(self, question, *args, **kwargs)

    with answering_client(answer, chunk_size_tokens=200) as client:
        sources = []
        for number in range(1, 6):
            name = f"doc{number}.txt"
            assert (
                upload_and_wait(client, name, LEAVE_DOC + b" " + name.encode())["state"] == "done"
            )
            asked = client.post(
                "/questions", json={"question": "leave?", "filenames": [name]}
            ).json()
            sources.append(
                {
                    "source_number": number,
                    "filename": name,
                    "chunk_id": asked["sources"][0]["chunk_id"],
                }
            )
        changed = LEAVE_DOC.replace(b"28", b"35")
        assert upload_and_wait(client, "doc1.txt", changed)["state"] == "done"
        monkeypatch.setattr(PipelineCore, "retrieve", watching)
        result = client.post(
            "/questions/recheck", json={"answer": answer, "sources": sources}
        ).json()
        assert [s["state"] for s in result["sources"]] == ["changed"] + ["unchanged"] * 4
        assert scopes == [["doc1.txt"]]
    clear_dependency_caches()


KEY = {"X-API-Key": "shared"}


def test_a_recheck_of_unchanged_sources_finds_nothing_wrong() -> None:
    now = policy_passage("The current policy allows fourteen days of remote work a year.", 1)
    old = policy_passage("The archived policy allowed ten days of remote work a year.", 2)
    both = "The current policy allows 14 days of remote work, the archived policy 10 days [1][2]."
    checks, _ = recheck(both, {1: [now], 2: [old]})
    assert [check.status for check in checks] == ["supported"]
    checks, _ = recheck("The documents do not mention parental leave.", {1: [now]})
    assert [check.status for check in checks] == ["no_claim"]
    # One that did change is still found.
    changed = policy_passage("The archived policy allowed twelve days of remote work a year.", 2)
    checks, _ = recheck(both, {1: [now], 2: [changed]})
    assert [check.status for check in checks] == ["numbers_differ"]


def test_a_verify_refused_as_busy_is_not_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from api.routes import search

    charged: list[int] = []
    released: list[bool] = []
    monkeypatch.setattr(search, "charge_runs", lambda request, runs, counted: charged.append(runs))

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise HTTPException(status_code=429, detail="busy")

    with keyed_client("shared") as client:
        monkeypatch.setattr(search, "question_slot", busy)
        text = {"text": "Alpha is documented. Beta is too."}
        assert client.post("/questions/verify", json=text, headers=KEY).status_code == 429
        assert charged == []

        # The slot is given back when the charge is what refuses it.
        monkeypatch.setattr(search, "question_slot", lambda *a, **k: lambda: released.append(True))
        monkeypatch.setattr(search, "charge_runs", busy)
        assert client.post("/questions/verify", json=text, headers=KEY).status_code == 429
        assert released == [True]

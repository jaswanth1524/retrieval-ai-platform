"""The self-check of a long answer: every sentence is looked at, and what isn't is said."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.citations import SourceCitation
from api.dependencies import clear_dependency_caches, get_generator
from api.settings import AppSettings
from api.verify import MAX_VERIFY_SENTENCES, self_check, verify_text
from tests.routes_http.support import hermetic_app, parse_sse_events, upload_and_wait
from tests.routes_http.support import make_settings as route_settings

PASSAGE = "Staff take annual leave of 28 days after asking their manager in writing."


def _source(number: int, text: str) -> SourceCitation:
    return SourceCitation(
        source_number=number,
        filename=f"{number}.md",
        page=1,
        section="",
        chunk_id=f"c{number}",
        text=text,
    )


def _answer(sentences: int, wrong: int) -> str:
    """So many right sentences, the ``wrong``-th with another figure."""

    said = [f"Staff in office {n} take annual leave of 28 days [1]." for n in ["one"] * sentences]
    said[wrong - 1] = "Staff take annual leave of 35 days [1]."
    return " ".join(said).replace(" in office one", "")


@pytest.mark.parametrize("wrong", [31, 200])
def test_a_wrong_figure_late_in_a_long_answer_is_found(wrong: int) -> None:
    checks = self_check(_answer(200, wrong), [_source(1, PASSAGE)])
    assert len(checks) == 200
    flagged = [n for n, check in enumerate(checks, start=1) if check.status != "supported"]
    assert flagged == [wrong]


def test_checking_a_text_against_all_documents_keeps_its_limit() -> None:
    checks, more = verify_text(_answer(31, 31), lambda _: [])
    assert (len(checks), more) == (MAX_VERIFY_SENTENCES, True) == (20, True)


def test_the_reranker_is_asked_about_as_many_sentences_as_before() -> None:
    asked: list[str] = []

    def meaning(claim: str, texts: Sequence[str]) -> list[float]:
        asked.append(claim)
        return [0.9 for _ in texts]

    answer = " ".join(f"The moon orbits planet {n} every month in silence [1]." for n in "ab" * 20)
    checks = self_check(answer, [_source(1, PASSAGE)], meaning=meaning, meaning_bar=0.5)
    assert len(asked) == 20
    assert [check.status for check in checks] == ["supported"] * 20 + ["unsupported"] * 20


def test_a_long_answer_over_long_passages_is_checked_quickly() -> None:
    long = " ".join(f"Rule {n}: the fee for item {n} is {n * 3} euros a month." for n in range(150))
    sources = [_source(n, f"{long} {PASSAGE} Part {n}.") for n in range(1, 9)]
    answer = " ".join(f"The fee for item {n} is {n * 3} euros a month." for n in range(1, 201))
    started = time.process_time()
    assert len(self_check(answer, sources)) == 200
    assert time.process_time() - started < 5


class _Says:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
        return self.text

    def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
        yield self.text


@pytest.mark.parametrize(("sentences", "more"), [(31, False), (201, True)])
def test_the_response_says_whether_sentences_were_left_out(sentences: int, more: bool) -> None:
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(citation_retry_enabled=False, followups_enabled=False, chunk_size_tokens=64),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: _Says(_answer(sentences, 31))
    with TestClient(app) as client:
        assert upload_and_wait(client, "leave.txt", PASSAGE.encode())["state"] == "done"
        body = {"question": "leave?", "use_cache": False}
        sync = client.post("/questions", json=body).json()
        assert sync["verification"][30]["status"] == "numbers_differ"
        assert sync["verification_more"] is more
        events = parse_sse_events(client.post("/questions/stream", json=body).text)
        done = next(event for event in events if event["type"] == "done")
        assert len(done["verification"]) == len(sync["verification"])
        assert done.get("verification_more", False) is more

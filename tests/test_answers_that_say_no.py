"""A denial the cited passage states ("does not provide parking") is an answer; a refusal
that cites ("don't mention parking") stays one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.citation_refusals import answer_status
from api.dependencies import clear_dependency_caches, get_generator
from api.settings import AppSettings
from tests.routes_http.support import hermetic_app, make_settings, parse_sse_events, upload_and_wait

NO_PARKING = "The company does not provide parking for contractors at any of its offices."

DENIALS = [
    ("The policy does not provide parking for contractors [1].", NO_PARKING),
    ("The policy does not provide parking for contractors. [1]", NO_PARKING),
    ("The policy does not provide parking for contractors [1].", "Contractors get no parking."),
    (
        "The policy doesn't provide parking for contractors [1].",
        "Parking for contractors isn't available.",
    ),
    ("The policy does not provide parking [1].", "Parking is not available at any office."),
    ("None of the documents require a permit [1].", "No permit is required for small repairs."),
    (
        "None of the documents requires a permit for small repairs [1].",
        "Small repairs do not require a permit.",
    ),
    (
        "The handbook does not include lunch in the daily allowance [1].",
        "The daily allowance covers travel. Lunch is not included in the allowance paid daily.",
    ),
    (
        "The policy does not provide parking for contractors [1]. The documents do not mention "
        "visitors [1].",
        NO_PARKING,
    ),
]

REFUSALS = [
    # The passage says no to something else, though it names all the answer does.
    *(
        ("The policy does not provide parking for contractors [1].", passage)
        for passage in (
            "Contractors get parking at no extra cost.",
            "Contractors may use the parking without a permit.",
            "Parking for contractors is not limited to weekdays.",
            "There is no limit on parking for contractors.",
            "Contractors pay no parking fee.",
            "Contractors get no discount on parking.",
            "The company does not require contractors to pay for parking.",
            "Contractors do not have to pay for parking.",
            "Contractors do not get a discount on parking.",
            "Parking fees for contractors are not included in the invoice.",
        )
    ),
    (
        "None of the documents require a permit for small repairs [1].",
        "Small repairs require a permit, which is not provided on site.",
    ),
    ("[1] and [2] don't mention parking.", "Pets are not allowed in the office."),
    ("The documents do not mention parking for contractors [1].", NO_PARKING),
    ("The policy does not specify the parking fee for contractors [1].", NO_PARKING),
    ("The policy does not provide information about parking [1].", NO_PARKING),
    ("The policy does not provide any details on contractors' parking [1].", NO_PARKING),
    ("The policy does not provide parking rates for contractors [1].", NO_PARKING),
    ("The policy does not provide guidance on whether contractors may park [1].", NO_PARKING),
    ("The policy does not provide parking for visitors [1].", NO_PARKING),
    (
        "The policy does not provide parking for contractors [1].",
        "Contractors pay for parking. Pets are not allowed.",
    ),
    (
        "The policy does not provide parking for contractors [1].",
        "Contractors get parking but not lunch.",
    ),
    ("None of the documents mention a permit [1].", "No permit is required for repairs."),
    (
        "The documents do not include a rate [1].",
        "Visitors who come by car pay the hourly rate and must not leave it there overnight.",
    ),
    ("None of the documents provide a dress code [1].", "The code is not a secret."),
    (
        "The provided documents do not contain enough information to say whether contractors "
        "get parking [1].",
        NO_PARKING,
    ),
]


@pytest.mark.parametrize(("answer", "passage"), DENIALS)
def test_a_no_the_cited_passage_says_is_an_answer(answer: str, passage: str) -> None:
    assert answer_status(answer, 1, 3, [passage, "Other.", "More."]) == "answered"
    # The passage that says it isn't the one cited.
    assert answer_status(answer, 1, 3, ["Other.", passage, "x"]) == "insufficient_context"
    # Without the passages, as before.
    assert answer_status(answer, 1, 3) == "insufficient_context"


@pytest.mark.parametrize(("answer", "passage"), REFUSALS)
def test_a_refusal_that_cites_stays_a_refusal(answer: str, passage: str) -> None:
    assert answer_status(answer, 1, 3, [passage, passage, "x"]) == "insufficient_context"


def test_an_aside_on_one_source_does_not_make_an_answer_a_refusal() -> None:
    answer = "Staff get 28 days [1]. [2] does not mention contractors."
    assert answer_status(answer, 2, 2) == "answered"
    assert answer_status(answer, 2, 2, ["Staff get 28 days.", "Lunch is at noon."]) == "answered"


class _Says:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
        return self.text

    def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
        yield self.text


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (DENIALS[0][0], "answered"),
        ("The documents do not mention parking for contractors [1].", "insufficient_context"),
    ],
)
def test_every_way_of_asking_says_the_same(answer: str, status: str) -> None:
    clear_dependency_caches()
    app = hermetic_app(
        make_settings(citation_retry_enabled=False, followups_enabled=False, chunk_size_tokens=64),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: _Says(answer)
    with TestClient(app) as client:
        assert upload_and_wait(client, "parking.txt", NO_PARKING.encode())["state"] == "done"
        body = {"question": "parking for contractors?", "use_cache": False}
        assert client.post("/questions", json=body).json()["answer_status"] == status
        events = parse_sse_events(client.post("/questions/stream", json=body).text)
        assert next(e for e in events if e["type"] == "done")["answer_status"] == status

"""Citing sentences whose numbers no cited passage states."""

from __future__ import annotations

import pytest

from api.citations import unsupported_numbers
from tests.helpers.answers import done_event, one_document_pipeline, policy_passage
from tests.test_generation import make_chunk
from tests.test_pipeline import FakeGenerator


def test_citing_sentences_no_source_supports_are_counted_in_both_modes() -> None:
    unsupported = one_document_pipeline(
        FakeGenerator("Gamma delta epsilon zeta apply here [1]."), followups_enabled=False
    )
    assert unsupported.answer("alpha").unsupported_claims == 1
    assert done_event(unsupported, "alpha beta")["unsupported_claims"] == 1

    supported = one_document_pipeline(
        FakeGenerator("Alpha beta is the intro [1]."), followups_enabled=False
    )
    assert supported.answer("alpha").unsupported_claims == 0
    assert done_event(supported, "alpha beta").get("unsupported_claims", 0) == 0


TRAVEL = make_chunk("c1", "Employees may claim up to 1,000 euros for travel each quarter.")


LEAVE = make_chunk("c2", "Annual leave is twenty-five days, plus five days of sick leave.")


def test_a_wrong_number_is_flagged_and_a_right_one_is_not() -> None:
    chunks = [TRAVEL, LEAVE]
    assert unsupported_numbers("Travel is capped at 1000 euros a quarter [1].", chunks) == 0
    assert unsupported_numbers("Travel is capped at 1,500 euros a quarter [1].", chunks) == 1
    assert unsupported_numbers("Leave is 25 days, plus 5 sick days [2].", chunks) == 0
    # The right figure, but from a passage this sentence doesn't cite.
    assert unsupported_numbers("Leave is 25 days [1].", chunks) == 1


def test_list_numbers_uncited_sentences_and_bad_markers_are_not_claims() -> None:
    chunks = [TRAVEL, LEAVE]
    answer = "1. Book travel within 1,000 euros [1].\n2. Take 25 days of leave [2]."
    assert unsupported_numbers(answer, chunks) == 0
    assert unsupported_numbers("There are 7 offices.", chunks) == 0
    assert unsupported_numbers("There are 7 offices [9].", chunks) == 0
    # A marker after the full stop belongs to the sentence before it.
    assert unsupported_numbers("Leave is 30 days. [2] That is all.", chunks) == 1


def test_an_answer_with_a_wrong_number_says_so_on_done_and_the_response() -> None:
    import json
    from collections.abc import Sequence

    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches, get_generator
    from api.generation import ChatMessage
    from api.settings import AppSettings
    from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

    class Wrong:
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            return "Annual leave is 30 days [1]."

        def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):  # type: ignore[no-untyped-def]
            yield self.complete(messages, settings)

    clear_dependency_caches()
    app = hermetic_app(make_settings(citation_retry_enabled=False), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: Wrong()
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", b"Intro\nAnnual leave is twenty-five days.")
        sync = client.post("/questions", json={"question": "How long is annual leave?"}).json()
        assert sync["unsupported_numbers"] == 1
        stream = client.post("/questions/stream", json={"question": "How long is leave?"}).text
        done = next(
            json.loads(line[6:])
            for line in stream.splitlines()
            if line.startswith("data: ") and '"type": "done"' in line
        )
        assert done["unsupported_numbers"] == 1
        trace = client.get(f"/traces/{done['trace_id']}").json()
        assert trace["unsupported_numbers"] == 1
    clear_dependency_caches()


def test_a_number_naming_the_cited_document_is_supported() -> None:
    # gpt-5-mini, comparing the current and the 2019 travel policies: "The 2019 file is
    # marked archived [7]" — 2019 is in the file name and heading, not the passage.
    from api.citations import unsupported_numbers
    from api.reranking import RerankedChunk

    archived = RerankedChunk(
        point_id="a",
        filename="travel_policy_2019_archived.md",
        page=1,
        section="Status",
        chunk_id="a",
        text="Archived. This version was replaced by the current travel policy.",
        retrieval_score=0.0,
        rerank_score=0.0,
    )
    assert unsupported_numbers("The 2019 file is marked archived [1].", [archived]) == 0
    assert unsupported_numbers("The 2020 file is marked archived [1].", [archived]) == 1
    # The page is not a source of numbers: a figure changed to 1 still shows.
    assert unsupported_numbers("Archived after 1 review [1].", [archived]) == 1


def test_a_count_of_the_sources_and_an_amount_in_cents_are_supported() -> None:
    # From gpt-5-mini's brief of three policies (pass 18, live).
    from api.citations import unsupported_numbers
    from api.reranking import RerankedChunk

    def chunk(text: str) -> RerankedChunk:
        return RerankedChunk(
            point_id=text[:8],
            filename="expense_policy.md",
            page=1,
            section="Mileage",
            chunk_id=text[:8],
            text=text,
            retrieval_score=0.0,
            rerank_score=0.0,
        )

    review = chunk("The company reviews the policy every year.")
    assert (
        unsupported_numbers("All three say the policy is reviewed every year [1].", [review]) == 0
    )
    assert unsupported_numbers("The two documents agree on the review [1].", [review]) == 0
    # A count that is a claim about the passage still shows.
    assert unsupported_numbers("The policy is reviewed three times a year [1].", [review]) == 1
    mileage = chunk("Mileage for a private car is paid at thirty cents per kilometre.")
    assert unsupported_numbers("Mileage is reimbursed at €0.30 per kilometre [1].", [mileage]) == 0
    assert unsupported_numbers("Mileage is reimbursed at €0.35 per kilometre [1].", [mileage]) == 1


def test_a_number_spelled_with_a_typographic_hyphen_is_read_whole() -> None:
    from api.citations import _numbers

    assert _numbers("forty‑five euros") == {"45"}
    assert _numbers("forty‐five euros") == {"45"}


@pytest.mark.parametrize(
    ("source", "answer", "wrong"),
    [
        ("Between twenty and thirty days are given.", "Between 20 and 30 days are given [1].", 0),
        ("From fifty and one hundred euros.", "From 50 and 100 euros [1].", 0),
        ("One hundred and two hundred euros are paid.", "100 and 200 euros are paid [1].", 0),
        ("One thousand and two thousand are paid.", "1,000 and 2,000 are paid [1].", 0),
        ("One hundred and five days are given.", "105 days are given [1].", 0),
        ("One hundred and fifty thousand euros are paid.", "150,000 euros are paid [1].", 0),
        ("Two thousand twenty-one people work here.", "2021 people work here [1].", 0),
        ("Twenty five hundred people work here.", "2500 people work here [1].", 0),
        ("The office opens at 9am every day.", "The office opens at 9 am every day [1].", 0),
        ("Each account has 10GB of storage.", "Each account has 10 GB of storage [1].", 0),
        ("Each account has 1,000GB of storage.", "Each account has 1,000 GB of storage [1].", 0),
        ("Each account has 10GB of storage.", "Each account has 20 GB of storage [1].", 1),
        ("The 2nd floor has storage rooms.", "The floor has 2 storage rooms [1].", 1),
        ("Between twenty and thirty days are given.", "Between 50 days are given [1].", 1),
    ],
)
def test_numbers_are_read_as_written(source: str, answer: str, wrong: int) -> None:
    assert unsupported_numbers(answer, [policy_passage(source)]) == wrong


def test_a_year_named_in_a_japanese_question_is_known() -> None:
    source = policy_passage("リモートワーク規程では週に2日まで在宅勤務ができます。")
    answer = "2021 年のリモートワーク規程では週に2日まで在宅勤務ができます[1]。"
    assert unsupported_numbers(answer, [source], "2021年のリモートワーク規程は？") == 0
    assert unsupported_numbers(answer, [source], "リモートワーク規程は？") == 1

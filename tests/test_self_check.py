"""The self-check: each sentence of an answer against the passages it cites."""

from __future__ import annotations

from typing import Any

from api.citations import SourceCitation
from api.dependencies import clear_dependency_caches
from api.verify import check_sentence, self_check
from tests.helpers.answers import LEAVE_DOC, answering_client, sse_events
from tests.routes_http.support import upload_and_wait


def test_each_answer_sentence_is_checked_against_the_passages_it_cites() -> None:
    answer = (
        "Staff take annual leave of 28 days after asking their manager [1]. "
        "Staff take annual leave of 35 days after asking their manager [1]. "
        "The moon orbits the earth every month in silence [1]."
    )
    with answering_client(answer) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        sync = client.post("/questions", json={"question": "leave?"}).json()
        statuses = [check["status"] for check in sync["verification"]]
        assert statuses == ["supported", "numbers_differ", "unsupported"]
        assert sync["verification"][0]["source_number"] == 1
        assert sync["verification"][1]["missing_numbers"] == ["35"]
        events = sse_events(
            client.post("/questions/stream", json={"question": "leave?", "use_cache": False}).text
        )
        done = next(e for e in events if e["type"] == "done")
        assert [c["status"] for c in done["verification"]] == statuses
        # A cache hit is checked as well (worked out from the answer and its sources).
        hit = client.post("/questions", json={"question": "leave?"}).json()
        assert hit["cached"] is True and hit["verification"] == sync["verification"]
    clear_dependency_caches()


def test_the_self_check_can_be_turned_off() -> None:
    with answering_client("Staff take annual leave [1].", answer_self_check=False) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        assert client.post("/questions", json={"question": "leave?"}).json()["verification"] is None
    clear_dependency_caches()


def test_a_sentence_saying_the_documents_lack_something_is_not_flagged() -> None:
    from api.citations import SourceCitation
    from api.verify import self_check

    source = SourceCitation(1, "it.txt", 1, "IT", "c1", "Laptops are replaced every four years.")
    checks = self_check(
        "Laptops are replaced every four years [1]. "
        "The provided documents do not contain enough information regarding the expense policy. "
        "The context provided does not include any information regarding an expense policy.",
        [source],
    )
    assert [c.status for c in checks] == ["supported", "no_claim", "no_claim"]


# One passage whose fact sits well past the 200-character citation excerpt.
_LONG = (
    b"Leave\n"
    + b"This handbook explains how the company organises its working year and its offices. " * 4
    + b"Staff take annual leave of 28 days after asking their manager in writing."
)


def test_the_self_check_reads_the_whole_cited_passage_not_its_excerpt() -> None:
    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    with answering_client(answer, chunk_size_tokens=400) as client:
        assert upload_and_wait(client, "leave.txt", _LONG)["state"] == "done"
        sync = client.post("/questions", json={"question": "leave?"}).json()
        assert len(sync["sources"]) == 1 and "28 days" not in sync["sources"][0]["text"]
        assert [c["status"] for c in sync["verification"]] == ["supported"]
        assert "28 days" in sync["verification"][0]["quote"]
        events = sse_events(
            client.post("/questions/stream", json={"question": "leave?", "use_cache": False}).text
        )
        done: dict[str, Any] = next(e for e in events if e["type"] == "done")
        assert [c["status"] for c in done["verification"]] == ["supported"]
        hit = client.post("/questions", json={"question": "leave?"}).json()
        assert hit["cached"] is True and hit["verification"] == sync["verification"]
    clear_dependency_caches()


def test_a_sentence_citing_a_source_the_answer_lacks_is_unsupported() -> None:
    source = SourceCitation(
        source_number=1,
        filename="h.txt",
        page=1,
        section="",
        chunk_id="a",
        text="Staff take annual leave of 28 days after asking their manager.",
    )
    checks = self_check("Staff take annual leave of 28 days [9].", [source])
    assert [c.status for c in checks] == ["unsupported"]


def _source(n: int, filename: str, section: str, text: str) -> SourceCitation:
    return SourceCitation(
        source_number=n, filename=filename, page=1, section=section, chunk_id=f"c{n}", text=text
    )


_CURRENT = _source(
    1,
    "travel_policy.md",
    "Booking trips",
    "Book flights through the approved agency at least fourteen days ahead.",
)


_ARCHIVED = _source(
    2,
    "travel_policy_2019_archived.md",
    "Status",
    "Archived. This version was replaced by the current travel policy and is kept for "
    "audit purposes only. Employees booked flights through the former travel desk.",
)


def test_a_year_the_cited_documents_name_is_not_a_differing_number() -> None:
    answer = "The archived 2019 policy refers to the former travel desk for booking flights [2]."
    assert [c.status for c in self_check(answer, [_CURRENT, _ARCHIVED])] == ["supported"]
    # A figure neither the passage nor its name states is still flagged.
    wrong = "The archived 2021 policy refers to the former travel desk for booking flights [2]."
    checks = self_check(wrong, [_CURRENT, _ARCHIVED])
    assert [(c.status, c.missing_numbers) for c in checks] == [("numbers_differ", ("2021",))]


def test_a_sentence_citing_two_passages_may_take_its_numbers_from_either() -> None:
    answer = (
        "The current policy says to book flights through the approved agency at least "
        "fourteen days ahead [1]; the archived 2019 policy refers to a former travel desk [2]."
    )
    assert [c.status for c in self_check(answer, [_CURRENT, _ARCHIVED])] == ["supported"]
    # One passage cited: its numbers must be there.
    alone = "Book flights through the approved agency at least fourteen days ahead in 2019 [1]."
    assert [c.status for c in self_check(alone, [_CURRENT, _ARCHIVED])] == ["numbers_differ"]


def test_a_line_introducing_a_list_claims_nothing() -> None:
    answer = (
        "There are two values in the provided documents:\n"
        "- Book flights through the approved agency at least fourteen days ahead [1]."
    )
    assert [c.status for c in self_check(answer, [_CURRENT, _ARCHIVED])] == [
        "no_claim",
        "supported",
    ]
    assert check_sentence("规定如下：", lambda _: []).status == "no_claim"
    # A claim with a colon inside it is still checked.
    inside = "Booking rule: flights go through the moon agency forty days ahead [1]."
    assert [c.status for c in self_check(inside, [_CURRENT])] != ["no_claim"]


def test_a_sentence_closed_inside_brackets_or_quotes_ends_there() -> None:
    from api.verify import sentences_of

    # As gpt-5-mini wrote it: one aside in brackets, then the next sentence.
    text = (
        '(The archived 2019 policy refers to a "former travel desk" [2].) You can ask '
        "the policy owner which agency is approved [1]."
    )
    assert sentences_of(text) == [
        '(The archived 2019 policy refers to a "former travel desk" [2].)',
        "You can ask the policy owner which agency is approved [1].",
    ]
    assert sentences_of('He said "book early." Then he left.') == [
        'He said "book early."',
        "Then he left.",
    ]
    # Not a sentence end: brackets and quotes with no stop before them stay joined.
    assert sentences_of("Book flights (fourteen days ahead) through the agency [1].") == [
        "Book flights (fourteen days ahead) through the agency [1]."
    ]


def test_a_number_written_with_a_typographic_hyphen_is_one_number() -> None:
    from api.citations import _content_words

    # gpt-5-mini writes "forty‑five" with a non-breaking hyphen (U+2011).
    assert _content_words("forty‑five euros") == _content_words("forty-five euros")
    archived = _source(
        1,
        "travel_policy_2019_archived.md",
        "Per diem",
        "The 2019 daily meal allowance abroad was forty-five euros.",
    )
    answer = "(The 2019 archived version specified forty‑five euros daily allowance) [1]."
    assert [c.status for c in self_check(answer, [archived])] == ["supported"]


def _passage(text: str) -> object:
    from api.reranking import RerankedChunk

    return RerankedChunk(
        point_id="p1",
        filename="remote_work_policy.md",
        page=1,
        section="Schedule",
        chunk_id="c1",
        text=text,
        retrieval_score=0.5,
        rerank_score=0.5,
    )


def test_a_year_the_question_names_is_not_an_unsupported_number() -> None:
    # Live (recency set, qwen2.5): a right answer was flagged "states a number that the
    # passages it cites don't contain" for the year, which is only the upload date.
    from api.citations import unsupported_numbers

    chunks = [_passage("Employees may work remotely up to two days a week.")]
    answer = "Under the 2021 remote work policy, employees may work remotely two days a week [1]."
    assert unsupported_numbers(answer, chunks) == 1  # type: ignore[arg-type]
    question = "Under the 2021 remote work policy, how many days a week could employees work?"
    assert unsupported_numbers(answer, chunks, question) == 0  # type: ignore[arg-type]
    # Only years: a figure the question proposes is still checked.
    wrong = "Employees may work remotely three days a week [1]."
    assert unsupported_numbers(wrong, chunks, "Is it three days a week?") == 1  # type: ignore[arg-type]

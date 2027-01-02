"""Citation markers: dead ones, ones that are no source's, and where a marker belongs."""

from __future__ import annotations

import pytest

from api.citation_checks import unsupported_claims, unsupported_numbers
from api.citation_markers import SourceCitation
from api.continuation import continue_text, put_marker_back
from api.verify import self_check, sentences_of
from tests.helpers.answers import done_event, one_document_pipeline, policy_passage
from tests.test_pipeline import FakeGenerator


def test_a_bracketed_number_that_is_no_source_stays_in_the_answer_and_cites_nothing() -> None:
    from api.citations import cited_numbers, needs_citation_retry

    # One source: "[12]" is the document's own reference, quoted.
    quoted = one_document_pipeline(
        FakeGenerator("Alpha beta, as shown in [12] and matrix[7]."),
        followups_enabled=False,
        citation_retry_mode="off",
    )
    answer = quoted.answer("alpha")
    assert answer.answer == "Alpha beta, as shown in [12] and matrix[7]."
    assert answer.answer_status == "uncited" and answer.sources == []
    assert done_event(quoted, "alpha beta")["answer"] == answer.answer

    # Such an answer is still one to add citations to; "[0]" names no source either.
    assert needs_citation_retry("Thirty days [7].", 4)
    assert not needs_citation_retry("Thirty days [2] [9].", 4)
    assert cited_numbers("Zero [0] and a range [0-2].", 4) == {1, 2}


def test_a_dead_marker_is_backfilled_and_a_zero_marker_supports_nothing() -> None:
    from api.citations import unsupported_claims
    from api.reranking import RerankedChunk

    filled = one_document_pipeline(
        FakeGenerator("Alpha beta is the intro [9]."),
        followups_enabled=False,
        citation_retry_mode="backfill",
    ).answer("alpha")
    assert filled.citation_backfilled and [s.source_number for s in filled.sources] == [1]

    chunks = [
        RerankedChunk("p1", "a.md", 1, "S", "c1", "Alpha beta is the intro.", 0.5, 0.9),
        RerankedChunk("p2", "a.md", 1, "S", "c2", "Gamma delta epsilon zeta.", 0.5, 0.8),
    ]
    # "[0]" used to be read as the last source (chunks[-1]) and counted as supported.
    assert unsupported_claims("Gamma delta epsilon zeta apply [0].", chunks) == 0
    assert unsupported_claims("Gamma delta epsilon zeta apply [1].", chunks) == 1


def test_history_keeps_a_bracketed_number_no_answer_could_cite() -> None:
    from api.citations import strip_citation_markers

    text = "See the Policy [2024] and the table [1, 2] and [3-4]."
    assert strip_citation_markers(text, 20) == "See the Policy [2024] and the table and."
    assert strip_citation_markers(text) == "See the Policy and the table and."


def test_a_source_header_echoed_inside_a_sentence_is_cut_to_its_marker() -> None:
    from api.citations import strip_echoed_source_headers, unsupported_numbers
    from api.reranking import RerankedChunk

    echoed = (
        "Unused days carry over until the end of March "
        "[ [1] filename=handbook.md; page=1; section=Leave ]. Requests go in writing [1]."
    )
    cleaned = strip_echoed_source_headers(echoed)
    assert cleaned == (
        "Unused days carry over until the end of March [1]. Requests go in writing [1]."
    )
    chunk = RerankedChunk(
        "p",
        "handbook.md",
        1,
        "Leave",
        "c",
        "Unused days carry over until the end of March. Requests go in writing.",
        1.0,
        1.0,
    )
    assert unsupported_numbers(cleaned, [chunk]) == 0
    # A header on its own line still goes whole.
    assert strip_echoed_source_headers("[1] filename=a.md; page=1\nAnswer [1].") == "Answer [1]."


def test_a_marker_after_the_full_stop_stays_with_its_sentence() -> None:
    assert sentences_of(
        "Staff get 25 days. [2] Next one here. [1][3]\n* A point. [2]\n* B [1]."
    ) == [
        "Staff get 25 days. [2]",
        "Next one here. [1][3]",
        "* A point. [2]",
        "* B [1].",
    ]
    assert sentences_of("A claim.\n\n[1]") == ["A claim. [1]"]
    assert sentences_of("We get 25 days. [1], [2] Next one.") == [
        "We get 25 days. [1], [2]",
        "Next one.",
    ]
    assert sentences_of("We get 25 days.[1] Next one.[2]") == [
        "We get 25 days. [1]",
        "Next one. [2]",
    ]
    # A marker a sentence is about is its own.
    assert sentences_of("One. [2] says two.\n[1] Three.") == ["One.", "[2] says two.", "[1] Three."]
    assert sentences_of("[1] Only this.") == ["[1] Only this."]


def test_the_self_check_holds_such_a_sentence_to_the_source_it_cites() -> None:
    leave = SourceCitation(1, "a.md", 1, "S", "a", "Staff get 25 days of paid leave a year.")
    lunch = SourceCitation(2, "b.md", 1, "S", "b", "The canteen serves lunch at noon.")
    wrong, right = "Staff get 25 days of paid leave. [2]", "Staff get 25 days of paid leave. [1]"
    assert [check.status for check in self_check(right, [leave, lunch])] == ["supported"]
    assert [check.status for check in self_check(wrong, [leave, lunch])] == ["unsupported"]
    # Citing a source there is none of: the sentence is flagged, not a bare "[9]".
    assert [
        (check.sentence, check.status)
        for check in self_check("Staff get 25 days of paid leave. [9]", [leave])
    ] == [("Staff get 25 days of paid leave. [9]", "unsupported")]


@pytest.mark.parametrize("space", ["", " "])
def test_a_citation_against_the_full_stop_backs_only_its_own_sentence(space: str) -> None:
    chunks = [
        policy_passage("Full-time employees receive 25 days of paid leave."),
        policy_passage("Office parking costs nothing for visitors."),
    ]
    answer = (
        f"Employees receive 25 days of paid leave.{space}[1] "
        f"Dogs sleep under 40 wooden bridges.{space}[2]"
    )
    assert unsupported_claims(answer, chunks) == 1
    assert unsupported_numbers(answer, chunks) == 1


@pytest.mark.parametrize(
    ("before", "after", "joined"),
    [
        ('two rows from the "', 'North" region.', 'two rows from the "North" region.'),
        ("see the '", "Rates' sheet.", "see the 'Rates' sheet."),
        ('the "North"', "region is", 'the "North" region is'),  # a closing one keeps its space
        ("the \u201c", "North\u201d region", "the \u201cNorth\u201d region"),
    ],
)
def test_an_answer_cut_after_an_opening_quote(before: str, after: str, joined: str) -> None:
    assert continue_text(before, after, prefilled=False)[0] == joined


@pytest.mark.parametrize(
    ("before", "answer", "joined"),
    [
        # Found live on llama3.1:8b: the "." of a file name, a figure or an address read as
        # the end of the sentence, and the citation landed inside it.
        ('sheet "sales', 'sheet "sales.csv" [1].', 'sheet "sales.csv" [1].'),
        ("It costs 12", "It costs 12.50 euros [1].", "It costs 12.50 euros [1]."),
        # The sentence did end there.
        ("It costs 12", "It costs 12. Staff pay.", "It costs 12 [1]. Staff pay."),
        ("**It costs 12", "**It costs 12.** Staff pay.", "**It costs 12 [1].** Staff pay."),
        ("It costs 12", "It costs 12.", "It costs 12 [1]."),
        ("费用为12", "费用为12。员工支付。", "费用为12 [1]。员工支付。"),
    ],
)
def test_a_citation_is_not_put_back_inside_a_name(before: str, answer: str, joined: str) -> None:
    assert put_marker_back(before, answer, " [1]") == joined

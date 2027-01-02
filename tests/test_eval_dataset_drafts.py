"""Dataset rows drafted from passages and from the query log."""

from __future__ import annotations

from tests.factories import make_test_settings


def test_a_generated_question_is_kept_only_with_a_phrase_from_its_passage() -> None:
    from eval.generate import Passage, generate_rows, parse_question

    passage = "Employees must book flights at least fourteen days ahead through the agency."
    assert parse_question(
        'Sure: {"question": "How early do I book flights", "answer_phrase": "fourteen days ahead"}',
        passage,
    ) == ("How early do I book flights?", "fourteen days ahead")
    assert parse_question('{"question": "Q?", "answer_phrase": "ten days"}', passage) is None
    assert parse_question("no json here", passage) is None
    assert parse_question('{"question": ""}', passage) is None

    class Replies:
        def __init__(self, replies: list[str]) -> None:
            self.replies = replies

        def complete(self, messages: object, settings: object) -> str:
            return self.replies.pop(0)

        def stream(self, messages: object, settings: object) -> object:
            raise AssertionError

    rows, skipped = generate_rows(
        [Passage("travel.md", "c1", passage), Passage("travel.md", "c2", passage)],
        Replies(
            [
                '{"question": "How early do I book flights?", "answer_phrase": "fourteen days"}',
                '{"question": "Who pays?", "answer_phrase": "the employer"}',
            ]
        ),  # type: ignore[arg-type]
        make_test_settings(),
    )
    assert skipped == 1
    assert rows == [
        {
            "question": "How early do I book flights?",
            "relevant_filenames": ["travel.md"],
            "relevant_passages": ["fourteen days"],
            "answer_contains": ["fourteen days"],
        }
    ]


def test_passages_are_sampled_across_documents() -> None:
    from eval.generate import sample_passages

    long = " ".join(["word"] * 20)

    class Repo:
        def filename_metadata(self, settings: object) -> dict[str, object]:
            return {"a.md": None, "b.md": None}

        def chunks_for_filename(self, settings: object, filename: str) -> list[dict[str, str]]:
            return [{"chunk_id": f"{filename}-{i}", "text": long} for i in range(5)] + [
                {"chunk_id": "short", "text": "too short"}
            ]

    picked = sample_passages(Repo(), make_test_settings(), 4, seed=1)
    assert len(picked) == 4
    assert {p.filename for p in picked} == {"a.md", "b.md"}
    assert all(p.chunk_id != "short" for p in picked)


def test_the_query_log_drafts_labelled_rows_and_a_review_list() -> None:
    from eval.generate import rows_from_queries

    labelled, review = rows_from_queries(
        [
            {"question": "How long  is leave?", "status": "insufficient_context", "created_at": 1},
            {
                "question": "how long is leave?",
                "status": "ok",
                "filenames": ["leave.md"],
                "filenames_cited": True,
                "created_at": 2,
            },
            # Answered with no citation: its prompt's documents aren't a label.
            {
                "question": "Who approves travel?",
                "status": "ok",
                "filenames": ["travel.md", "expenses.md"],
                "created_at": 2.5,
            },
            {"question": "Is there a gym?", "status": "insufficient_context", "created_at": 3},
            {"question": "Broke", "status": "error", "created_at": 4},
            {"question": "Summarize x", "status": "ok", "kind": "summary", "created_at": 5},
        ]
    )
    assert labelled == [{"question": "how long is leave?", "relevant_filenames": ["leave.md"]}]
    assert [r["question"] for r in review] == ["Who approves travel?", "Is there a gym?"]
    assert review[0]["draft_relevant_filenames"] == ["expenses.md", "travel.md"]
    assert "expect_no_context" not in review[0]
    assert review[1]["expect_no_context"] is True


def test_from_queries_sends_follow_ups_and_scoped_questions_to_review() -> None:
    from eval.generate import rows_from_queries

    common = {"status": "ok", "filenames": ["a.md"], "filenames_cited": True, "kind": "question"}
    rows, review = rows_from_queries(
        [
            {**common, "question": "How long is leave?", "created_at": 1},
            {
                **common,
                "question": "And for contractors?",
                "retrieval_query": "Contractor leave?",
                "created_at": 2,
            },
            {
                **common,
                "question": "What is it?",
                "scope": {"filenames": ["a.md"]},
                "created_at": 3,
            },
        ]
    )
    assert [r["question"] for r in rows] == ["How long is leave?"]
    assert {r["question"] for r in review} == {"And for contractors?", "What is it?"}
    assert next(r for r in review if "searched_as" in r)["searched_as"] == "Contractor leave?"

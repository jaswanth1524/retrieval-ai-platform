"""Pass 47: checks of a finished answer. Correct answers that were flagged, refusals and
facts taken for each other, and markers put where they broke the Markdown."""

from __future__ import annotations

import time
from typing import Any

import pytest

from api.citation_checks import attach_spans, unsupported_claims, unsupported_numbers
from api.citation_markers import source_citations
from api.citation_refusals import answer_status
from api.citation_retry import backfill_citations, finalize_citations
from api.extraction import parse_extraction
from api.generation import generate_followups
from api.text_language import in_another_language
from api.verify import MAX_VERIFY_SENTENCES, sentences_of
from tests.factories import make_test_settings
from tests.helpers.answers import policy_passage
from tests.helpers.extraction import FIELDS, PASSAGES

# ---- D1: a numbered list ----------------------------------------------------------------------


def test_a_lists_numbers_are_not_sentences() -> None:
    steps = "\n".join(f"{n}. Step {n} takes {n} days [1]." for n in range(1, 16))
    found = sentences_of(steps + "\n---\n**\n")
    assert found == [f"Step {n} takes {n} days [1]." for n in range(1, 16)]
    assert len(found) <= MAX_VERIFY_SENTENCES


# ---- D2 and D3: refusals and facts ------------------------------------------------------------

REFUSALS = [
    "I'm sorry, but the documents do not mention parental leave [1].",
    "I’m sorry, but the provided documents don’t mention parental leave [1].",
    "I'm sorry. The documents do not mention parental leave [1].",
    "Unfortunately, the documents do not contain any rules on dogs [1].",
    "I apologize for the confusion, but the policy does not specify a rate [1].",
    "The documents do not explicitly state the rate [1].",
    "The policy doesn't specifically mention dogs [1].",
    "Es tut mir leid, aber die Dokumente enthalten keine Angaben zu Hunden [1].",
    "Leider enthalten die Dokumente nicht genügend Informationen dazu [1].",
    "Lo siento, pero los documentos no contienen información sobre perros [1].",
    "Je suis désolé, mais les documents ne contiennent pas d'informations sur les chiens [1].",
    "Mi dispiace, ma i documenti non contengono informazioni sui cani [1].",
    "Desculpe, mas os documentos não contêm informações sobre cães [1].",
    "Het spijt me, maar de documenten bevatten geen regels over honden [1].",
    # As before: these stay refusals with facts exempted.
    "The policy states that the document does not include information on dogs [1].",
    "The documents do not state that the allowance does not include alcohol [1].",
    "None of the documents mention dogs [1].",
    "According to the context, the documents do not include a rate [1].",
    "The provided documents do not include a rate [1].",
    "The policy states that there is no information about dogs [1].",
]
ANSWERS = [
    "The policy states that the allowance does not include alcohol [1].",
    "The handbook says that none of the contractors are eligible for a bonus [1].",
    "According to the policy, the allowance does not include alcohol [1].",
    "Under the travel policy, day rates do not include breakfast [1].",
    "I'm sorry, but dogs are not allowed in the office [1].",
    "Unfortunately, leave is capped at 28 days [1].",
    "The documents do not explicitly state the rate, but mileage is 30 cents [1].",
    "I'm sorry, but the documents do not mention dogs. However, cats are allowed [1].",
    "Leider sind Hunde im Büro nicht erlaubt [1].",
    "Lo siento, pero los perros no están permitidos [1].",
]


@pytest.mark.parametrize("answer", REFUSALS)
def test_a_refusal_is_told_through_its_manners(answer: str) -> None:
    assert answer_status(answer, 1, 3) == "insufficient_context"


@pytest.mark.parametrize("answer", ANSWERS)
def test_a_fact_in_a_refusals_words_is_an_answer(answer: str) -> None:
    assert answer_status(answer, 1, 3) == "answered"


# ---- D4: markers in Markdown ------------------------------------------------------------------


def test_added_citations_leave_tables_and_code_whole() -> None:
    source = policy_passage(
        "Employees receive paid annual leave of 28 days. Run the docrag ingest command folder. "
        "Leave type and days allowed per calendar year."
    )
    answer = (
        "| Leave type | Days allowed per year |\n"
        "| --- | ---: |\n"
        "| Paid annual leave of employees | 28 days |\n"
        "\n"
        "```bash\n"
        "docrag ingest command folder run\n"
        "```\n"
        "\n"
        "Employees receive paid annual leave."
    )
    assert backfill_citations(answer, [source]) == answer.replace(
        "| 28 days |", "| 28 days [1] |"
    ).replace("annual leave.", "annual leave [1].")


def test_a_padded_table_row_is_read_in_no_time() -> None:
    """Each blank cell multiplied the ways to read the row: seven took a second, ten
    minutes, and nothing else on the server ran meanwhile."""

    row = "| - " + "|        " * 40 + "| a note"
    started = time.perf_counter()
    assert "[1]" in backfill_citations(
        f"a | b\n{row}\nEmployees receive paid annual leave.",
        [policy_passage("Employees receive paid annual leave of 28 days.")],
    )
    assert time.perf_counter() - started < 2


# ---- D5: numbers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "answer", "wrong"),
    [
        ("Leave starts on March 1.", "Leave starts on 03-01 [1].", 0),
        ("Leave starts on March 1, 2026.", "Leave starts on 2026-03-01 [1].", 0),
        ("Leave starts on March 1, 2026.", "Leave starts on 2026-04-01 [1].", 1),
        # A month's name backs no other 3.
        (
            "Up to 6 unused days carry over until 31 March.",
            "Up to 3 unused days carry over [1].",
            1,
        ),
        ("Take 6 days by March 12.", "Take 3-12 days [1].", 1),
        ("Leave starts on 2026-03-01.", "Leave starts on March 1, 2026 [1].", 0),
        ("The office opens at 9:00.", "The office opens at 09:00 [1].", 0),
        ("The office opens at 9 a.m. daily.", "The office opens at 09:00 [1].", 0),
        ("Claims close on the 31st of March.", "Claims close on March 31 [1].", 0),
        ("Claims close on March 31.", "Claims close on March 31st [1].", 0),
        ("Managers approve all leave.", "No one but a manager approves leave [1].", 0),
        ("Managers approve all leave.", "One of the managers approves leave [1].", 0),
        # Still wrong.
        ("Leave starts on March 1, 2026.", "Leave starts on 2026-04-01 [1].", 1),
        ("The office opens at 9:30.", "The office opens at 09:00 [1].", 1),
        ("Claims close on March 30.", "Claims close on March 31st [1].", 1),
        ("The rate is 0.5 percent.", "The rate is 0.05 percent [1].", 1),
        ("The rate is 1.5 percent.", "The rate is 1.05 percent [1].", 1),
        ("The 2nd floor has rooms.", "The floor has 2 rooms [1].", 1),
        ("Managers approve all leave.", "One manager in 4 approves leave [1].", 1),
    ],
)
def test_dates_and_times_are_read_as_written(source: str, answer: str, wrong: int) -> None:
    assert unsupported_numbers(answer, [policy_passage(source)]) == wrong


# ---- D6: "[2] states that …" --------------------------------------------------------------------


def test_a_sentence_about_its_source_is_held_to_that_source() -> None:
    chunks = [
        policy_passage("Full-time employees receive 25 days of paid leave."),
        policy_passage("Office parking costs visitors 10 euros a day."),
    ]
    answer = "Employees receive 25 days of paid leave [1]. [2] states that parking costs 99 euros."
    assert unsupported_numbers(answer, chunks) == 1
    right = answer.replace("99", "10")
    assert unsupported_numbers(right, chunks) == 0 and unsupported_claims(right, chunks) == 0
    leave, parking = attach_spans(right, source_citations(chunks), chunks)
    assert [span.quote for span in parking.spans] == [chunks[1].text]
    assert [span.quote for span in leave.spans] == [chunks[0].text]


# ---- D7: the small ones -------------------------------------------------------------------------


class _Says:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, messages: Any, settings: Any) -> str:
        return self.text


def test_an_extracted_value_cited_in_full_width_brackets_is_found() -> None:
    plain = parse_extraction(f"{FIELDS[0].name}: 40,000 EUR [1]", FIELDS, PASSAGES)
    wide = parse_extraction(f"{FIELDS[0].name}: 40,000 EUR【1】", FIELDS, PASSAGES)
    assert plain[0].status == "found" and wide[0] == plain[0]


def test_a_reply_padded_with_spaces_is_read_in_no_time() -> None:
    started = time.perf_counter()
    reply = f"{' ' * 700}x\n- {FIELDS[0].name}: 40,000 EUR [1]"
    assert parse_extraction(reply, FIELDS, PASSAGES)[0].status == "found"
    assert time.perf_counter() - started < 2


def test_a_retry_citing_only_sources_there_are_none_of_is_not_kept() -> None:
    chunks = [policy_passage("Office parking costs visitors ten euros.")]
    outcome = finalize_citations(
        [{"role": "user", "content": "q"}],
        "Purple elephants dance across violet meadows.",
        source_citations(chunks),
        _Says("Elephants dance in meadows [7]."),  # type: ignore[arg-type]
        make_test_settings(citation_retry_mode="llm"),
    )
    assert outcome.answer.startswith("Purple") and not outcome.retry_used


def test_follow_up_questions_in_bold_are_kept() -> None:
    raw = "Here are some:\n1. **How is leave approved?**\n- *Who approves it?*"
    found = generate_followups(
        "How much leave?",
        "28 days [1].",
        [policy_passage("Leave is 28 days.")],
        _Says(raw),  # type: ignore[arg-type]
        make_test_settings(followups_enabled=True),
    )
    assert found == ["How is leave approved?", "Who approves it?"]


def test_a_sentence_in_bold_ends_where_it_ends() -> None:
    assert sentences_of("**Leave is 28 days [1].** Parking costs 10 euros [2].") == [
        "**Leave is 28 days [1].**",
        "Parking costs 10 euros [2].",
    ]


@pytest.mark.parametrize(
    "answer",
    [
        "Pracownicy mają prawo do 28 dni urlopu, który musi być zatwierdzony przez kierownika [1].",
        "Urlop należy zgłosić na dwa tygodnie przed jego rozpoczęciem [1].",
        "Çalışanlar her yıl 28 gün izin alır ve bu izin yönetici tarafından onaylanır [1].",
        "İzin için iki hafta önce başvurulmalıdır ve bir form doldurulur [1].",
    ],
)
def test_polish_and_turkish_answers_are_not_checked_word_for_word(answer: str) -> None:
    source = "Staff get 28 days of leave and it is approved by the manager for all of the teams."
    assert in_another_language(answer, [source])
    assert unsupported_claims(answer, [policy_passage(source)]) == 0
    assert not in_another_language("Staff ask to leave in a week or so on the form.", [source])

"""Answers in another language than their documents: words can't be compared, so nothing is
said to be unbacked; figures still are, however each language writes them."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.citation_checks import unsupported_claims, unsupported_numbers
from api.citations import SourceCitation
from api.dependencies import clear_dependency_caches
from api.reranking import RerankedChunk
from api.text_language import in_another_language, written_in
from api.verify import SentenceCheck, check_sentence, recheck, self_check
from cli.question_commands import format_checks
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

ENGLISH = (
    "## Notice period\nThe notice period is three months to the end of a quarter. During "
    "probation it is two weeks for both sides. Staff get 25 days of paid leave a year."
)


GERMAN = (
    "Die Kündigungsfrist beträgt drei Monate zum Ende des Quartals. Während der Probezeit "
    "sind es zwei Wochen. Die Mitarbeiter erhalten fünf Tage Sonderurlaub und 25 Tage Urlaub."
)


CHINESE = "员工每年有28天年假。未使用的年假可以在主管批准后结转到下一年。"


def _chunk(text: str, chunk_id: str = "c") -> RerankedChunk:
    return RerankedChunk("p", "handbook.md", 1, "Notice", chunk_id, text, 1.0, 1.0)


def _source(text: str) -> SourceCitation:
    return SourceCitation(1, "handbook.md", 1, "Notice", "c", text)


def _statuses(answer: str, passage: str) -> tuple[list[str], list[str], int, int]:
    """An answer citing ``passage``: the self-check, a recheck, and the two counts."""

    chunk = _chunk(passage)
    checks, _ = recheck(answer, {1: [chunk]})
    return (
        [check.status for check in self_check(answer, [_source(passage)])],
        [check.status for check in checks],
        unsupported_claims(answer, [chunk]),
        unsupported_numbers(answer, [chunk]),
    )


# As llama3.1:8b wrote them from the English handbook; each was marked as unbacked.
@pytest.mark.parametrize(
    "answer",
    [
        "Während der Probezeit beträgt die Kündigungsfrist zwei Wochen [1].",
        "La période de préavis pendant la période de probation est de deux semaines [1].",
        "Durante el período de prueba, el plazo de notificación es de dos semanas [1].",
        "Il periodo di preavviso durante la prova è di due settimane [1].",
        "O período de aviso durante a probação é de duas semanas [1].",
        "在试用期内，双方的通知期为两周。[1]",
    ],
)
def test_an_answer_in_another_language_isnt_called_unbacked(answer: str) -> None:
    assert _statuses(answer, ENGLISH) == (["other_language"], ["other_language"], 0, 0)


@pytest.mark.parametrize("passage", [GERMAN, CHINESE])
def test_an_english_answer_from_another_language(passage: str) -> None:
    answer = "The rules say that this is for all of the staff and their managers [1]."
    assert _statuses(answer, passage) == (["other_language"], ["other_language"], 0, 0)
    # "five days" is "fünf Tage", which no list of English number words reads.
    few = "The staff get five days of special leave for this and it is paid [1]."
    assert _statuses(few, GERMAN) == (["other_language"], ["other_language"], 0, 0)


def test_other_figures_are_still_told_across_languages() -> None:
    answer = "Die Mitarbeiter erhalten 35 Tage bezahlten Urlaub und das ist die Regel [1]."
    assert _statuses(answer, ENGLISH) == (["numbers_differ"], ["numbers_differ"], 0, 1)
    assert self_check(answer, [_source(ENGLISH)])[0].missing_numbers == ("35",)


def test_the_same_language_is_checked_as_before() -> None:
    made_up = "The canteen serves lunch for all of the visitors on Fridays [1]."
    assert _statuses(made_up, ENGLISH) == (["unsupported"], ["unsupported"], 1, 0)
    german = "Die Kantine ist für alle Besucher am Freitag geöffnet und das ist gut [1]."
    assert _statuses(german, GERMAN) == (["unsupported"], ["unsupported"], 1, 0)
    # Too little to tell the language by: as before, not let through.
    assert _statuses("Kantine Freitag geöffnet [1].", ENGLISH)[0] == ["unsupported"]


def test_a_text_checked_against_the_documents_is_still_not_found() -> None:
    # Checking a draft (`docrag verify`): "not found" is what it is, in any language.
    sentence = "Während der Probezeit beträgt die Kündigungsfrist zwei Wochen."
    assert check_sentence(sentence, lambda _: [_chunk(ENGLISH)]).status == "unsupported"


@pytest.mark.parametrize(
    ("answer", "passage"),
    [
        ("Das Budget beträgt 1.200 Euro [1].", "The budget is 1,200 euros."),
        ("Le total est de 48 000 euros [1].", "The total is 48,000 euros."),
        ("The budget is 1,200 euros [1].", "Das Budget beträgt 1.200 Euro."),
        ("It costs 1,250.50 euros [1].", "Es kostet 1.250,50 Euro."),
        ("Die Summe ist 1.200.000 Euro [1].", "The sum is 1,200,000 euros."),
    ],
)
def test_thousands_are_read_as_each_language_writes_them(answer: str, passage: str) -> None:
    assert unsupported_numbers(answer, [_chunk(passage)]) == 0


def test_other_thousands_and_a_tables_columns_are_kept_apart() -> None:
    wrong = "Das Budget beträgt 1.500 Euro [1]."
    assert unsupported_numbers(wrong, [_chunk("The budget is 1,200 euros.")]) == 1
    table = _chunk("Row 12 249 380")
    assert unsupported_numbers("Row 12 has 249 and 380 [1].", [table]) == 0


def test_languages_are_told_by_their_common_words_or_script() -> None:
    assert [written_in(text) for text in (ENGLISH, GERMAN, CHINESE)] == ["en", "de", "cjk"]
    assert written_in("Срок уведомления составляет три месяца") == "cyrillic"
    assert written_in("Kubernetes PostgreSQL 42") is None and written_in("12, 13") is None
    assert not in_another_language(GERMAN, []) and not in_another_language(GERMAN, [GERMAN])
    assert not in_another_language(GERMAN, [ENGLISH, GERMAN])


@pytest.mark.parametrize(
    "text",
    [
        "Set ALLOWED_HOSTS to docs.example.com (see --help).",
        "E2E specs by feature, shared e2e/helpers.ts.",
        "Set the host to docs.example.com, api.example.com or s3.example.com.",
    ],
)
def test_addresses_and_commands_dont_make_english_another_language(text: str) -> None:
    assert not in_another_language(text, [ENGLISH])


def test_a_figure_too_long_to_read_is_only_another_figure() -> None:
    answer = f"Die Mitarbeiter erhalten Urlaub und das ist die Regel für {'9' * 5000} Tage [1]."
    assert _statuses(answer, ENGLISH) == (["numbers_differ"], ["numbers_differ"], 0, 1)


def test_the_command_line_says_what_was_compared() -> None:
    sentence: dict[str, Any] = {"sentence": "Es sind zwei Wochen.", "status": "other_language"}
    shown = format_checks({"sentences": [sentence]})
    assert shown[0] == "lang Es sind zwei Wochen." and "only its figures" in shown[1]
    assert SentenceCheck("x", "other_language").chunk is None


def test_a_changed_passage_leaves_an_answer_in_another_language_open() -> None:
    """Holding while its passages are as they were; not said to hold once they changed,
    or two weeks made four in the handbook would have gone unnoticed."""

    clear_dependency_caches()
    answer = "Während der Probezeit beträgt die Kündigungsfrist zwei Wochen [1]."
    app = hermetic_app(make_settings(chunk_size_tokens=200), QdrantClient(":memory:"))
    with TestClient(app) as client:
        assert upload_and_wait(client, "handbook.md", ENGLISH.encode())["state"] == "done"
        found = client.post("/search", json={"query": "notice period"}).json()["results"][0]
        source = {"source_number": 1, "filename": "handbook.md", "chunk_id": found["chunk_id"]}
        body = {"answer": answer, "sources": [source]}

        kept = client.post("/questions/recheck", json=body).json()
        assert [s["status"] for s in kept["sentences"]] == ["other_language"]
        assert kept["still_holds"] is True

        changed = ENGLISH.replace("two weeks", "four weeks").encode()
        assert upload_and_wait(client, "handbook.md", changed)["state"] == "done"
        after = client.post("/questions/recheck", json=body).json()
        assert after["sources"][0]["state"] == "changed"
        assert [s["status"] for s in after["sentences"]] == ["other_language"]
        assert after["still_holds"] is False
    clear_dependency_caches()

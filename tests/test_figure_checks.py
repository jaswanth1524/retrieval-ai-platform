"""The figure check: an answer's amounts, percentages, dates and times against the
passages it cites, however each side writes them."""

from __future__ import annotations

import dataclasses
import random

import pytest

from api.citation_checks import unsupported_numbers
from api.citations import source_citations
from api.reranking import RerankedChunk
from api.verify import check_sentence, recheck, self_check


def _passage(text: str, number: int = 1, **changes: str) -> RerankedChunk:
    passage = RerankedChunk(
        point_id=str(number),
        filename=f"{'abc'[number - 1]}.md",
        page=1,
        section="",
        chunk_id=f"c{number}",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )
    return dataclasses.replace(passage, **changes)  # type: ignore[arg-type]


def _both_checks(claim: str, passage: RerankedChunk) -> bool:
    """Whether the figures of ``claim`` are backed; the two checks must agree."""

    check = check_sentence(claim, lambda _: [passage])
    assert check.status in ("supported", "numbers_differ"), check
    flagged = unsupported_numbers(f"{claim} [1].", [passage])
    assert flagged == (check.status == "numbers_differ")
    return not flagged


BUDGET = "The budget for the building project is {} in total"
LEAVE = "The leave for a family event is {} in the current policy"
MEETING = "The yearly staff meeting starts {} in the main conference room"
FEE = "The fee for a late payment is {} of the invoice total"

WRONG = [
    (BUDGET, "5 billion euros", "5 million euros"),
    (BUDGET, "5 million euros", "5 billion euros"),
    (BUDGET, "2.5 billion euros", "2.5 million euros"),
    (BUDGET, "€5 bn", "€5m"),
    (BUDGET, "five billion euros", "five million euros"),
    (BUDGET, "5 to 10 billion euros", "5 million euros"),
    (BUDGET, "5 billion euros", "5 thousand euros"),
    (BUDGET, "2,500 euros", "2.5 million euros"),
    (FEE, "5.1%", "1.5%"),
    (FEE, "0.051", "1.5%"),
    (LEAVE, "3 days, or 5 days for staff,", "3.5 days"),
    (LEAVE, "4.25 hours", "2.54 hours"),
    (MEETING, "on 5 April 2026", "on 5 March 2026"),
    (MEETING, "on April 5th, 2026", "on March 5, 2026"),
    (MEETING, "on 2026-04-05", "on 5 March 2026"),
    (MEETING, "on 5 April 2026", "on 2026-03-05"),
    (MEETING, "in May 2026", "in March 2026"),
    (MEETING, "in May 2026", "on 5 March 2026"),
    (MEETING, "in May 2026 (it was in March 2025)", "in March 2026"),
    (MEETING, "at 17:30", "at 5.45 pm"),
    (MEETING, "from 13:00 to 14:00", "from 2 to 3 pm"),
    (MEETING, "at noon", "at 13:00"),
    (FEE, "0.075", "7%"),
    (FEE, "a quarter", "50%"),
    # In other languages.
    (MEETING, "am 5. April 2026", "am 5. März 2026"),
    (MEETING, "le 5 avril 2026", "le 5 mars 2026"),
    (MEETING, "el 5 de abril de 2026", "el 5 de marzo de 2026"),
    (MEETING, "5 апреля 2026", "5 марта 2026"),
    (MEETING, "２９日", "28日"),
]

RIGHT = [
    (BUDGET, "25,000,000 euros", "twenty-five million euros"),
    (BUDGET, "twenty-five million euros", "25,000,000 euros"),
    (BUDGET, "100,000,000 euros", "one hundred million euros"),
    (BUDGET, "one hundred million euros", "100 million euros"),
    (BUDGET, "two hundred and fifty thousand euros", "250,000 euros"),
    (BUDGET, "one and a half million euros", "1.5 million euros"),
    (BUDGET, "2,500,000,000 euros", "2.5 billion euros"),
    (BUDGET, "€1.5 mln", "1.5 million euros"),
    (BUDGET, "3 Mrd. euros", "3 billion euros"),
    (BUDGET, "between 5 and 10 million euros", "5 million to 10 million euros"),
    # The table's heading says "in millions", the cell only the figure.
    (BUDGET, "(in millions of euros) 5", "5 million euros"),
    (BUDGET, "5 Millionen Euro", "5 million euros"),
    (BUDGET, "for 5 metres of wall", "for 5 m of wall"),
    (LEAVE, "２８日", "28日"),
    (LEAVE, "28日", "２８日"),
    (LEAVE, "२८ days", "28 days"),
    (LEAVE, "28 days", "२८ days"),
    (LEAVE, "three and a half days", "3.5 days"),
    (LEAVE, "3½ days", "3.5 days"),
    (LEAVE, "3,5 days", "3.5 days"),
    (LEAVE, "3.50 days", "3.5 days"),
    (MEETING, "at 17:30", "at 5.30 pm"),
    (MEETING, "at 5.30 pm", "at 17:30"),
    (MEETING, "at 9:30", "at 9.30"),
    (MEETING, "from 1 to 2 pm", "from 13:00 to 14:00"),
    (MEETING, "from 13:00 to 14:00", "from 1 to 2 pm"),
    (MEETING, "from 11 to 2 pm", "from 11:00 to 14:00"),
    (MEETING, "from 1:30-2:30 p.m.", "from 13:30 to 14:30"),
    (MEETING, "at noon", "at 12:00"),
    (MEETING, "at 12:00", "at noon"),
    (MEETING, "at midnight", "at 00:00"),
    (FEE, "0.075", "7.5%"),
    (FEE, "7.5%", "0.075"),
    (FEE, "7.5 %", "7.5 percent"),
    (FEE, "7,5 %", "7.5%"),
    (FEE, "3 dollars and 50 cents", "$3.50"),
    (FEE, "thirty cents", "€0.30"),
    # Rounded to a whole number, as before.
    (FEE, "12.4%", "12%"),
    (MEETING, "on 5 March 2026", "on March 5th, 2026"),
    (MEETING, "on the 5th of March", "on 5 March"),
    (MEETING, "on 5 March 2026", "on 2026-03-05"),
    (MEETING, "on 2026-03-05", "on 5 March 2026"),
    (MEETING, "on 2026-03-05", "in March 2026"),
    (MEETING, "in 03/2026", "in March 2026"),
    (MEETING, "on 3–5 March 2026", "on 3 March 2026"),
    (MEETING, "between 5 March and 10 April 2026", "on 5 March 2026"),
    (MEETING, "in March or April 2026", "in March 2026"),
    (MEETING, "on 05/03/2026", "on 5 March 2026"),
    (MEETING, "on 05.03.2026", "in March 2026"),
    # "may" is no month here.
    (MEETING, "in March 2026 (up to 5 may be late)", "on 5 March 2026"),
    (MEETING, "am 5. März 2026", "on 5 March 2026"),
    (MEETING, "le 1er mars 2026", "on 1 March 2026"),
    (MEETING, "el 5 de marzo de 2026", "on 5 March 2026"),
    (MEETING, "5 марта 2026 г.", "on 5 March 2026"),
    (MEETING, "5 марта 2026 г.", "on 2026-03-05"),
    (MEETING, "im März 2026, nicht im April 2026,", "in March 2026"),
]


@pytest.mark.parametrize(("said", "passage", "claim"), WRONG)
def test_a_figure_the_passage_does_not_state_is_flagged(
    said: str, passage: str, claim: str
) -> None:
    assert not _both_checks(said.format(claim), _passage(said.format(passage) + "."))


@pytest.mark.parametrize(("said", "passage", "claim"), RIGHT)
def test_a_figure_written_another_way_is_backed(said: str, passage: str, claim: str) -> None:
    assert _both_checks(said.format(claim), _passage(said.format(passage) + "."))


def test_a_quarter_that_is_due_is_twenty_five_percent() -> None:
    passage = _passage("Of the deposit for the hall a quarter is due at the time of booking.")
    assert _both_checks("At the time of booking 25% of the deposit for the hall is due", passage)


def test_a_percentage_rounded_up_is_flagged() -> None:
    assert not _both_checks(FEE.format("13%"), _passage(FEE.format("12.6%")))


@pytest.mark.parametrize(
    "claim", ["Section 4.2 covers leave for staff", "Section 4.2.1 covers leave for staff"]
)
def test_a_section_number_is_found_in_a_longer_one(claim: str) -> None:
    assert _both_checks(claim, _passage("4.2.1 This section covers leave for staff."))
    named = _passage("This section covers leave for staff.", section="4.2.1 Leave", filename="b.md")
    assert _both_checks(claim, named)


def test_a_month_in_the_file_name_backs_the_claim() -> None:
    passage = _passage(
        "Minutes of the board. The next board meeting is in May 2026.",
        filename="minutes_march_2026.md",
    )
    assert _both_checks("The minutes of the board are of March 2026", passage)


def test_a_month_the_question_names_is_no_figure_of_the_answer() -> None:
    passage = _passage("From January 2026 staff may work from home two days a week.")
    answer = "In March 2026 staff may work from home two days a week [1]."
    asked = "How many days may staff work from home in March 2026?"
    assert unsupported_numbers(answer, [passage], asked) == 0
    assert unsupported_numbers(answer, [passage], "How many days?") == 1


def test_the_figure_missing_is_named_once_and_as_written() -> None:
    def missing(claim: str, passage: str) -> tuple[str, ...]:
        found = check_sentence(claim, lambda _: [_passage(passage)])
        return found.missing_numbers

    assert missing(BUDGET.format("5 million"), BUDGET.format("5 billion")) == ("5 million",)
    assert missing(FEE.format("1.5%"), FEE.format("5.1%")) == ("1.5%",)
    assert missing(LEAVE.format("3.5 days"), LEAVE.format("3 or 5 days")) == ("3.5",)
    assert missing(MEETING.format("on 5 March 2026"), MEETING.format("on 5 April 2026")) == (
        "5 March",
    )


@pytest.mark.parametrize("cite", ["", " [1][2]"])
def test_a_sentence_joining_the_figures_of_two_passages_is_backed(cite: str) -> None:
    """Uncited, it was held against each passage alone."""

    passages = [
        _passage("The current policy allows fourteen days of remote work a year.", 1),
        _passage("The archived policy allowed ten days of remote work a year.", 2),
    ]
    said = "The current policy allows 14 days of remote work, the archived policy 10 days"
    checks = self_check(f"{said}{cite}.", source_citations(passages))
    assert [check.status for check in checks] == ["supported"]
    checks, _ = recheck(f"{said}{cite}.", {1: [passages[0]], 2: [passages[1]]})
    assert [check.status for check in checks] == ["supported"]
    wrong = f"{said.replace('10', '12')}{cite}."
    assert [c.status for c in self_check(wrong, source_citations(passages))] == ["numbers_differ"]


def test_figures_spelled_in_another_language_are_not_flagged() -> None:
    passage = _passage(
        "Die Beschäftigten der Firma Nordlicht erhalten dreieinhalb Tage Urlaub für jeden "
        "Umzug und fünf Millionen Euro stehen dafür im April 2026 bereit."
    )
    answer = (
        "The employees of Nordlicht receive 3.5 days of leave for every move and 5 million "
        "euros are available for it in April 2026 [1]."
    )
    assert unsupported_numbers(answer, [passage]) == 0


def test_a_claim_repeating_its_passage_is_always_backed() -> None:
    """Any mix of figures, whatever stands beside them."""

    choose = random.Random(54)
    parts = (
        "5%|0.5%|12.4 %|2.5 million|10k|€5m|2:30 pm|5.30 pm|14:00|1 to 2 pm|noon|half of|twice|"
        "1,200|1.200|0.05|3.5|4.2.1|3 March 2026|March 5th|2026-03-03|05/04/2026|3-5 April|may|"
        "May 2026|twenty-five million|one hundred|two and a half|€1,5 Mio.|§ 4.2|5. März|२८|"
        "5 thousand|and|to|none|fee|the total amount|---|billion|thousand|1.234,50|50 cents"
    ).split("|")
    for _ in range(4000):
        text = " ".join(choose.choice(parts) for _ in range(choose.randint(3, 25)))
        said = f"The yearly building budget {text} applies"
        assert unsupported_numbers(f"{said} [1].", [_passage(f"{said}.")]) == 0, said

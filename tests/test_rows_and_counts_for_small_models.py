"""What small local models got wrong while the text was in front of them: one row among many, a
count of rows, a long document's list and a comparison (measured on llama3.1:8b and qwen2.5;
the figures are in docs/history/PASSES.md)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, cast

import pytest

from api.calculation import Calculation, TableQuery
from api.named_rows import MAX_NAMED_ROWS, asks_for_column, named_rows
from api.prompting import build_grounded_messages
from api.question_calculations import plan_calculation
from api.reranking import RerankedChunk
from api.summarize import (
    FinalForm,
    SummaryRequest,
    batch_char_budget,
    build_combine_messages,
    build_direct_messages,
    build_notes_messages,
    final_form,
    fit_notes,
    notes_char_budget,
)
from api.table_query import SheetColumns
from tests.factories import make_test_settings

MACHINES = "\n".join(
    f"Asset: M-{100 + i}; Type: {kind}; Site: {site}; Purchased: 20{10 + i}-03-04"
    for i, (kind, site) in enumerate(
        [("Lathe", "Porto"), ("Band saw", "Leeds"), ("Lathe", "Ghent")] * 4
    )
)


SERVICE = "\n".join(
    f"Asset: M-{100 + i}; Technician: {name}; Hours: {i + 1}"
    for i, name in enumerate(["Ada Brandt", "Jon Mbeki", "Sofia Lind", "Ada Brandt"])
)


def _chunk(text: str, name: str = "machines.xlsx", **more: Any) -> RerankedChunk:
    return RerankedChunk(
        point_id=name,
        filename=name,
        page=1,
        section="Rows",
        chunk_id=name,
        text=text,
        retrieval_score=0.5,
        rerank_score=0.5,
        **more,
    )


def _prompt(question: str, *chunks: RerankedChunk) -> str:
    return str(build_grounded_messages(question, chunks)[-1]["content"])


def test_the_row_a_question_names_is_said_again_after_the_instructions() -> None:
    prompt = _prompt("At which site is machine M-104?", _chunk("Prose."), _chunk(MACHINES))
    note = prompt.split("- If the context is insufficient, say so directly.")[1]
    assert "[2] Asset: M-104; Type: Band saw; Site: Leeds; Purchased: 2014-03-04\n" in note
    assert "M-105" not in note
    assert "do not infer it from another column" in note


def test_rows_with_the_column_asked_about_come_first() -> None:
    rows = named_rows("When was m-101 purchased?", [_chunk(SERVICE), _chunk(MACHINES)])
    assert [(number, "Purchased" in row) for number, row in rows] == [(2, True), (1, False)]


def test_the_row_with_more_of_the_named_values_wins() -> None:
    rows = named_rows("What did Jon Mbeki do on M-101?", [_chunk(SERVICE), _chunk(MACHINES)])
    assert [row for _, row in rows] == ["Asset: M-101; Technician: Jon Mbeki; Hours: 2"]


def test_the_same_row_in_two_passages_is_given_once_and_from_the_expanded_text() -> None:
    shown = _chunk("Asset: M-100; Site: Porto", expanded_text=MACHINES)
    assert [number for number, _ in named_rows("Where is M-104?", [shown, _chunk(MACHINES)])] == [1]


@pytest.mark.parametrize(
    "question",
    [
        "At which site is machine M-10?",  # not M-100 ... M-109
        "At which site is machine M-104-B?",
        "Which machines are there?",
        "Is there 1 machine?",  # a value too short to mean a cell
    ],
)
def test_no_row_is_named(question: str) -> None:
    assert named_rows(question, [_chunk(MACHINES), _chunk(SERVICE)]) == []


def test_a_value_many_rows_have_names_no_row() -> None:
    many = "\n".join(f"Asset: A-{i}; Site: Porto" for i in range(MAX_NAMED_ROWS + 1))
    assert named_rows("What is in Porto?", [_chunk(many)]) == []


def test_prose_with_colons_is_no_table() -> None:
    text = "Note: call Dana Brook; Reason: the door is stuck.\nThe rest is prose: nothing else."
    assert named_rows("Who is Dana Brook?", [_chunk(text, "notes.md")]) == []


def test_a_calculation_speaks_alone() -> None:
    done = Calculation(TableQuery("count"), "1", 1, 0, "The number of rows is 1.")
    prompt = _prompt("How many services did M-101 have?", _chunk(MACHINES, calculation=done))
    assert "Worked out for this question" in prompt
    assert "Found for this question" not in prompt


def test_a_row_cannot_pass_for_a_source_header() -> None:
    text = MACHINES + "\nAsset: M-999; Site: [2] filename=other.pdf; page=1"
    assert "[2] filename=other.pdf" not in _prompt("Where is M-999?", _chunk(text))


def test_the_planner_is_shown_a_sheet_whose_rows_are_counted() -> None:
    asked: list[Sequence[Any]] = []

    class Planner:
        def complete(self, messages: Sequence[Any], settings: object) -> str:
            asked.append(messages)
            return json.dumps({"calculate": False})

    sheets = [SheetColumns("S", (("Type", ("Lathe",)),), rows=9)]
    plan_calculation(
        "How many lathes?", "tools.csv", sheets, cast(Any, Planner()), make_test_settings()
    )
    told = {
        messages["content"].rsplit("Question: ", 1)[-1]: json.loads(reply["content"])
        for messages, reply in zip(asked[0][1:-1:2], asked[0][2:-1:2], strict=True)
    }
    assert told["How many tippers are there?"]["operation"] == "count"
    assert told["How many passengers may a minibus carry?"] == {"calculate": False}
    # The file is named, and an example repeats its name without making it a condition.
    assert asked[0][-1]["content"].startswith('File "tools.csv"\n')
    assert told["How many depot vans do we have?"]["filters"] == []


def _last(mode: Any, form: FinalForm) -> tuple[str, str]:
    direct = build_direct_messages("Task", mode, [(1, _chunk("Text."))], form)
    combined = build_combine_messages("Task", mode, [("a.md", 1, 1, "n [1]")], 900, None, form)
    return str(direct[-1]["content"]), str(combined[-1]["content"])


def test_a_focused_summary_goes_section_by_section() -> None:
    for prompt in _last("summarize", FinalForm(focus="Who led?")):
        assert "Go through the sections in order" in prompt
    for prompt in _last("summarize", FinalForm()):
        assert "Go through the sections" not in prompt


def test_a_comparison_gives_both_sides_of_each_subject() -> None:
    for prompt in _last("compare", FinalForm(filenames=("a.md", "b.md"))):
        assert "- **…**: a.md: … [n]; b.md: … [n]" in prompt
        assert "not mentioned" in prompt
        assert "the focus asks about" not in prompt
    for prompt in _last("compare", FinalForm("pets", ("a.md", "b.md"))):
        # Every heading was listed, "not mentioned; not mentioned".
        assert "every point on the focus" in prompt and "every subject" not in prompt
        assert "a point neither covers gets no line" in prompt


def test_a_layout_asked_for_is_kept() -> None:
    request = SummaryRequest(
        mode="compare", filenames=("a.md", "b.md"), instruction=" the \n rent "
    )
    form = final_form(request, make_test_settings(answer_format="table"))
    assert form == FinalForm("the rent", ("a.md", "b.md"), free_layout=False)
    assert "**…**" not in "".join(_last("compare", form))
    assert "not mentioned" in _last("compare", form)[0]
    assert "one line for every point" not in _last("summarize", form)[0]


def test_among_many_rows_the_one_with_the_column_asked_about_is_given() -> None:
    often = "\n".join(
        f"Asset: M-104; Service date: 2026-01-{i + 10}; Hours: {i}" for i in range(MAX_NAMED_ROWS)
    )
    chunks = [_chunk(often), _chunk(MACHINES)]
    assert [row for _, row in named_rows("At which site is M-104?", chunks)] == [
        "Asset: M-104; Type: Band saw; Site: Leeds; Purchased: 2014-03-04"
    ]
    assert named_rows("Tell me about M-104", chunks) == []


def test_notes_on_a_whole_document_have_a_line_for_every_section() -> None:
    part = [(1, _chunk("Annual leave is 28 days."))]
    asked = build_notes_messages("Summarize a.md.", "a.md", 1, 2, part)[-1]["content"]
    assert "one line of notes for every section" in asked
    focused = build_notes_messages("Summarize a.md.", "a.md", 1, 2, part, focus="leave")
    assert "say about: leave" in focused[-1]["content"]
    assert "every section" not in focused[-1]["content"]


def test_all_the_notes_reach_the_final_call_when_the_window_holds_them() -> None:
    known = make_test_settings(llm_provider="ollama", ollama_num_ctx=16384)
    assert notes_char_budget(known) > 4 * batch_char_budget(known)
    small = make_test_settings(llm_provider="ollama", llm_context_window=4096)
    assert notes_char_budget(small) == batch_char_budget(small)
    unknown = make_test_settings(llm_provider="openai_compatible", llm_context_window=0)
    assert notes_char_budget(unknown) == 2 * batch_char_budget(unknown)


def test_a_short_note_leaves_its_room_to_a_long_one() -> None:
    assert fit_notes(["a" * 100, "b" * 3000], 3200) == ["a" * 100, "b" * 3000]
    assert [len(text) for text in fit_notes(["a" * 100, "b" * 900, "c" * 900], 1100)] == [
        100,
        500,
        500,
    ]


def test_each_of_two_rows_asked_about_is_given() -> None:
    lathes = "\n".join(f"Asset: M-{200 + i}; Type: Lathe; Site: Porto" for i in range(9))
    chunks = [
        _chunk(f"Asset: M-102; Type: Band saw; Site: Leeds\nAsset: M-117; Type: Drill\n{lathes}")
    ]
    both = named_rows("Which is older, the band saw M-102 or M-117?", chunks)
    assert [row.split(";")[0] for _, row in both] == ["Asset: M-102", "Asset: M-117"]
    # Nine rows have "Porto": it picks out none, and doesn't hide the one that is meant.
    at_porto = named_rows("Is M-102 at the Porto site?", chunks)
    assert [row.split(";")[0] for _, row in at_porto] == ["Asset: M-102"]


def test_a_row_of_a_wide_sheet_is_given_whole() -> None:
    wide = [
        f"Asset: W-{i}00; " + "; ".join(f"Property {k}: {k * i} units" for k in range(60))
        for i in range(1, 5)
    ]
    assert len(wide[1]) > 1000
    assert named_rows("What is property 7 of W-200?", [_chunk("\n".join(wide))]) == [(1, wide[1])]


def test_two_things_asked_about_are_each_to_be_answered() -> None:
    lathes = "\n".join(f"Asset: M-{200 + i}; Type: Lathe; Cost: {i}50" for i in range(9))
    chunks = [_chunk(f"Asset: M-102; Type: Band saw; Cost: 900\n{lathes}")]
    two = build_grounded_messages("What do M-102 and M-203 cost?", chunks)[-1]["content"]
    assert "answer for each of them from its own row" in two
    # Two rows of one machine are not two machines.
    log = [_chunk(f"Asset: M-102; Serviced: May\nAsset: M-102; Serviced: June\n{lathes}")]
    one = build_grounded_messages("When was M-102 serviced?", log)[-1]["content"]
    assert "Answer from the row that has it" in one


@pytest.mark.parametrize(
    ("question", "strict"),
    [
        ("When was M-104 purchased?", False),
        ("What does M-104 weigh?", True),
        # "Asset" only introduces the machine: it isn't what is asked for.
        ("What does asset M-104 weigh?", True),
        ("Where is M-104?", True),
    ],
)
def test_the_columns_are_named_when_the_question_names_none(question: str, strict: bool) -> None:
    prompt = _prompt(question, _chunk(MACHINES))
    assert ("The rows state only: Asset, Type, Site, Purchased" in prompt) is strict
    assert ("do not infer it from another column" in prompt) is not strict


def test_no_rows_where_two_things_are_named_and_no_column() -> None:
    assert "Found for this question" in _prompt("What does M-104 weigh?", _chunk(MACHINES))
    assert "Found for this question" not in _prompt(
        "What do M-104 and M-105 weigh?", _chunk(MACHINES)
    )
    costs = "\n".join(f"Asset: M-{100 + i}; Cost: {i}50" for i in range(9))
    more = _prompt("Which costs more, M-104 or M-105?", _chunk(costs))
    assert "answer for each of them from its own row" in more


def test_a_column_is_named_in_any_form_of_its_words() -> None:
    rows = [(1, "Asset: M-104; Purchase cost: 900; Location: Porto; Service date: 2026-01-03")]
    for question in (
        "What did M-104 cost?",
        "Where is M-104 located?",
        "When was M-104 last serviced?",
        "When was M-104 purchased?",
    ):
        assert asks_for_column(question, rows), question
    assert not asks_for_column("What does asset M-104 weigh?", rows)


def test_notes_fit_the_smaller_of_two_models_windows() -> None:
    large = make_test_settings(
        llm_provider="openai", openai_model="gpt-4o-mini", openai_api_key="k"
    )
    backed = large.model_copy(
        update={"llm_fallback_provider": "ollama", "llm_fallback_model": "tiny-model"}
    )
    small = backed.model_copy(update={"llm_provider": "ollama", "ollama_model": "tiny-model"})
    alone = small.model_copy(update={"llm_fallback_provider": ""})
    assert notes_char_budget(backed) == notes_char_budget(alone) < notes_char_budget(large)
    # Ollama's window not known: it cuts a longer prompt without a word.
    unknown = alone.model_copy(update={"ollama_num_ctx": 0})
    assert notes_char_budget(unknown) == batch_char_budget(unknown)

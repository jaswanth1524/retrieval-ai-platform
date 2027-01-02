"""REGISTER_ANSWERS: a question about several documents, answered with a register's rows."""

from __future__ import annotations

import datetime
import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from api.citation_checks import unsupported_claims
from api.generation import ChatMessage, GenerationError
from api.llm import reset_finish_reason
from api.openai_format import sources_text
from api.prompting import format_context_chunk
from api.question_registers import (
    RegisterFilter,
    RegisterPlan,
    TextFilter,
    asks_about_several,
    in_words,
    plan_from_reply,
)
from api.register_use import RegisterUse
from api.registers import Register, RegisterRow
from api.reranking import RegisterRowText, RerankedChunk
from api.settings import AppSettings
from cli.client import register_text
from cli.question_commands import _saved_answer
from tests.helpers.register_questions import (
    ANSWER,
    FIELDS,
    LEASES,
    PLAN,
    QUESTION,
    RegisterGenerator,
    leases,
    stored_row,
)
from tests.routes_http.support import upload_and_wait

TODAY = datetime.date(2027, 1, 2)


def _tables() -> dict[str, tuple[Register, list[RegisterRow]]]:
    register = Register("leases1", "", "Leases", FIELDS, tuple(LEASES), (), 0.0, "someone")
    rows = []
    for name in LEASES:
        row = stored_row(name, f"{name}-0")
        rows.append(RegisterRow(name, "read", row, row.content))
    return {"Leases": (register, rows)}


def _plan(question: str, *filters: tuple[str, str, str], **reply: Any) -> RegisterPlan | None:
    wanted = [{"field": field, "test": test, "value": value} for field, test, value in filters]
    raw = json.dumps({"table": "Leases", "filters": wanted, "show": [], "missing": [], **reply})
    return plan_from_reply(raw, question, _tables(), TODAY)


def _said(question: str, *filters: tuple[str, str, str]) -> list[str] | None:
    plan = _plan(question, *filters)
    return None if plan is None else [in_words(each) for each in plan.filters]


# --- Which questions are put to a register ---


@pytest.mark.parametrize(
    "question",
    [
        "Which leases end in 2027?",
        "How many contracts are governed by Irish law?",
        "List the contracts that renew automatically.",
        "Who are the suppliers whose contracts end after 30 September 2027?",
        "Which contracts end within how many days?",
        "Welche Verträge enden 2026?",
        "Quelles machines sont dans le Workshop ?",
    ],
)
def test_a_question_about_several_documents_is_put_to_a_register(question: str) -> None:
    assert asks_about_several(question)


@pytest.mark.parametrize(
    "question",
    [
        "What is the rent of Oak Ltd?",
        "What is the total value of all contracts?",
        "Which contract has the highest annual value?",
        "What is the average annual value of our contracts?",
        "Who must approve a contract above 50,000 EUR a year?",
        "How many vacation days do full-time staff get?",
        "After how many hours of flight is business class allowed?",
        "How many visitors can I take in with me?",
        "Wie viele Tage vor der Reise müssen Flüge gebucht werden?",
    ],
)
def test_one_about_a_single_document_or_all_of_them_together_is_not(question: str) -> None:
    assert not asks_about_several(question)


# --- What the model's reply may say ---


@pytest.mark.parametrize(
    ("question", "test", "value", "wanted"),
    [
        # Both models give a year or a month by one of its days.
        ("Which leases end in 2027?", ">=", "2027-01-01", "end date = 2027"),
        ("Which leases end in 2027?", "<=", "2027-12-31", "end date = 2027"),
        ("Which leases end in February 2027?", "=", "2027-02-28", "end date = 2027-02"),
        ("Which leases end on 28 February 2027?", "=", "2027-02-28", "end date = 2027-02-28"),
        ("Which leases end after 2027?", ">", "2027-12-31", "end date > 2027"),
        ("Which leases end before 2028?", "<=", "2028", "end date < 2028"),
        ("Which leases end before 2028?", "<=", "2028-01-01", "end date < 2028"),
        ("Which leases end before 2028?", "<=", "2027-12-31", "end date < 2028"),
        ("Which leases end after June 2027?", ">=", "2027-06-30", "end date > 2027-06"),
        ("Which leases end before 1 April 2027?", "<", "2027-04-01", "end date < 2027-04-01"),
        ("Which leases end on or before 1 April 2027?", "<=", "2027-04-01", None),
        ("Welche Mietverträge enden nach 2027?", ">", "2027-12-31", "end date > 2027"),
        ("Which leases end this year?", ">=", "2027-01-01", "end date = 2027"),
        ("Which leases have expired?", "<", "2027-01-02", "end date < 2027-01-02"),
    ],
)
def test_a_date_is_compared_as_the_question_has_it(
    question: str, test: str, value: str, wanted: str | None
) -> None:
    assert _said(question, ("end date", test, value)) == [wanted or f"end date {test} {value}"]


def test_the_next_days_start_today() -> None:
    said = _said("Which leases end in the next 90 days?", ("end date", "<=", "2027-04-02"))
    assert said == ["end date <= 2027-04-02", "end date >= 2027-01-02"]


def test_a_date_nobody_asked_for_means_no_register() -> None:
    question = "Which tenants failed their last inspection?"
    assert _plan(question, ("end date", "<", "2027-01-02")) is None


@pytest.mark.parametrize(
    "reply",
    [
        {"missing": ["inspector"]},
        {"table": "Contracts"},
        {"filters": []},
        {"filters": [{"field": "inspector", "test": "=", "value": "Veritek"}]},
        {"filters": "2027"},
    ],
)
def test_a_reply_that_does_not_fit_the_table_is_left(reply: dict[str, Any]) -> None:
    assert _plan("Which leases end in 2027?", ("end date", "=", "2027"), **reply) is None


@pytest.mark.parametrize("raw", ["", "I can't say.", "{", "[1]", '{"table": "Leases"}'])
def test_a_reply_that_cannot_be_read_is_left(raw: str) -> None:
    assert plan_from_reply(raw, "Which leases end in 2027?", _tables(), TODAY) is None


def test_every_figure_of_the_question_must_be_in_the_filter() -> None:
    question = "Which leases above 10,000 EUR end in 2027?"
    assert _plan(question, ("end date", "=", "2027")) is None
    assert _plan(question, ("end date", "=", "2027"), ("rent", ">", "20,000 EUR")) is None
    plan = _plan(question, ("end date", "=", "2027"), ("rent", ">", "10,000 EUR"))
    assert plan is not None and [type(each) for each in plan.filters] == [RegisterFilter] * 2


def test_a_filter_no_value_can_be_compared_with_is_left() -> None:
    question = "Which leases are over 400 kg?"
    assert _plan(question, ("rent", ">", "400 kg")) is None


def test_a_text_is_looked_for_not_compared() -> None:
    plan = _plan("Which leases are with Elm GmbH?", ("tenant", "=", "Elm GmbH"))
    assert plan is not None and isinstance(plan.filters[0], TextFilter)


# --- The answer ---


def test_the_rows_that_fit_are_sources_from_the_passages_they_were_read_in(
    tmp_path: Path,
) -> None:
    generator = RegisterGenerator()
    with leases(tmp_path, generator) as world:
        answered = world.ask()
        cited = {source["filename"]: source for source in answered["sources"]}
        assert set(cited) == {"oak.txt", "ash.txt"}
        for name, source in cited.items():
            assert source["chunk_id"] == world.chunk_id(name)
            assert LEASES[name][1] in source["register_row"]
        register = answered["register_use"]
        assert (register["documents"], register["matched"], register["left_out"]) == (4, 2, 0)
        assert register["fitting"] == ["ash.txt", "oak.txt"]
        assert register["uncompared_documents"] == ["fig.txt"]
        assert "2 of 4 documents fit end date = 2027: ash.txt, oak.txt." in register["text"]
        assert (
            "1 couldn't be compared, with no value or an unclear one: fig.txt."
            in (register["text"])
        )
        # Said again last, beside the instructions, where a small model reads it.
        assert "What fits, 2 in all: " in generator.prompts[0].rsplit("Instructions:", 1)[-1]


def test_the_stream_says_the_same_and_its_trace_keeps_the_rows(tmp_path: Path) -> None:
    with leases(tmp_path, RegisterGenerator(), answer_cache_size=0) as world:
        answered, events = world.ask(), world.events()
        stages = [event["stage"] for event in events if event["type"] == "stage"]
        assert "reading_register" in stages
        done = next(event for event in events if event["type"] == "done")
        assert done["register_use"] == answered["register_use"]
        assert [s["register_row"] for s in done["sources"]] == [
            s["register_row"] for s in answered["sources"]
        ]
        trace = world.client.get(f"/traces/{done['trace_id']}").json()
        rows = [c["register_row"]["name"] for c in trace["candidates"] if c["register_row"]]
        assert sorted(rows) == ["Ash SA", "Oak Ltd"]


def test_a_changed_an_unread_and_a_deleted_document_are_told(tmp_path: Path) -> None:
    with leases(tmp_path, RegisterGenerator(), register=False, answer_cache_size=0) as world:
        ids = {name: world.chunk_id(name) for name in LEASES}
        world.keep(
            stored_row("oak.txt", ids["oak.txt"]),
            stored_row("ash.txt", ids["ash.txt"], content=b"an earlier text"),
            stored_row("elm.txt", ids["elm.txt"]),
        )
        register = world.ask()["register_use"]
        assert register["fitting"] == ["oak.txt"]
        assert (register["changed"], register["unread"]) == (1, 1)
        assert "1 has changed since being read. 1 isn’t read yet." in register["text"]

        assert world.client.delete("/documents/oak.txt").status_code == 200
        register = world.ask()["register_use"]
        assert (register["documents"], register["matched"]) == (3, 0)


def test_the_scope_of_the_question_applies(tmp_path: Path) -> None:
    with leases(tmp_path, RegisterGenerator(answer="Oak Ltd [1].")) as world:
        register = world.ask(filenames=["oak.txt", "elm.txt"])["register_use"]
        assert (register["documents"], register["fitting"]) == (2, ["oak.txt"])
        assert world.ask(filenames=["nothing.txt"])["register_use"] is None


def test_a_passage_cut_another_way_is_found_by_its_quote(tmp_path: Path) -> None:
    with leases(tmp_path, RegisterGenerator(), register=False) as world:
        world.keep(*(stored_row(name, "gone") for name in LEASES))
        answered = world.ask()
        assert answered["register_use"]["left_out"] == 0
        assert {s["chunk_id"] for s in answered["sources"]} == {
            world.chunk_id("oak.txt"),
            world.chunk_id("ash.txt"),
        }


def test_what_does_not_reach_the_answer_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("api.question_registers.MAX_ROWS", 1)
    with leases(tmp_path, RegisterGenerator(answer="Ash SA [1].")) as world:
        register = world.ask()["register_use"]
        assert (register["matched"], register["left_out"]) == (2, 1)
        assert "1 that fits didn't make it into the answer." in register["text"]


def test_nothing_fits_is_said_too(tmp_path: Path) -> None:
    plan = {**PLAN, "filters": [{"field": "end date", "test": "=", "value": "2035"}]}
    with leases(tmp_path, RegisterGenerator(plan)) as world:
        answered = world.ask("Which leases end in 2035?")
        assert answered["register_use"]["matched"] == 0
        assert "0 of 4 documents fit end date = 2035." in answered["register_use"]["text"]


@pytest.mark.parametrize(
    "plan", [GenerationError("down"), "no idea", {**PLAN, "missing": ["inspector"]}]
)
def test_without_a_plan_the_question_gets_its_normal_answer(tmp_path: Path, plan: Any) -> None:
    generator = RegisterGenerator(plan)
    with leases(tmp_path, generator, answer_cache_size=0) as world:
        answered = world.ask()
        assert answered["register_use"] is None and answered["answer"] == ANSWER
        assert all(source["register_row"] is None for source in answered["sources"])
        with_register = generator.prompts[-1]
    with leases(tmp_path / "off", other := RegisterGenerator(), register_answers=False) as world:
        world.ask()
    # Byte for byte the prompt of a server without the setting.
    assert other.planned == [] and other.prompts[-1] == with_register


def test_picked_passages_and_single_facts_ask_no_register(tmp_path: Path) -> None:
    generator = RegisterGenerator()
    with leases(tmp_path, generator) as world:
        assert world.ask("What is the rent of Oak Ltd?")["register_use"] is None
        world.ask(page_min=1, page_max=1)
        assert generator.planned == []


def test_a_row_read_again_is_not_answered_from_the_cache(tmp_path: Path) -> None:
    generator = RegisterGenerator()
    with leases(tmp_path, generator, register=False) as world:
        ids = {name: world.chunk_id(name) for name in LEASES}
        world.keep(stored_row("oak.txt", ids["oak.txt"]))
        assert world.ask()["register_use"]["fitting"] == ["oak.txt"]
        assert world.ask()["cached"] is True
        world.store.delete("leases1")
        world.keep(*(stored_row(name, ids[name]) for name in LEASES))
        again = world.ask()
        assert again["cached"] is False
        assert again["register_use"]["fitting"] == ["ash.txt", "oak.txt"]


def test_a_saved_answer_is_checked_against_its_rows(tmp_path: Path) -> None:
    answer = "Oak Ltd's lease ends on 31 March 2027 [2]."
    with leases(tmp_path, RegisterGenerator(answer=answer)) as world:
        source = world.ask()["sources"][0]
        keys = ("source_number", "filename", "chunk_id", "register_row")
        body = {"answer": answer, "sources": [{key: source[key] for key in keys}]}
        checked = world.client.post("/questions/recheck", json=body).json()
        assert checked["sentences"][0]["status"] == "supported"
        changed = b"The tenant is Oak Ltd. The lease ends on 31 May 2029."
        assert upload_and_wait(world.client, "oak.txt", changed)["state"] == "done"
        checked = world.client.post("/questions/recheck", json=body).json()
        assert checked["still_holds"] is False


class _CutOff(RegisterGenerator):
    """Stops at the token limit after the first document, then writes the rest."""

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        if self.prompts:
            yield " [1], which ends on 31 March 2027, and Ash SA [2]."
            reset_finish_reason("stop")
            return
        self.prompts.append(messages[-1]["content"])
        yield "Two leases end in 2027: Oak Ltd"
        reset_finish_reason("length")


def test_a_continued_answer_still_says_what_the_register_said(tmp_path: Path) -> None:
    with leases(tmp_path, _CutOff(), answer_cache_size=0, auto_continue_max=0) as world:
        first = world.events()[-1]
        assert first["truncated"]
        body = {"trace_id": first["trace_id"]}
        lines = world.client.post("/questions/continue", json=body).text.splitlines()
        done = [json.loads(line[5:]) for line in lines if line.startswith("data:")][-1]
        assert done["register_use"] == first["register_use"]
        assert all(source["register_row"] for source in done["sources"])
        assert not done["unsupported_numbers"]
        trace = world.client.get(f"/traces/{done['trace_id']}").json()
        assert trace["register_use"] == first["register_use"]


def test_docrag_ask_keeps_the_rows_for_a_recheck() -> None:
    source = {"source_number": 1, "filename": "oak.txt", "chunk_id": "c"}
    saved = {"answer": ANSWER, "sources": [{**source, "register_row": "end date: 2027"}]}
    assert _saved_answer(json.dumps(saved))[1] == saved["sources"]


# --- Around it ---


def _chunk(name: str, number: int, values: str) -> RerankedChunk:
    return RerankedChunk(
        point_id=f"register:{name}",
        filename=name,
        page=1,
        section="",
        chunk_id=f"{name}-{number}",
        text="A lease.",
        retrieval_score=0.0,
        rerank_score=0.0,
        register_row=RegisterRowText(values, "One of 2 documents", name=values),
    )


def test_a_list_is_held_against_its_rows_together() -> None:
    rows = [
        _chunk("oak.txt", 0, "automatic renewal: yes; supplier: Oak Ltd"),
        _chunk("ash.txt", 0, "automatic renewal: yes; supplier: Ash SA"),
    ]
    good = "The contracts with automatic renewal are those of Oak Ltd [1] and Ash SA [2]."
    assert unsupported_claims(good, rows) == 0
    bad = "Parking spaces outside the building belong to visitors [1] and couriers [2]."
    assert unsupported_claims(bad, rows) == 1
    assert "automatic renewal: yes" in format_context_chunk(1, rows[0])


def test_it_is_said_in_words_everywhere() -> None:
    use = RegisterUse("r1", "Leases", ("end date = 2027",), 30, 25, ("a.txt", "b.txt"), left_out=23)
    assert "25 of 30 documents fit end date = 2027: a.txt, b.txt and 23 more." in use.text
    assert RegisterUse.from_dict(use.as_dict()) == use
    assert use.text in sources_text([], use.as_dict() | {"text": use.text})
    assert register_text({"register_use": {**use.as_dict(), "text": use.text}}) == use.text


def test_a_long_name_does_not_make_a_long_note() -> None:
    names = tuple(f"{number}-{'x' * 900}.txt" for number in range(20))
    use = RegisterUse("r1", "Leases", ("end date = 2027",), 30, 20, names)
    assert len(use.text) < 2500 and "19-xxx" in use.text


def test_an_openai_client_reads_the_note_under_the_answer(tmp_path: Path) -> None:
    with leases(tmp_path, RegisterGenerator(), chat_completions_enabled=True) as world:
        body = {"model": "docrag", "messages": [{"role": "user", "content": QUESTION}]}
        reply = world.client.post("/v1/chat/completions", json=body).json()
        said = reply["choices"][0]["message"]["content"]
        assert said.startswith(ANSWER)
        assert "Register “Leases”: 2 of 4 documents fit end date = 2027" in said

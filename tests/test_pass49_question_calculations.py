"""Pass 49: SPREADSHEET_CALCULATIONS in questions, and POST /documents/{name}/calculate."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.calculation import Calculation, TableFilter, TableQuery
from api.citations import SourceCitation, unsupported_numbers
from api.dependencies import clear_dependency_caches, get_generator
from api.doctor import diagnose
from api.generation import ChatMessage, GenerationError
from api.prompting import fit_prompt_to_context_window, format_context_chunk
from api.question_calculations import (
    SYSTEM_PROMPT,
    asks_for_calculation,
    plan_calculation,
    query_from_reply,
)
from api.reranking import RerankedChunk
from api.settings import AppSettings
from api.table_query import SheetColumns
from api.verify import self_check
from cli.question_commands import _saved_answer
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

SALES = b"Region,Month,Q1\nNorth,Jan,1200.5\nSouth,Jan,300\nNorth,Feb,99.5\nNorth,Mar,n/a\n"
PLAN: dict[str, Any] = {
    "calculate": True,
    "sheet": None,
    "operation": "sum",
    "column": "Q1",
    "filters": [{"column": "Region", "test": "equals", "value": "North"}],
    "group_by": None,
}
QUESTION = "What is the total of Q1 for the North region?"
ANSWER = "The total of Q1 for the North region is 1,300 [1]."


class PlanningGenerator:
    """Fills in ``plan`` when asked to, and otherwise answers."""

    def __init__(self, plan: Any = PLAN, answer: str = ANSWER) -> None:
        self.plan, self.answer = plan, answer
        self.planned: list[str] = []
        self.prompts: list[str] = []

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if messages[0]["content"] == SYSTEM_PROMPT:
            self.planned.append(messages[-1]["content"])
            if isinstance(self.plan, Exception):
                raise self.plan
            return self.plan if isinstance(self.plan, str) else json.dumps(self.plan)
        self.prompts.append(messages[-1]["content"])
        return self.answer

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        yield self.complete(messages, settings)


@contextmanager
def _asking(tmp_path: Path, generator: PlanningGenerator, **settings: Any) -> Iterator[TestClient]:
    clear_dependency_caches()
    values = {
        "raw_document_dir": str(tmp_path / "raw"),
        "spreadsheet_calculations": True,
        "chunk_size_tokens": 200,
        **settings,
    }
    app = hermetic_app(made := make_settings(**values), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: generator
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api.main.get_app_settings", lambda: made)
        patch.setattr("api.dependencies.get_app_settings", lambda: made)
        with TestClient(app) as client:
            yield client
    clear_dependency_caches()


def _ask(client: TestClient, question: str = QUESTION, **body: Any) -> dict[str, Any]:
    response = client.post("/questions", json={"question": question, **body})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _events(client: TestClient, question: str = QUESTION) -> list[dict[str, Any]]:
    response = client.post("/questions/stream", json={"question": question})
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def test_an_answer_carries_the_figure_worked_out_over_the_sheet(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with _asking(tmp_path, generator, answer_cache_size=0) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = _ask(client)
        calculation = answered["sources"][0]["calculation"]
        assert (calculation["value"], calculation["rows_used"], calculation["rows_skipped"]) == (
            "1,300",
            2,
            1,
        )
        assert '"Region", for example "North", "South"' in generator.planned[0]
        assert 'where "Region" is "North" is 1,300.' in generator.prompts[0]
        assert "(2 rows used, 1 without a number skipped)" in generator.prompts[0]
        # And again last, beside the instructions, where a small model reads it.
        assert "in source [1]: The sum of" in generator.prompts[0].rsplit("Instructions:", 1)[1]
        assert not answered.get("unsupported_numbers")

        events = _events(client)
        stages = [event["stage"] for event in events if event["type"] == "stage"]
        assert stages.index("searching") < stages.index("calculating") < stages.index("reading")
        done = next(event for event in events if event["type"] == "done")
        assert done["sources"][0]["calculation"] == calculation
        assert not done.get("unsupported_claims") and not done.get("unsupported_numbers")

        trace = client.get(f"/traces/{done['trace_id']}").json()
        assert [c["calculation"] for c in trace["candidates"] if c["cited"]] == [calculation]


def test_check_again_repeats_the_calculation(tmp_path: Path) -> None:
    with _asking(tmp_path, PlanningGenerator()) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = _ask(client)
        _, sources = _saved_answer(json.dumps(answered))
        body = {"answer": ANSWER, "sources": sources}
        same = client.post("/questions/recheck", json=body).json()
        assert same["still_holds"] is True and same["sentences"][0]["status"] == "supported"

        changed = SALES.replace(b"99.5", b"199.5")
        assert upload_and_wait(client, "sales.csv", changed)["state"] == "done"
        after = client.post("/questions/recheck", json=body).json()
        assert after["still_holds"] is False
        assert after["sentences"][0]["status"] == "numbers_differ"


def test_a_share_has_the_figure_worked_out_again_not_as_sent(tmp_path: Path) -> None:
    with _asking(
        tmp_path,
        PlanningGenerator(),
        shares_enabled=True,
        share_store_path=str(tmp_path / "shares.db"),
    ) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        (source,) = _ask(client)["sources"]
        forged = {**source["calculation"], "value": "9,999", "text": "The sum is 9,999."}
        turn = {"question": QUESTION, "answer": ANSWER}
        turns = [{**turn, "sources": [{**source, "calculation": forged}]}]
        made = client.post("/shares", json={"title": "Q1", "turns": turns})
        assert made.status_code == 201, made.text
        (shown,) = client.get(f"/shares/{made.json()['id']}").json()["conversation"]
        calculation = shown["sources"][0]["calculation"]
        assert calculation["value"] == "1,300" and "9,999" not in calculation["text"]


@pytest.mark.parametrize(
    "plan",
    [
        {"calculate": False},
        "I think the total is 42.",
        {**PLAN, "column": "Q4"},
        {**PLAN, "operation": "median"},
        {**PLAN, "filters": [{"column": "Region", "test": "equals", "value": "West"}]},
        {**PLAN, "filters": [{"column": "Region"}]},
        GenerationError("down"),
    ],
)
def test_an_unclear_or_wrong_request_leaves_the_normal_answer(tmp_path: Path, plan: Any) -> None:
    generator = PlanningGenerator(plan)
    with _asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = _ask(client)
        assert generator.planned and answered["answer"] == ANSWER
        assert answered["sources"][0]["calculation"] is None
        assert "calculated from every row" not in generator.prompts[0]


def test_when_the_model_is_not_asked_at_all(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with _asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "notes.md", b"# North\nThe Q1 total is due")["state"]
        _ask(client)  # no spreadsheet among the passages
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        _ask(client, "Who runs the North region?", filenames=["sales.csv"])
        _ask(client, page_min=1, page_max=1, filenames=["sales.csv"])  # pages picked
        assert generator.planned == []
        _ask(client, filenames=["sales.csv"])
        assert len(generator.planned) == 1
    off = PlanningGenerator()
    with _asking(tmp_path / "off", off, spreadsheet_calculations=False) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        _ask(client)
        assert off.planned == []


def test_a_replaced_original_is_not_calculated_from(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with _asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        kept = [path for path in (tmp_path / "raw").rglob("*") if path.is_file()]
        (stored,) = [path for path in kept if path.read_bytes() == SALES]
        stored.write_bytes(SALES + b"North,Apr,5\n")
        assert _ask(client)["sources"][0]["calculation"] is None
        assert generator.planned == []
        refused = client.post("/documents/sales.csv/calculate", json={"operation": "count"})
        assert refused.status_code == 409


def test_the_route_works_a_figure_out(tmp_path: Path) -> None:
    with _asking(tmp_path, PlanningGenerator(), api_key="full", api_read_key="read") as client:
        full, read = {"X-API-Key": "full"}, {"X-API-Key": "read"}
        assert upload_and_wait(client, "sales.csv", SALES, headers=full)["state"] == "done"
        url = "/documents/sales.csv/calculate"
        body = {"operation": "sum", "column": "q1", "group_by": "region"}
        found = client.post(url, json=body, headers=read).json()
        assert found["value"] == "1,600" and found["rows"] == "2-4"
        assert found["query"]["column"] == "Q1"
        assert [(g["group"], g["value"]) for g in found["groups"]] == [
            ("North", "1,300"),
            ("South", "300"),
        ]
        assert client.post(url, json=body).status_code == 401
        bad = client.post(url, json={"operation": "sum", "column": "Q9"}, headers=read)
        assert bad.status_code == 400 and "no column 'Q9'" in bad.json()["detail"]
        assert client.post(url, json={"operation": "median"}, headers=read).status_code == 422
        gone = client.post("/documents/b.csv/calculate", json=body, headers=read)
        assert gone.status_code == 404


def test_without_stored_originals_the_route_says_so(tmp_path: Path) -> None:
    with _asking(tmp_path, PlanningGenerator(), raw_document_dir="") as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        refused = client.post("/documents/sales.csv/calculate", json={"operation": "count"})
        assert refused.status_code == 409 and "RAW_DOCUMENT_DIR" in refused.json()["detail"]
        assert _ask(client)["sources"][0]["calculation"] is None


def test_the_doctor_names_the_missing_setting() -> None:
    on = make_test_settings(spreadsheet_calculations=True)
    kept = make_test_settings(spreadsheet_calculations=True, raw_document_dir="/data/raw")
    assert "SPREADSHEET_CALCULATIONS" in [each.subject for each in diagnose(on)]
    assert "SPREADSHEET_CALCULATIONS" not in [each.subject for each in diagnose(kept)]


def _chunk(number: int, **values: Any) -> RerankedChunk:
    return RerankedChunk(
        **{
            "point_id": f"p{number}",
            "filename": "s.csv",
            "page": 1,
            "section": "Rows",
            "chunk_id": f"c{number}",
            "text": "Region: North; Q1: 99.5 " + "word " * 60,
            "retrieval_score": 1.0,
            "rerank_score": 1.0,
            **values,
        }
    )


WORKED_OUT = Calculation(
    TableQuery("sum", "Q1", "Rows", (TableFilter("Region", "equals", "North"),)),
    "1,300",
    2,
    0,
    'Calculated from every row: sum of "Q1" where "Region" is "North" = 1,300 (2 rows used).',
)


def test_the_figure_stays_in_a_prompt_that_has_to_be_cut() -> None:
    chunks = [_chunk(1), _chunk(2), _chunk(3, calculation=WORKED_OUT, expanded_text="wide " * 90)]
    settings = make_test_settings(prompt_token_budget=500)
    fitted = fit_prompt_to_context_window("Total?", chunks, [], settings)
    assert len(fitted.context_chunks) < 3
    kept = fitted.context_chunks[-1]
    assert kept.point_id == "p3" and "= 1,300" in format_context_chunk(1, kept)


def test_checks_read_the_figure() -> None:
    chunk = _chunk(1, calculation=WORKED_OUT)
    assert unsupported_numbers(ANSWER, [chunk]) == 0
    assert unsupported_numbers(ANSWER, [_chunk(1)]) == 1
    source = SourceCitation(1, "s.csv", 1, "Rows", "c1", chunk.text, calculation=WORKED_OUT)
    assert self_check(ANSWER, [source])[0].status == "supported"
    wrong = self_check(ANSWER.replace("1,300", "1,400"), [source])
    assert wrong[0].status == "numbers_differ"


def test_what_reads_as_asking_for_a_calculation() -> None:
    for asked in (
        "How many orders are open?",
        "How often was M-110 serviced?",
        "Average price by region",
        "Summe von Q1?",
    ):
        assert asks_for_calculation(asked)
    for asked in ("Who runs the north office?", "What is the refund policy?"):
        assert not asks_for_calculation(asked)


def test_a_reply_wrapped_in_words_is_still_read() -> None:
    found = query_from_reply(f"Here you go:\n```json\n{json.dumps(PLAN)}\n```")
    assert found == TableQuery("sum", "Q1", None, (TableFilter("Region", "equals", "North"),))
    numbers = {**PLAN, "filters": [{"column": "Q1", "test": "greater", "value": 100}]}
    read = query_from_reply(json.dumps(numbers))
    assert read is not None and read.filters[0].value == "100"


def test_a_wide_workbook_is_described_within_a_limit() -> None:
    generator = PlanningGenerator({"calculate": False})
    wide = SheetColumns("S", tuple((f"Column {n}", ("x" * 40,) * 12) for n in range(300)), 10)
    assert (
        plan_calculation("Total?", "wide.xlsx", [wide] * 20, generator, make_test_settings())
        is None
    )
    assert len(generator.planned[0]) < 7000


def test_a_condition_on_a_code_the_question_lacks_is_made_up() -> None:
    """ "How often is a band saw serviced?" became a count of the assets like "M-10"."""

    def planned(question: str, value: str) -> bool:
        filters = [{"column": "Region", "test": "contains", "value": value}]
        generator = PlanningGenerator({**PLAN, "filters": filters})
        return plan_calculation(question, "a.xlsx", [], generator, make_test_settings()) is not None

    assert not planned("How often is a band saw serviced?", "M-10")
    assert planned("How many services did m 104 have?", "M-104")
    assert planned("How many French orders in March 2026?", "France")
    assert planned("How many French orders in March 2026?", "2026-03-01")


def test_a_sentence_for_a_title_or_a_header_does_not_fail_the_answer(tmp_path: Path) -> None:
    title, header = "Report " + "long " * 200, "Amount " + "wide " * 120
    sheet = f"{title}\nRegion,{header},Q2\nN,1,2\nS,3,4\n".encode()
    generator = PlanningGenerator({"calculate": True, "operation": "sum", "column": header})
    with _asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "wide.csv", sheet)["state"] == "done"
        (source,) = _ask(client, "What is the total amount?")["sources"]
        assert source["calculation"]["value"] == "4"
        url = "/documents/wide.csv/calculate"
        assert client.post(url, json={"operation": "count"}).json()["value"] == "2"

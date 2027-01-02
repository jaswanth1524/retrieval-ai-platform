"""SPREADSHEET_CALCULATIONS in questions, and POST /documents/{name}/calculate."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from api.calculation import Calculation, TableFilter, TableQuery
from api.citations import SourceCitation, unsupported_numbers
from api.doctor import diagnose
from api.generation import GenerationError
from api.llm import reset_finish_reason
from api.prompting import ChatMessage, fit_prompt_to_context_window, format_context_chunk
from api.question_calculations import asks_for_calculation, plan_calculation, query_from_reply
from api.reranking import RerankedChunk
from api.settings import AppSettings
from api.table_query import SheetColumns
from api.verify import self_check
from cli.__main__ import main
from cli.client import DocragClient
from cli.question_commands import _saved_answer
from tests.factories import make_test_settings
from tests.helpers.calculations import (
    ANSWER,
    PLAN,
    QUESTION,
    SALES,
    PlanningGenerator,
    ask_about_sales,
    asking,
    stream_events,
)
from tests.routes_http.support import upload_and_wait


def test_an_answer_carries_the_figure_worked_out_over_the_sheet(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with asking(tmp_path, generator, answer_cache_size=0) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = ask_about_sales(client)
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

        events = stream_events(client)
        stages = [event["stage"] for event in events if event["type"] == "stage"]
        assert stages.index("searching") < stages.index("calculating") < stages.index("reading")
        done = next(event for event in events if event["type"] == "done")
        assert done["sources"][0]["calculation"] == calculation
        assert not done.get("unsupported_claims") and not done.get("unsupported_numbers")

        trace = client.get(f"/traces/{done['trace_id']}").json()
        assert [c["calculation"] for c in trace["candidates"] if c["cited"]] == [calculation]


def test_check_again_repeats_the_calculation(tmp_path: Path) -> None:
    with asking(tmp_path, PlanningGenerator()) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = ask_about_sales(client)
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
    with asking(
        tmp_path,
        PlanningGenerator(),
        shares_enabled=True,
        share_store_path=str(tmp_path / "shares.db"),
    ) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        (source,) = ask_about_sales(client)["sources"]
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
    with asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = ask_about_sales(client)
        assert generator.planned and answered["answer"] == ANSWER
        assert answered["sources"][0]["calculation"] is None
        assert "calculated from every row" not in generator.prompts[0]


def test_when_the_model_is_not_asked_at_all(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "notes.md", b"# North\nThe Q1 total is due")["state"]
        ask_about_sales(client)  # no spreadsheet among the passages
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        ask_about_sales(client, "Who runs the North region?", filenames=["sales.csv"])
        ask_about_sales(client, page_min=1, page_max=1, filenames=["sales.csv"])  # pages picked
        assert generator.planned == []
        ask_about_sales(client, filenames=["sales.csv"])
        assert len(generator.planned) == 1
    off = PlanningGenerator()
    with asking(tmp_path / "off", off, spreadsheet_calculations=False) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        ask_about_sales(client)
        assert off.planned == []


def test_a_replaced_original_is_not_calculated_from(tmp_path: Path) -> None:
    generator = PlanningGenerator()
    with asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        kept = [path for path in (tmp_path / "raw").rglob("*") if path.is_file()]
        (stored,) = [path for path in kept if path.read_bytes() == SALES]
        stored.write_bytes(SALES + b"North,Apr,5\n")
        assert ask_about_sales(client)["sources"][0]["calculation"] is None
        assert generator.planned == []
        refused = client.post("/documents/sales.csv/calculate", json={"operation": "count"})
        assert refused.status_code == 409


def test_the_route_works_a_figure_out(tmp_path: Path) -> None:
    with asking(tmp_path, PlanningGenerator(), api_key="full", api_read_key="read") as client:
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
        assert client.post(url, json={"operation": "mode"}, headers=read).status_code == 422
        gone = client.post("/documents/b.csv/calculate", json=body, headers=read)
        assert gone.status_code == 404


def test_the_route_ranks_shares_and_compares(tmp_path: Path) -> None:
    with asking(tmp_path, PlanningGenerator()) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        url = "/documents/sales.csv/calculate"
        north = {"column": "region", "test": "equals", "value": "North"}
        plain = {"operation": "sum", "column": "q1"}
        share = client.post(url, json={**plain, "filters": [north], "share_of": []}).json()
        assert share["value"] == "81.25%" and share["query"]["share_of"] == []
        assert "81.25% of the 1,600" in share["text"]
        apart = {"group_by": "region", "difference": ["north", "south"]}
        found = client.post(url, json={**plain, **apart}).json()
        assert found["value"] == "1,000" and found["query"]["difference"] == ["North", "South"]
        # What it says of itself asks for the same again.
        assert client.post(url, json=found["query"]).json()["value"] == "1,000"
        second = client.post(url, json={**plain, "group_by": "region", "top": 2, "nth": True})
        assert [group["group"] for group in second.json()["groups"]] == ["South"]
        refused = client.post(url, json={**plain, "nth": True})
        assert refused.status_code == 400 and "nth needs top" in refused.json()["detail"]
        assert client.post(url, json={**plain, "top": 0}).status_code == 422


def test_without_stored_originals_the_route_says_so(tmp_path: Path) -> None:
    with asking(tmp_path, PlanningGenerator(), raw_document_dir="") as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        refused = client.post("/documents/sales.csv/calculate", json={"operation": "count"})
        assert refused.status_code == 409 and "RAW_DOCUMENT_DIR" in refused.json()["detail"]
        assert ask_about_sales(client)["sources"][0]["calculation"] is None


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
    with asking(tmp_path, generator) as client:
        assert upload_and_wait(client, "wide.csv", sheet)["state"] == "done"
        (source,) = ask_about_sales(client, "What is the total amount?")["sources"]
        assert source["calculation"]["value"] == "4"
        url = "/documents/wide.csv/calculate"
        assert client.post(url, json={"operation": "count"}).json()["value"] == "2"


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [False, True])
async def test_an_agent_can_recheck_a_calculated_answer(tmp_path: Path, whole: bool) -> None:
    """The figure is in no row, so without its calculation a right answer read "No longer
    holds". ``ask`` shows the calculation's request; ``recheck_answer`` takes it back."""

    pytest.importorskip("mcp")
    from cli.mcp_server import build_server
    from tests.test_mcp_server import text_of

    with asking(tmp_path, PlanningGenerator(), answer_cache_size=0) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        server = build_server(lambda: DocragClient("http://testserver", http=client))
        shown = text_of(await server.call_tool("ask", {"question": QUESTION}))
        (line,) = [each for each in shown.splitlines() if "calculation: {" in each]
        source = ask_about_sales(client)["sources"][0]
        query = source["calculation"] if whole else json.loads(line.split("calculation: ", 1)[1])
        cited = {key: source[key] for key in ("source_number", "filename", "chunk_id")}
        arguments = {"answer": ANSWER, "sources": [{**cited, "calculation": query}]}
        checked = text_of(await server.call_tool("recheck_answer", arguments))
        assert "Still holds." in checked


@pytest.mark.asyncio
async def test_an_answer_shared_over_mcp_keeps_its_calculation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The figure stands in no row: without its calculation the share showed it beside
    rows that don't hold it."""

    pytest.importorskip("mcp")
    from cli.mcp_server import build_server
    from tests.test_mcp_server import text_of

    settings = {"answer_cache_size": 0, "shares_enabled": True}
    with asking(tmp_path, PlanningGenerator(), **settings) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        answered = ask_about_sales(client)
        server = build_server(
            lambda: DocragClient("http://testserver", http=client), allow_writes=True
        )
        made = text_of(await server.call_tool("create_share", {"trace_id": answered["trace_id"]}))
        share = client.get(f"/shares/{made.split()[2]}").json()
        (source,) = [each for each in share["conversation"][0]["sources"] if each["calculation"]]
        (sent,) = [each for each in answered["sources"] if each["calculation"]]
        assert source["calculation"] == sent["calculation"]
        # Read back as text, the figure is explained there too.
        worked_out = f"Calculated: {sent['calculation']['text']}"
        assert worked_out in text_of(
            await server.call_tool("read_share", {"share_id": made.split()[2]})
        )
        shown = DocragClient("http://testserver", http=client)
        assert main(["shares", "show", made.split()[2]], client=shown) == 0
        assert worked_out in capsys.readouterr().out
        # A saved ``ask --json`` shared from the command line keeps it as well.
        saved = tmp_path / "saved.json"
        saved.write_text(json.dumps(answered | {"question": QUESTION}))
        assert main(["shares", "create", str(saved), "--json"], client=shown) == 0
        again = client.get(f"/shares/{json.loads(capsys.readouterr().out)['id']}").json()
        kept = [each["calculation"] for each in again["conversation"][0]["sources"]]
        assert sent["calculation"] in kept


class _CutOff(PlanningGenerator):
    """Stops at the token limit before the figure, then writes the rest."""

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        if self.prompts:
            yield " 1,300 [1]."
            reset_finish_reason("stop")
            return
        self.prompts.append(messages[-1]["content"])
        yield "The total of Q1 for the North region is"
        reset_finish_reason("length")


def test_a_calculated_answer_that_is_continued_keeps_its_calculation(tmp_path: Path) -> None:
    def done_of(text: str) -> dict[str, Any]:
        events = [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]
        (done,) = [event for event in events if event["type"] == "done"]
        return dict(done)

    with asking(tmp_path, _CutOff(), answer_cache_size=0, auto_continue_max=0) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        first = done_of(client.post("/questions/stream", json={"question": QUESTION}).text)
        assert first["truncated"]
        done = done_of(
            client.post("/questions/continue", json={"trace_id": first["trace_id"]}).text
        )
        assert "1,300" in done["answer"] and not done["truncated"]
        assert any(each["calculation"] for each in done["sources"])
        assert not done["unsupported_numbers"], done["unsupported_numbers"]
        # Shared, rated or continued again: from the new trace.
        trace = client.get(f"/traces/{done['trace_id']}").json()
        assert any(each["calculation"] for each in trace["candidates"])


@pytest.mark.parametrize(
    ("answer", "unsupported"),
    [
        # As gpt-4o-mini words it (found live).
        (
            "Altogether that comes to 1,300, as calculated from every row of the sheet "
            '"sales.csv" [1].',
            0,
        ),
        ("The total of Q1 for the North region is 1,300 [1].", 0),
        ("Reindeer graze quietly beside frozen Arctic rivers [1].", 1),
    ],
)
def test_a_claim_resting_on_the_calculation_is_supported(
    tmp_path: Path, answer: str, unsupported: int
) -> None:
    """The check read the passage's rows alone, so a right answer that said where its
    figure came from was marked as resting on nothing."""

    with asking(tmp_path, PlanningGenerator(answer=answer), citation_retry_enabled=False) as made:
        assert upload_and_wait(made, "sales.csv", SALES)["state"] == "done"
        assert ask_about_sales(made)["unsupported_claims"] == unsupported

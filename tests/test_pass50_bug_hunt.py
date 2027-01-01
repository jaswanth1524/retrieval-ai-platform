"""A bug hunt over the whole codebase after pass 49."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import time
import unicodedata
import zipfile
from collections.abc import Iterator, Sequence
from email.message import EmailMessage
from pathlib import Path
from typing import Any, cast

import docx
import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.util import Inches
from qdrant_client import QdrantClient

from api.calculation import TableFilter, TableQuery
from api.continuation import continue_text, put_marker_back
from api.dependencies import clear_dependency_caches, get_generator
from api.documents import DocumentParseError, chunking_fingerprint, parse_document_bytes
from api.glossary import clean_entries, expand_terms
from api.llm import LiteLLMGenerator, redact_url, reset_finish_reason
from api.migrate import extra_lines, read_manifest
from api.named_rows import _names, asks_for_column, named_rows
from api.parsers import attachments
from api.parsers import pdf as pdf_parser
from api.parsers.common import collect_parse_warnings
from api.prompting import ChatMessage
from api.question_calculations import plan_calculation
from api.reranking import RerankedChunk
from api.restore import restore_backup
from api.schemas import DocumentJobAcceptedResponse
from api.settings import AppSettings
from api.table_query import SheetColumns, TableQueryError, calculate
from api.watch import PathFilter
from api.whole_text import loads_whole
from cli.__main__ import cmd_glossary, main
from cli.client import DocragClient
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
from tests.helpers.s3 import Bucket, bucket_source
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait
from tests.samples import odf_bytes

HALF = "\ud83d"  # half an emoji: what a cut by length leaves


def _zip(**members: str) -> io.BytesIO:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        for name, text in members.items():
            archive.writestr(name.replace("__", "."), text)
    packed.seek(0)
    return packed


def test_half_an_emoji_in_a_backup_fails_neither_the_restore_nor_its_answer() -> None:
    documents = [
        {"filename": f"n{HALF}.md", "original": "originals/x"},
        {"filename": f"gone{HALF}.exe"},
        {"filename": "ok.md", "original": "originals/ok.md", "tags": [f"t{HALF}"]},
    ]
    upload = _zip(
        manifest__json=json.dumps({"manifest_version": 1, "documents": documents}),
        **{"originals/ok.md": "# hi\n\nthere"},
    )
    tags: list[tuple[str, ...]] = []

    def enqueue(name: str, _content: bytes, _at: object, given: tuple[str, ...], *_: object):  # type: ignore[no-untyped-def]
        tags.append(given)
        return DocumentJobAcceptedResponse(job_id="1", filename=name, state="queued")

    outcome = restore_backup(
        upload,
        existing_filenames=set(),
        max_original_bytes=1000,
        has_room=lambda _size: True,
        enqueue=enqueue,
        feedback_store=None,
    )
    assert tags == [("t\ufffd",)]
    assert outcome.missing_originals == ["n\ufffd.md"]
    assert outcome.rejected == ["gone\ufffd.exe"]


def test_half_an_emoji_in_a_migration_bundle() -> None:
    manifest = {"migrate_version": 1, "workspaces": [{"name": HALF}]}
    bundle = zipfile.ZipFile(
        _zip(manifest__json=json.dumps(manifest), shares__jsonl=json.dumps({"title": HALF}))
    )
    assert read_manifest(bundle)["workspaces"] == [{"name": "\ufffd"}]
    assert list(extra_lines(bundle, "shares.jsonl")) == [{"title": "\ufffd"}]


@pytest.mark.parametrize("text", ["😀 é", "\\ud83d", 'a"\\', "\u2028"])
def test_whole_text_is_read_as_it_is(text: str) -> None:
    for ascii_only in (True, False):
        raw = json.dumps({"t": text}, ensure_ascii=ascii_only)
        assert loads_whole(raw) == loads_whole(raw.encode()) == {"t": text}


@pytest.mark.parametrize(
    ("sent", "read"),
    [
        (["Yes \ud83d", "\ude00 [1]"], "Yes 😀 [1]"),  # cut between two chunks
        (["Yes \ud83d", "", "\ude00"], "Yes 😀"),
        (["Yes \ud83d", " no"], "Yes \ufffd no"),
        (["Yes \ud83d"], "Yes \ufffd"),
        (["\ude00 😀"], "\ufffd 😀"),
    ],
)
def test_half_an_emoji_in_a_models_reply(sent: list[str], read: str) -> None:
    """It failed the whole answer (a 500), or put an error after a finished one."""

    def client(**kwargs: object) -> object:
        if kwargs.get("stream"):
            return iter([{"choices": [{"delta": {"content": text}}]} for text in sent])
        return {"choices": [{"message": {"content": "".join(sent)}}]}

    settings = make_test_settings(llm_provider="openai", openai_api_key="k")
    generator = LiteLLMGenerator(settings, client)
    messages = [{"role": "user", "content": "q"}]
    streamed = list(generator.stream(messages, settings))  # type: ignore[arg-type]
    assert "".join(streamed) == read
    for part in streamed:
        part.encode()
    assert generator.complete(messages, settings) == read  # type: ignore[arg-type]


def test_a_word_file_that_trips_the_reader_is_the_documents_fault() -> None:
    """Without a parser process (PARSE_TIMEOUT_SECONDS=0) it read as an unexpected
    server error, which the folder watcher keeps retrying."""

    written = io.BytesIO()
    docx.Document().save(written)
    source = zipfile.ZipFile(written)
    members = {name: source.read(name) for name in source.namelist()}
    members["word/document.xml"] = b"<x>not a Word document</x>"
    damaged = io.BytesIO()
    with zipfile.ZipFile(damaged, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    with pytest.raises(DocumentParseError, match="may be damaged"):
        parse_document_bytes("a.docx", damaged.getvalue(), make_test_settings())


def test_one_unusable_name_does_not_stop_the_other_deletes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={})

    client = DocragClient("http://test", transport=httpx.MockTransport(answer))
    assert main(["delete", "bad\udcff.md", "good.md"], client=client) == 1
    assert asked == ["/documents/good.md"]
    assert "not valid UTF-8" in capsys.readouterr().err


def test_an_ipv6_address_keeps_its_brackets_without_the_password() -> None:
    assert redact_url("http://me:secret@[::1]:11434/v1") == "http://[::1]:11434/v1"
    assert redact_url("http://me:secret@host:1/x") == "http://host:1/x"


class _Says:
    """A model that always says ``reply``."""

    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(self, messages: object, settings: object) -> str:
        return self.reply

    def stream(self, messages: object, settings: object) -> Iterator[str]:
        yield self.reply


def test_half_an_emoji_written_as_an_escape_in_an_extraction_reply() -> None:
    """The reply is plain ASCII; reading it as JSON made the half, and every look at the
    finished job was a 500."""

    clear_dependency_caches()
    app = hermetic_app(make_settings(extraction_enabled=True), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: _Says('{"party": "Acme \\ud83d [1]"}')
    with TestClient(app) as client:
        assert upload_and_wait(client, "c.md", b"# Lease\n\nThe party is Acme.")["state"] == "done"
        started = client.post(
            "/extractions", json={"fields": [{"name": "party"}], "filenames": ["c.md"]}
        ).json()
        for _ in range(200):
            answered = client.get(f"/extractions/{started['extraction_id']}")
            assert answered.status_code == 200
            if answered.json()["state"] == "done":
                break
            time.sleep(0.05)
        (row,) = answered.json()["rows"]
        assert row["error"] is None
        assert row["values"][0]["value"] == "Acme \ufffd"
    clear_dependency_caches()


@pytest.mark.parametrize("field", ["column", "value", "group_by", "sheet"])
def test_half_an_emoji_written_as_an_escape_in_a_calculation(tmp_path: Path, field: str) -> None:
    plan = json.loads(json.dumps(PLAN))
    if field in ("column", "value"):
        plan["filters"][0].update({"test": "not_equals", field: "x\ud83d"})
    else:
        plan[field] = "x\ud83d"
    with asking(tmp_path, PlanningGenerator(plan), answer_cache_size=0) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        ask_about_sales(client)
        assert [e["type"] for e in stream_events(client) if e["type"] != "stage"][-1] == "done"


def test_an_object_whose_listed_size_is_not_a_number_is_still_read() -> None:
    """It ended the whole pass, for every object. The limit still holds while reading."""

    bucket = Bucket({"team/a.md": b"# A", "team/b.md": b"# B"})

    def odd(request: httpx.Request) -> httpx.Response:
        answered = bucket(request)
        content = answered.content.replace(b"<Size>3<", b"<Size>unknown<")
        return httpx.Response(answered.status_code, content=content)

    source = bucket_source(odd)  # type: ignore[arg-type]
    scan = source.scan(40, PathFilter((), ()), keep_paths=True)
    assert sorted(scan.files) == ["a.md", "b.md"] and not scan.incomplete
    assert source.read(scan.files["a.md"], 40) == b"# A"
    with pytest.raises(OSError, match="MAX_UPLOAD_BYTES"):
        source.read(scan.files["a.md"], 2)


@pytest.mark.asyncio
async def test_half_an_emoji_in_an_mcp_argument_is_an_error_the_agent_can_read() -> None:
    pytest.importorskip("mcp")
    from cli.mcp_server import build_server

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    server = build_server(
        lambda: DocragClient("http://test", transport=httpx.MockTransport(answer))
    )
    with pytest.raises(Exception, match="holds half a character"):
        await server.call_tool("search_passages", {"query": "soup \ud83d"})


def test_the_cli_says_a_saved_answer_holds_half_a_character(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps({"question": "q", "answer": "x \ud83d", "sources": []}))
    client = DocragClient(
        "http://test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))
    )
    assert main(["shares", "create", str(saved)], client=client) == 1
    assert "holds half a character" in capsys.readouterr().err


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


def test_a_key_that_is_not_ascii_is_not_called_half_a_character(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = DocragClient(
        "http://127.0.0.1",
        api_key="clé",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])),
    )
    assert main(["documents"], client=client) == 1
    said = capsys.readouterr().err
    assert "half a character" not in said and "é" in said or "xe9" in said


@pytest.mark.asyncio
async def test_a_key_that_is_not_ascii_over_mcp_is_not_called_half_a_character() -> None:
    pytest.importorskip("mcp")
    from cli.mcp_server import build_server

    def client() -> DocragClient:
        answer = httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
        return DocragClient("http://127.0.0.1", api_key="clé", transport=answer)

    with pytest.raises(Exception) as refused:  # noqa: PT011 - the text is what is checked
        await build_server(client).call_tool("search_passages", {"query": "soup"})
    assert "half a character" not in str(refused.value)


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


def test_a_new_key_is_printed_as_json_when_asked() -> None:
    out = io.StringIO()
    assert main(["new-key", "dana", "--read", "--allow", "legal", "--json"], out=out) == 0
    made = json.loads(out.getvalue())
    assert made["entry"] == {
        "name": "dana",
        "sha256": hashlib.sha256(made["key"].encode()).hexdigest(),
        "level": "read",
        "workspaces": ["legal"],
    }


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


@pytest.mark.parametrize(
    ("question", "operation", "column", "group_by", "asked"),
    [
        # Found live: llama3.1:8b took the largest single row of each region.
        ("Which region had the largest Q1 in total?", "max", "Q1", "Region", "sum"),
        ("Which region had the highest total Q1?", "max", "Q1", "Region", "sum"),
        ("Which region has the total Q1 that is lowest?", "min", "Q1", "Region", "sum"),
        # A largest row is what these ask for.
        ("What is the largest Q1 in each region?", "max", "Q1", "Region", "max"),
        ("What is the highest order total per region?", "max", "Order total", "Region", "max"),
        ("What is the largest Q1 in each region, and the total?", "max", "Q1", "Region", "max"),
        ("What is the largest Q1 in total?", "max", "Q1", None, "max"),
        ("Which region had the largest Q1 total on average?", "average", "Q1", "Region", "average"),
    ],
)
def test_the_group_with_the_largest_total_is_a_sum(
    question: str, operation: str, column: str, group_by: str | None, asked: str
) -> None:
    reply = json.dumps(
        {
            "calculate": True,
            "sheet": "S",
            "operation": operation,
            "column": column,
            "filters": [],
            "group_by": group_by,
        }
    )

    class Planner:
        def complete(self, messages: object, settings: object) -> str:
            return reply

    sheets = [SheetColumns("S", (("Region", ("North",)), (column, ("5",))), rows=9)]
    query = plan_calculation(question, "q.xlsx", sheets, cast(Any, Planner()), make_test_settings())
    assert query is not None
    assert (query.operation, query.column, query.group_by) == (asked, column, group_by)


_SALES = "Region,Sales\nNorth,5\nSouth,7\nEast,9\n"


@pytest.mark.parametrize(
    "ending",
    [
        "Average,7\n",
        "Total,21\nAverage,7\n",
        "Average,7\nTotal,21\n",
        "Maximum,9\nMinimum,5\nMean:,7.0\nCount,3\n",
        "Median,7\n",
    ],
)
def test_a_row_that_says_the_average_is_not_added_up(ending: str) -> None:
    settings = make_test_settings()
    content = (_SALES + ending).encode()
    total = calculate(TableQuery(operation="sum", column="Sales"), "s.csv", content, settings)
    assert (total.value, total.total_rows) == ("21", ending.count("\n"))
    count = calculate(TableQuery(operation="count", column=None), "s.csv", content, settings)
    assert count.value == "3"


def test_a_rounded_average_is_known_and_a_person_called_max_is_kept() -> None:
    settings = make_test_settings()
    query = TableQuery(operation="sum", column="Hours")
    rounded = b"Name,Hours\nAnna,5\nBen,7\nCleo,8\nAverage,6.67\n"
    assert calculate(query, "h.csv", rounded, settings).value == "20"
    people = b"Name,Hours\nAnna,5\nBen,7\nMax,4\n"
    assert calculate(query, "h.csv", people, settings).value == "16"


def test_a_number_is_not_named_by_a_longer_one() -> None:
    assert not _names("100", "what costs 100.50?")
    assert not _names("100", "what costs 1,100?")
    assert _names("100", "what costs 100, or 200?") and _names("100", "is it 100.")


def test_an_xml_file_of_one_element_is_read() -> None:
    sections = parse_document_bytes(
        "p.xml", b'<price currency="EUR">310.50</price>', make_test_settings()
    )
    assert "310.50" in sections[0].text


_MAIL = "Subject: Rates\nFrom: a@example.com\nMIME-Version: 1.0\n"


@pytest.mark.parametrize(
    ("raw", "said"),
    [
        (
            'Content-Type: text/csv; name="rates.csv"\n'
            'Content-Disposition: attachment; filename="rates.csv"\n\nItem,Price\nPump,40\n',
            "Item: Pump; Price: 40",
        ),
        ("Content-Type: message/rfc822\n\nSubject: Inner\n\nThe pump costs 40.\n", "pump costs 40"),
    ],
)
def test_an_email_that_is_only_its_attachment_is_read(raw: str, said: str) -> None:
    content = (_MAIL + raw).encode()
    on = make_test_settings(index_email_attachments=True)
    assert said in "\n".join(s.text for s in parse_document_bytes("m.eml", content, on))
    with collect_parse_warnings() as warnings:
        parse_document_bytes("m.eml", content, make_test_settings())
    assert "1 attachment(s) not indexed" in warnings[0]


def test_an_email_of_plain_text_has_no_attachment() -> None:
    with collect_parse_warnings() as warnings:
        parse_document_bytes("m.eml", (_MAIL + "\nHello.\n").encode(), make_test_settings())
    assert warnings == []


@pytest.mark.parametrize(
    ("rows", "total"),
    [
        ("Anna,5\nBen,7\nMax,7", "19"),  # a person, not the largest
        ("Anna,5\nBen,7\nMax,7\nTotal,19", "19"),  # the total counts Max in
        ("Anna,5\nBen,7\nMax,7\nTotal,12", "12"),  # and here it doesn't
        ("Anna,5\nBen,7\nMax,7\nMin,5", "12"),
        ("Anna,5\nBen,7\nCleo,9\nMax,4\nAverage,6.25\nTotal,25", "25"),  # both
        ("Anna,5\nBen,7\nCleo,9\nMax,4\nAverage,6.25", "25"),
        ("Excellent,12\nGood,14\nAverage,13", "39"),  # a rating
        ("Excellent,12\nGood,15\nFair,11\nAverage,12", "50"),  # near the average isn't it
        ("Excellent,12\nGood,15\nFair,9\nAverage,12\nTotal,48", "48"),
    ],
)
def test_a_value_that_looks_like_a_statistic_is_added_up(rows: str, total: str) -> None:
    content = f"Name,Hours\n{rows}\n".encode()
    query = TableQuery(operation="sum", column="Hours")
    assert calculate(query, "h.csv", content, make_test_settings()).value == total


def test_every_figure_of_a_statistic_row_has_to_be_right() -> None:
    content = b"Name,Hours,Pay\nAnna,5,10\nBen,7,20\nCleo,9,30\nAverage,7,900\n"
    query = TableQuery(operation="sum", column="Hours")
    assert calculate(query, "h.csv", content, make_test_settings()).value == "28"


def test_the_average_row_itself_can_be_asked_for() -> None:
    query = TableQuery("max", "Sales", filters=(TableFilter("Region", "equals", "Average"),))
    result = calculate(query, "s.csv", (_SALES + "Average,7\n").encode(), make_test_settings())
    assert result.value == "7"


def test_double_struck_rtf_text_is_left_out_too() -> None:
    content = rb"{\rtf1 Fee: \striked1 500\striked0  600 EUR\par}"
    sections = parse_document_bytes("a.rtf", content, make_test_settings())
    assert "500" not in sections[0].text and "600 EUR" in sections[0].text


def test_a_long_sheet_of_statistics_is_data_and_read_quickly() -> None:
    """A metrics export: every row is a "Max", a "Min"... Each was tried as the start of
    the table's ending, over every row above it."""

    labels = ("Max", "Min", "Average", "Count")
    lines = [f"{labels[index % 4]},{index * 7 % 101}" for index in range(4000)]
    content = ("Metric,Value\n" + "\n".join(lines) + "\n").encode()
    started = time.monotonic()
    result = calculate(TableQuery("count"), "m.csv", content, make_test_settings())
    assert result.value == "4,000"
    assert time.monotonic() - started < 5


def test_a_tiny_average_is_not_rounded_to_zero() -> None:
    rows = "".join(f"r{i},{1 if i == 500 else 0}\n" for i in range(1000))
    query = TableQuery(operation="average", column="Faults")
    assert (
        calculate(query, "f.csv", f"Part,Faults\n{rows}".encode(), make_test_settings()).value
        == "0.001"
    )


HEADED = {
    "no title": ([], []),
    "a title": ([["Sales 2026"]], []),
    "a title merged across": ([["Sales 2026"]], [(1, 1, 5)]),
    "a merged title and a blank row": ([["Sales 2026"], []], [(1, 1, 5)]),
    "two merged titles": ([["Sales 2026"], ["In thousands"]], [(1, 1, 5), (2, 1, 5)]),
}
SUBHEADS = [
    ["Region", "Q1", "", "Q2", ""],
    ["", "Plan", "Actual", "Plan", "Actual"],
]
FIGURES = [["North", 10, 12, 5, 6], ["South", 20, 21, 7, 8]]


def _headed_xlsx(rows: list[list[Any]], across: list[tuple[int, int, int]], top: int) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append([cell if cell != "" else None for cell in row])
    for row_number, first, last in across:
        sheet.merge_cells(
            start_row=row_number, end_row=row_number, start_column=first, end_column=last
        )
    if top:
        sheet.merge_cells(start_row=top, end_row=top + 1, start_column=1, end_column=1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _headed_ods(rows: list[list[Any]], across: list[tuple[int, int, int]], top: int) -> bytes:
    spans = {(row, first): last - first + 1 for row, first, last in across}
    body = ""
    for number, row in enumerate(rows, start=1):
        body += "<table:table-row>"
        covered = 0
        for column, cell in enumerate(row or [""], start=1):
            if covered:
                covered -= 1
                body += "<table:covered-table-cell/>"
                continue
            if top and (number, column) == (top + 1, 1):
                body += "<table:covered-table-cell/>"
                continue
            wide = spans.get((number, column), 1)
            covered = wide - 1 if len(row) > 1 else 0
            attributes = f' table:number-columns-spanned="{wide}"' if wide > 1 else ""
            if top and (number, column) == (top, 1):
                attributes += ' table:number-rows-spanned="2"'
            text = f"<text:p>{cell}</text:p>" if cell != "" else ""
            body += f"<table:table-cell{attributes}>{text}</table:table-cell>"
        body += "</table:table-row>"
    return odf_bytes("spreadsheet", f'<table:table table:name="Sheet">{body}</table:table>')


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
@pytest.mark.parametrize("above", list(HEADED))
def test_a_two_row_header_is_read_under_any_title(above: str, make: Any) -> None:
    """A title merged across the table went into every column's name, and the "Plan" and
    "Actual" under a merged "Q1" were lost below any title."""

    titles, across = HEADED[above]
    top = len(titles) + 1
    rows = [*titles, *SUBHEADS, *FIGURES]
    content = make(rows, [*across, (top, 2, 3), (top, 4, 5)], top)
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, content)
    assert sections[-1].text == (
        "Region: North; Q1 Plan: 10; Q1 Actual: 12; Q2 Plan: 5; Q2 Actual: 6\n"
        "Region: South; Q1 Plan: 20; Q1 Actual: 21; Q2 Plan: 7; Q2 Actual: 8"
    )
    assert f"Rows {top + 2}-{top + 3}" in sections[-1].section
    assert ("Sales 2026" in sections[-1].section) is bool(titles)
    query = TableQuery(operation="sum", column="Q1 Actual")
    assert calculate(query, name, content, make_test_settings()).value == "33"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_merged_title_is_not_part_of_a_plain_header(make: Any) -> None:
    rows = [["Sales 2026"], ["Region", "Plan", "Actual"], ["North", 10, 12], ["South", 20, 21]]
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, make(rows, [(1, 1, 3)], 0))
    assert sections[-1].text.splitlines()[0] == "Region: North; Plan: 10; Actual: 12"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_wide_merge_in_a_data_row_keeps_its_value_once(make: Any) -> None:
    rows = [["Region", "Plan", "Actual"], ["North", 10, 12], ["Closed", "", ""], ["South", 20, 21]]
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    sections = parse_document_bytes(name, make(rows, [(3, 1, 3)], 0))
    assert sections[-1].text.splitlines()[1] == "Region: Closed"


def _word_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    document = docx.Document()
    table = document.add_table(len(rows), len(rows[-1]))
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            table.cell(r, c).text = cell
    for top, left, bottom, right in merges:
        table.cell(top, left).merge(table.cell(bottom, right))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _slide_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    shape = slide.shapes.add_table(len(rows), len(rows[-1]), 0, 0, Inches(5), Inches(3))
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            shape.table.cell(r, c).text = cell
    for top, left, bottom, right in merges:
        shape.table.cell(top, left).merge(shape.table.cell(bottom, right))
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _html_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    start = {(top, left): (bottom, right) for top, left, bottom, right in merges}
    hidden = {
        (r, c)
        for top, left, bottom, right in merges
        for r in range(top, bottom + 1)
        for c in range(left, right + 1)
    } - set(start)
    body = ""
    for r, row in enumerate(rows):
        body += "<tr>"
        for c, cell in enumerate(row):
            if (r, c) in hidden:
                continue
            bottom, right = start.get((r, c), (r, c))
            tag = "td" if r >= len(rows) - 2 else "th"
            spans = f' rowspan="{bottom - r + 1}" colspan="{right - c + 1}"'
            body += f"<{tag}{spans}>{cell}</{tag}>"
        body += "</tr>"
    return f"<html><body><h1>Report</h1><table>{body}</table></body></html>".encode()


def _odt_table(rows: list[list[str]], merges: list[tuple[int, int, int, int]]) -> bytes:
    start = {(top, left): (bottom, right) for top, left, bottom, right in merges}
    body = ""
    for r, row in enumerate(rows):
        body += "<table:table-row>"
        for c, cell in enumerate(row):
            if any(
                t <= r <= b and left <= c <= right and (r, c) != (t, left)
                for t, left, b, right in merges
            ):
                body += "<table:covered-table-cell/>"
                continue
            bottom, right = start.get((r, c), (r, c))
            body += (
                f'<table:table-cell table:number-rows-spanned="{bottom - r + 1}"'
                f' table:number-columns-spanned="{right - c + 1}">'
                f"<text:p>{cell}</text:p></table:table-cell>"
            )
        body += "</table:table-row>"
    return odf_bytes("text", f'<table:table table:name="T">{body}</table:table>')


TABLES = {
    "t.docx": _word_table,
    "t.pptx": _slide_table,
    "t.html": _html_table,
    "t.odt": _odt_table,
}


@pytest.mark.parametrize("name", list(TABLES))
@pytest.mark.parametrize("titled", [True, False])
def test_a_document_table_reads_its_merged_title_and_two_row_header(
    name: str, titled: bool
) -> None:
    """ "Q1: 10; Q1: 12" said neither which was planned nor which was actual, and a title
    merged across the table named every column."""

    rows = [
        ["Sales 2026", "", "", "", ""],
        ["Region", "Q1", "", "Q2", ""],
        ["", "Plan", "Actual", "Plan", "Actual"],
        ["North", "10", "12", "5", "6"],
        ["South", "20", "21", "7", "8"],
    ][0 if titled else 1 :]
    top = 1 if titled else 0
    merges = [(top, 1, top, 2), (top, 3, top, 4), (top, 0, top + 1, 0)]
    content = TABLES[name](rows, [*merges, (0, 0, 0, 4)] if titled else merges)
    text = "\n".join(section.text for section in parse_document_bytes(name, content))
    assert "Region: North; Q1 Plan: 10; Q1 Actual: 12; Q2 Plan: 5; Q2 Actual: 6" in text
    assert "Region: South; Q1 Plan: 20; Q1 Actual: 21; Q2 Plan: 7; Q2 Actual: 8" in text
    assert text.count("Sales 2026") == (1 if titled else 0)
    assert "Region: Region" not in text


@pytest.mark.parametrize("name", list(TABLES))
def test_a_card_under_a_merged_title_has_no_header(name: str) -> None:
    rows = [["Contact", ""], ["Email", "a@b.example"], ["Phone", "555"], ["Town", "Ely"]]
    content = TABLES[name](rows, [(0, 0, 0, 1)])
    if name == "t.html":  # as pages write them: only the title is a header
        content = content.replace(b'<th rowspan="1" colspan="1">', b"<td>")
    text = "\n".join(section.text for section in parse_document_bytes(name, content))
    assert "Email: Phone" not in text and "a@b.example: " not in text


def test_the_first_row_under_merged_headings_is_data_unless_marked_a_header() -> None:
    rows = [
        ["Name", "", "Address", ""],
        ["Ada", "Lovelace", "Mill Lane", "Ely"],
        ["Alan", "Turing", "High Street", "York"],
        ["Mary", "Shelley", "Park Road", "Bath"],
    ]
    merges = [(0, 0, 0, 1), (0, 2, 0, 3)]
    for name, make in (("t.docx", _word_table), ("t.pptx", _slide_table), ("t.odt", _odt_table)):
        text = parse_document_bytes(name, make(rows, merges))[-1].text
        assert "Name: Ada; Name: Lovelace; Address: Mill Lane; Address: Ely" in text
    marked = [rows[0], ["First", "Last", "Street", "Town"], *rows[2:]]
    text = parse_document_bytes("t.html", _html_table(marked, merges))[-1].text
    assert "Name First: Alan; Name Last: Turing; Address Street: High Street" in text


@pytest.mark.parametrize(
    "table",
    [
        "<tr><th>Hotline</th><th>555 0100</th></tr>",
        "<tr><th></th><th></th></tr><tr><td>Hotline</td><td>555 0100</td></tr>",
    ],
)
def test_an_html_table_of_one_row_keeps_its_text(table: str) -> None:
    page = f"<html><body><h1>Help</h1><p>Call us.</p><table>{table}</table></body></html>"
    text = "\n".join(section.text for section in parse_document_bytes("h.html", page.encode()))
    assert "Hotline; 555 0100" in text


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_the_first_row_of_a_sheet_under_merged_headings_is_data(make: Any) -> None:
    """Ada was made part of the column names ("Name Ada: Alan"), and a count was one
    short; so was the first line of a card."""

    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    people = [
        ["Name", "", "Address", ""],
        ["Ada", "Lovelace", "Mill Lane", "Ely"],
        ["Alan", "Turing", "High Street", "York"],
        ["Mary", "Shelley", "Park Road", "Bath"],
    ]
    content = make(people, [(1, 1, 2), (1, 3, 4)], 0)
    first = parse_document_bytes(name, content)[-1].text.splitlines()[0]
    assert first == "Name: Ada; Name: Lovelace; Address: Mill Lane; Address: Ely"
    count = calculate(TableQuery(operation="count"), name, content, make_test_settings())
    assert count.value == "3"
    card = [["Contact", ""], ["Email", "a@b.example"], ["Phone", "555"], ["Town", "Ely"]]
    text = parse_document_bytes(name, make(card, [(1, 1, 2)], 0))[-1].text
    assert text.splitlines()[0] == "Contact: Email; Contact: a@b.example"


@pytest.mark.parametrize("make", [_headed_xlsx, _headed_ods], ids=["xlsx", "ods"])
def test_a_two_row_header_without_a_first_heading_is_still_one(make: Any) -> None:
    name = "s.xlsx" if make is _headed_xlsx else "s.ods"
    below = ["Plan", "Actual", "Plan", "Actual"]
    corner = [["", "Q1", "", "Q2", ""], ["", *below], ["North", 1, 2, 3, 4], ["South", 5, 6, 7, 8]]
    text = parse_document_bytes(name, make(corner, [(1, 2, 3), (1, 4, 5)], 0))[-1].text
    assert "col1: North; Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4" in text
    figures = [["Q1", "", "Q2", ""], below, [1, 2, 3, 4], [5, 6, 7, 8]]
    text = parse_document_bytes(name, make(figures, [(1, 1, 2), (1, 3, 4)], 0))[-1].text
    assert text.splitlines()[0] == "Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4"


# --- A year as a column's name ----------------------------------------------------------


def _sheet(rows: list[list[Any]], merges: tuple[str, ...] = ()) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    for merge in merges:
        sheet.merge_cells(merge)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


YEAR_ROWS = [["North", 10, 20], ["South", 30, 40]]


@pytest.mark.parametrize("corner", ["Region", None])
def test_years_under_a_title_name_their_columns(corner: str | None) -> None:
    """ "Region | 2024 | 2025" under a title was read as data, for its numbers: every row
    said "Sales report: North; col2: 10", and no column was called 2025."""

    content = _sheet([["Sales report"], [corner, 2024, 2025], *YEAR_ROWS])
    text = "\n".join(section.text for section in parse_document_bytes("t.xlsx", content))
    assert f"{corner or 'col1'}: North; 2024: 10; 2025: 20" in text
    assert "Sales report:" not in text
    result = calculate(
        TableQuery(operation="sum", column="2025"), "t.xlsx", content, make_test_settings()
    )
    assert result.value == "60"


def test_years_under_merged_headings_name_their_columns() -> None:
    header = [["Region", "Sales", None], [None, 2024, 2025]]
    content = _sheet([*header, *YEAR_ROWS], ("A1:A2", "B1:C1"))
    text = "\n".join(section.text for section in parse_document_bytes("t.xlsx", content))
    assert "Region: North; Sales 2024: 10; Sales 2025: 20" in text
    word = _word_table(
        [["Region", "Sales", ""], ["", "2024", "2025"], ["North", "10", "20"], ["Ely", "3", "4"]],
        [(0, 0, 1, 0), (0, 1, 0, 2)],
    )
    text = "\n".join(section.text for section in parse_document_bytes("t.docx", word))
    assert "Region: North; Sales 2024: 10; Sales 2025: 20" in text or (
        "Region | Sales 2024 | Sales 2025" in text
    )


@pytest.mark.parametrize(
    "rows",
    [
        [["Company"], ["Founded", 1999], ["Staff", 40], ["Offices", 3]],
        [["People"], ["Ada", 1990, 2010], ["Bob", 1985, 2012]],
        [["Plots"], ["Ada", 2000, 2000], ["Bob", 1985, 12]],
    ],
    ids=["card", "rows of years", "the same number twice"],
)
def test_a_year_among_the_data_stays_data(rows: list[list[Any]]) -> None:
    """The first row holding a year isn't taken for the header and lost as a row."""

    text = "\n".join(s.text for s in parse_document_bytes("t.xlsx", _sheet(rows)))
    assert f"{rows[0][0]}: {rows[1][0]}; col2: {rows[1][1]}" in text


# --- A PDF table's title and two-row header, one line per row (PDF_TABLE_ROWS) ----------


def test_a_pdf_table_as_rows_reads_its_title_and_two_row_header() -> None:
    """Each row said "Sales 2026: North; col2: 1", and "Plan" and "Actual" were a row."""

    block = pdf_parser._table_to_markdown(
        [
            ["Sales 2026", None, None, None, None],
            ["Region", "Q1", None, "Q2", None],
            [None, "Plan", "Actual", "Plan", "Actual"],
            ["North", "1", "2", "3", "4"],
            ["South", "5", "6", "7", "8"],
        ]
    )
    assert pdf_parser.table_block(block, rows=True).splitlines() == [
        "| Sales 2026 |",
        "| Region: North; Q1 Plan: 1; Q1 Actual: 2; Q2 Plan: 3; Q2 Actual: 4 |",
        "| Region: South; Q1 Plan: 5; Q1 Actual: 6; Q2 Plan: 7; Q2 Actual: 8 |",
    ]


def test_a_blank_heading_in_a_pdf_table_stays_one() -> None:
    """What a PDF merges isn't known: a blank after a heading alone changes nothing."""

    block = pdf_parser._table_to_markdown(
        [["Name", "", "Age"], ["Ada", "Lovelace", "36"], ["Alan", "Turing", "41"]]
    )
    assert pdf_parser.table_block(block, rows=True).splitlines() == [
        "| Name: Ada; col2: Lovelace; Age: 36 |",
        "| Name: Alan; col2: Turing; Age: 41 |",
    ]


def test_only_files_that_can_hold_a_pdf_are_reindexed_for_it() -> None:
    """With PDF_TABLE_ROWS on, every other file's fingerprint is what it was."""

    off = make_test_settings(index_email_attachments=True)
    on = make_test_settings(index_email_attachments=True, pdf_table_rows=True)
    prints = {name: chunking_fingerprint(on, name) for name in ("a.pdf", "a.eml", "a.md", "b.md")}
    assert prints["a.md"] == prints["b.md"] == chunking_fingerprint(on, "")
    assert prints["a.pdf"] != prints["a.md"]
    for name, found in prints.items():
        assert found != chunking_fingerprint(off, name)


# --- "65,829" in a file separated by semicolons -----------------------------------------


def test_a_thousands_comma_between_semicolons_is_not_a_decimal() -> None:
    """The semicolons alone made 65,829 and 41,318 add up to 107.147, "exact"."""

    query, settings = TableQuery(operation="sum", column="Cost"), make_test_settings()
    with pytest.raises(TableQueryError, match="1,234"):
        calculate(query, "t.csv", b"Name;Cost\nA;65,829\nB;41,318\nC;512\n", settings)
    # What the column itself, or another one, says is still taken.
    for content, total in (
        (b"Name;Cost\nA;65,829\nB;1,5\n", "67.329"),
        (b"Name;Cost;Rate\nA;65,829;0,5\nB;41,318;0,25\n", "107.147"),
        (b"Name;Cost;Rate\nA;65,829;0.5\nB;41,318;0.25\n", "107,147"),
        (b"Name;Cost\nA;65.829\nB;41.318\n", "107,147"),
    ):
        assert calculate(query, "t.csv", content, settings).value == total


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("t.tsv", "Item\tAmount\tUnits\nA\t1.234\t1\nB\tn/a\t2\nC\t2.345\t3\n"),
        ("t.csv", "Item;Amount;Units\nA;65,829;1\nB;n/a;2\nC;12,345;3\n"),
    ],
)
def test_a_condition_on_words_needs_no_way_of_writing_numbers(filename: str, content: str) -> None:
    query = TableQuery("sum", "Units", None, (TableFilter("Amount", "not_equals", "n/a"),), None)
    assert calculate(query, filename, content.encode(), make_test_settings()).value == "4"


@pytest.mark.parametrize("change", ["moveFrom", "del"])
def test_a_clause_moved_or_deleted_under_track_changes_takes_no_number(change: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    document = docx.Document()
    for text in ("Rent is paid monthly.", "Pets are allowed.", "Notice is six months."):
        document.add_paragraph(text, style="List Number")
    moved = document.paragraphs[1]
    mark, removed = OxmlElement("w:rPr"), OxmlElement(f"w:{change}")
    mark.append(OxmlElement(f"w:{change}"))
    moved._p.get_or_add_pPr().append(mark)
    run = moved._p.find(qn("w:r"))
    moved._p.remove(run)
    removed.append(run)
    moved._p.append(removed)
    content = io.BytesIO()
    document.save(content)
    (section,) = parse_document_bytes("a.docx", content.getvalue(), make_test_settings())
    assert section.text == "1. Rent is paid monthly.\n\n2. Notice is six months."


@pytest.mark.parametrize(
    ("name", "content_type", "label"),
    [
        ("Invoice No. 8841", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
        ("invoice", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
        ("order", "xml", ".xml"),
    ],
)
def test_an_attachment_without_a_suffix_is_read_by_its_type(
    monkeypatch: pytest.MonkeyPatch, name: str, content_type: str, label: str
) -> None:
    # As in the Docker image, which has no list of file types of the system's.
    known = attachments.mimetypes.MimeTypes()
    monkeypatch.setattr(attachments.mimetypes, "guess_extension", known.guess_extension)
    if label == ".xlsx":
        book, file = openpyxl.Workbook(), io.BytesIO()
        for row in (["Item", "Amount"], ["Valve", 412]):
            book.worksheets[0].append(row)
        book.save(file)
        content = file.getvalue()
    else:
        content = b"<order><item>Valve</item><amount>412</amount></order>"
    message = EmailMessage()
    message["Subject"] = "Boiler"
    message.set_content("See attached.")
    message.add_attachment(content, maintype="application", subtype=content_type, filename=name)
    settings = make_test_settings(index_email_attachments=True)
    with collect_parse_warnings() as warnings:
        sections = parse_document_bytes("m.eml", message.as_bytes(), settings)
    assert not warnings
    read = [each for each in sections if each.section.startswith(f"{name}{label} › ")]
    assert read and "412" in read[0].text


@pytest.mark.parametrize(("file", "asked"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_an_accent_written_as_a_character_of_its_own_is_the_same_letter(
    file: Any, asked: Any
) -> None:
    # "é" is one character, or "e" and an accent: they look the same, and matched nothing.
    def there(text: str) -> str:
        return unicodedata.normalize(file, text)

    def here(text: str) -> str:
        return unicodedata.normalize(asked, text)

    rows = there("Catégorie,Montant\nEntrée,10\nEntrée,20\nPlat,5\n").encode()
    where = (TableFilter(here("Catégorie"), "equals", here("Entrée")),)
    query = TableQuery("sum", "Montant", None, where)
    assert calculate(query, "a.csv", rows, make_test_settings()).value == "30"
    rows_of = ("Entrée", "Tarte", "Glacé")
    text = "\n".join(there(f"Plat: {name}; Prix: 4") for name in rows_of)
    chunk = RerankedChunk("p", "a.csv", 1, "Rows", "c", text, 1.0, 1.0)
    assert [row for _, row in named_rows(here("Prix de Entrée ?"), [chunk])] == [
        there("Plat: Entrée; Prix: 4")
    ]
    plates = "\n".join(there(f"Numéro: P-{n}; Âge: {n}; Prix: 4") for n in (101, 102, 103))
    chunk = RerankedChunk("p", "a.csv", 1, "Rows", "c", plates, 1.0, 1.0)
    named = named_rows(here("Quel âge a P-102 ?"), [chunk])
    assert len(named) == 1 and asks_for_column(here("Quel âge a P-102 ?"), named)
    entries = clean_entries([(there("Congés"), "annual leave")])
    question = here("How many congés do I get?")
    assert expand_terms(question, entries).reworded == "How many annual leave do I get?"
    # A question that uses no term stays as it was typed.
    assert expand_terms(here("Où est le café ?"), entries).question == here("Où est le café ?")


def test_rtf_leaves_out_what_track_changes_deleted_and_hidden_text() -> None:
    # "500600 EUR": the old fee, deleted, beside the new one.
    text = (
        rb"{\rtf1\ansi The fee is {\deleted\revauthdel1 500}{\revised\revauth1 600} EUR"
        rb"\deleted , or less\deleted0 .{\v Margin 40%}\v  Draft\v0  Net.\par}"
    )
    assert parse_document_bytes("a.rtf", text, make_test_settings())[0].text == (
        "The fee is 600 EUR. Net."
    )
    kept = parse_document_bytes("a.rtf", text, make_test_settings(index_hidden_content=True))
    assert "Margin 40%" in kept[0].text and "500" not in kept[0].text


def test_the_cli_changes_a_term_however_its_accents_are_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Added beside the entry it was to change, it was refused as "listed twice".
    term = unicodedata.normalize("NFC", "Congés")
    saved: list[Any] = []

    class Client:
        workspace = None

        def glossary(self, name: str) -> list[dict[str, str]]:
            return [{"term": term, "meaning": "leave"}]

        def set_glossary(self, name: str, entries: list[dict[str, str]]) -> dict[str, Any]:
            saved.append(entries)
            return {"entries": entries, "kept": True}

    pair = f"{unicodedata.normalize('NFD', term)}=annual leave"
    args = argparse.Namespace(name=None, action="set", values=[pair], replace=False, json=False)
    assert cmd_glossary(Client(), args, io.StringIO()) == 0  # type: ignore[arg-type]
    assert [entry["meaning"] for entry in saved[0]] == ["annual leave"]

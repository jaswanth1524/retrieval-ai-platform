"""A bug hunt over the whole codebase after pass 49."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.llm import LiteLLMGenerator, redact_url
from api.migrate import extra_lines, read_manifest
from api.restore import restore_backup
from api.schemas import DocumentJobAcceptedResponse
from api.watch import PathFilter
from api.whole_text import loads_whole
from cli.__main__ import main
from cli.client import DocragClient
from tests.factories import make_test_settings
from tests.helpers.calculations import (
    PLAN,
    SALES,
    PlanningGenerator,
    ask_about_sales,
    asking,
    stream_events,
)
from tests.helpers.s3 import Bucket, bucket_source
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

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


# --- A year as a column's name ----------------------------------------------------------


# --- A PDF table's title and two-row header, one line per row (PDF_TABLE_ROWS) ----------


# --- "65,829" in a file separated by semicolons -----------------------------------------

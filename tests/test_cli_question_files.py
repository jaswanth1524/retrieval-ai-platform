"""``docrag ask --questions``: batches cut short, and answers compared with an earlier run."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

import cli.question_commands as question_commands
from cli.client import DocragClient, StreamResult
from tests.helpers.cli import run_cli, scripted_client


def _answer(question: str, **fields: Any) -> dict[str, Any]:
    source = {"source_number": 1, "filename": "a.md", "page": 1, "section": "S", "chunk_id": "c"}
    answer = {"answer": f"About {question} [1].", "answer_status": "answered", "sources": [source]}
    return {"question": question, "answer": {**answer, **fields}, "error": None}


def _questions(tmp_path: Path, count: int) -> str:
    path = tmp_path / "questions.txt"
    path.write_text("".join(f"q{n}?\n" for n in range(1, count + 1)), encoding="utf-8")
    return str(path)


def test_a_batch_turned_away_is_tried_again(tmp_path: Path) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        if posts == 2:
            return httpx.Response(429, json={"detail": "busy"}, headers={"Retry-After": "23"})
        asked = json.loads(request.content)["questions"]
        return httpx.Response(200, json={"answers": [_answer(q) for q in asked]})

    code, out = run_cli(
        scripted_client(handler), "ask", "--questions", _questions(tmp_path, 25), "--json"
    )
    assert code == 0 and posts == 3
    assert [item["question"] for item in json.loads(out)] == [f"q{n}?" for n in range(1, 26)]


def test_a_later_batch_that_fails_keeps_the_answers_so_far(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        if posts == 2:
            return httpx.Response(500, json={"detail": "it broke"})
        asked = json.loads(request.content)["questions"]
        return httpx.Response(200, json={"answers": [_answer(q) for q in asked]})

    code, out = run_cli(
        scripted_client(handler), "ask", "--questions", _questions(tmp_path, 45), "--json"
    )
    answers = json.loads(out)
    assert code == 1 and posts == 2  # the third part isn't sent after a failure
    assert len(answers) == 45 and all(item["answer"] for item in answers[:20])
    assert all(item["error"] == "not asked (it broke)" for item in answers[20:])
    assert "it broke" in capsys.readouterr().err


def test_a_first_batch_that_fails_is_the_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = scripted_client(lambda _: httpx.Response(401, json={"detail": "wrong key"}))
    code, out = run_cli(client, "ask", "--questions", _questions(tmp_path, 25), "--json")
    assert (code, out) == (1, "") and "error (401): wrong key" in capsys.readouterr().err


class _BatchServer:
    """``POST /questions/batch/jobs`` and its polls, which answer from ``polls``: a status
    code, or how many of the batch's questions are answered (all of them: done)."""

    def __init__(self, polls: list[int], starts: list[int] | None = None) -> None:
        self.polls = polls
        self.starts = starts or []
        self.batches: list[list[str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"features": ["batch_jobs"]})
        if request.method == "POST":
            status = self.starts.pop(0) if self.starts else 202
            if status != 202:
                return httpx.Response(status, json={"detail": "refused"})
            self.batches.append(json.loads(request.content)["questions"])
            return httpx.Response(202, json={"batch_id": f"b{len(self.batches)}"})
        poll = self.polls.pop(0) if self.polls else 20
        if poll >= 400:
            return httpx.Response(poll, json={"detail": "bad gateway"})
        asked = self.batches[-1] if self.batches else ["q1?"]
        done = asked[:poll]
        return httpx.Response(
            200,
            json={
                "state": "done" if len(done) == len(asked) else "running",
                "done": len(done),
                "total": len(asked),
                "answers": [_answer(q) for q in done],
            },
        )


@pytest.fixture
def no_poll_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(question_commands, "BATCH_POLL_SECONDS", 0.0)


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_survives_a_dropped_poll(tmp_path: Path) -> None:
    client = scripted_client(_BatchServer([1, 502, 502, 20]))
    argv = ["ask", "--questions", _questions(tmp_path, 3), "--background", "--json"]
    code, out = run_cli(client, *argv)
    assert code == 0 and len(json.loads(out)) == 3


@pytest.mark.usefixtures("no_poll_wait")
def test_reading_a_batch_again_survives_a_dropped_poll() -> None:
    # The read after the last poll was a second, unprotected one.
    code, out = run_cli(scripted_client(_BatchServer([20, 502])), "ask", "--batch", "b1", "--json")
    assert code == 0 and len(json.loads(out)) == 1


@pytest.mark.usefixtures("no_poll_wait")
def test_a_batch_the_server_lost_part_way_keeps_what_was_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    batches = _BatchServer([1, 404])  # a restart: background batches aren't stored
    batches.batches.append(["q1?", "q2?"])
    code, out = run_cli(scripted_client(batches), "ask", "--batch", "b1", "--json")
    first, second = json.loads(out)
    assert code == 1 and first["answer"] and second["error"].startswith("not read (")
    # Reading it again would find nothing: not suggested.
    said = capsys.readouterr().err
    assert "error (404)" in said and "docrag ask --batch" not in said


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_that_cant_be_read_says_how_to_read_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batches = _BatchServer([20, 2, 502, 502, 502])
    argv = ["ask", "--questions", _questions(tmp_path, 45), "--background", "--json", "--quiet"]
    code, out = run_cli(scripted_client(batches), *argv)
    answers = json.loads(out)
    assert code == 1 and len(batches.batches) == 2
    assert all(item["answer"] for item in answers[:22])  # the 2 read before it dropped too
    # Asked, and going on on the server: not "not asked".
    assert all(item["error"].startswith("not read (") for item in answers[22:40])
    assert [item["error"] for item in answers[40:]] == ["not asked (batch b2 couldn't be read)"] * 5
    assert "docrag ask --batch b2" in capsys.readouterr().err


@pytest.mark.usefixtures("no_poll_wait")
def test_a_background_batch_refused_keeps_the_answers_so_far(tmp_path: Path) -> None:
    batches = _BatchServer([], starts=[202, 409])
    argv = ["ask", "--questions", _questions(tmp_path, 25), "--background", "--json"]
    code, out = run_cli(scripted_client(batches), *argv)
    answers = json.loads(out)
    assert code == 1 and all(item["answer"] for item in answers[:20])
    assert [item["error"] for item in answers[20:]] == ["not asked (refused)"] * 5


def test_ctrl_c_ends_a_batch_with_130_though_its_cancel_fails(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"features": ["batch_jobs"]})
        if request.url.path.endswith("/jobs"):
            return httpx.Response(202, json={"batch_id": "b1"})
        if request.url.path.endswith("/cancel"):
            raise httpx.ConnectError("refused")
        raise KeyboardInterrupt

    argv = ["ask", "--questions", _questions(tmp_path, 1), "--background"]
    assert run_cli(scripted_client(handler), *argv)[0] == 130


def _answering(*answers: dict[str, Any]) -> DocragClient:
    return scripted_client(lambda _: httpx.Response(200, json={"answers": list(answers)}))


def test_a_question_file_is_written_as_markdown(tmp_path: Path) -> None:
    failed = {"question": "q3?", "answer": None, "error": "the model failed"}
    client = _answering(_answer("q1?"), _answer("q2?", truncated=True), failed)
    argv = ["ask", "--questions", _questions(tmp_path, 3), "--format", "markdown"]
    code, out = run_cli(client, *argv)
    assert code == 1  # q3 failed
    lines = out.splitlines()
    assert "## 1. q1?" in lines and "## 2. q2?" in lines and "## 3. q3?" in lines
    # Footnotes belong to the whole document: each question's have labels of their own.
    assert "About q1? [^1-1]." in lines and "About q2? [^2-1]." in lines
    labels = [line.split("]:")[0] for line in lines if line.startswith("[^")]
    assert labels == ["[^1-1", "[^2-1"]
    assert "> the answer was cut off at the model's output limit" in lines
    assert "> error: the model failed" in lines


def test_a_question_file_says_how_each_answer_was_grounded(tmp_path: Path) -> None:
    client = _answering(
        _answer("q1?", answer_status="uncited", sources=[]),
        _answer("q2?", weak_matches=True),
        _answer("q3?", truncated=True),
        _answer("q4?"),
    )
    code, out = run_cli(client, "ask", "--questions", _questions(tmp_path, 4))
    assert code == 0
    first, second, third, fourth = out.strip().split("\n\n")
    assert "   (answered without citing its sources" in first
    assert "   (weak match: no passage matched" in second
    assert "   (the answer was cut off" in third
    assert "   (" not in fourth


def test_only_a_sources_number_becomes_a_footnote() -> None:
    source = {"source_number": 1, "filename": "a.md", "page": 1, "section": "Use"}
    answer = "Read `args[0]` first [1], as items[27] does [2]."
    text = question_commands.answer_markdown(
        StreamResult({"answer": answer, "sources": [source]}, [])
    )
    assert text.splitlines()[0] == "Read `args[0]` first [^1], as items[27] does [2]."


def _since(
    tmp_path: Path, before: list[dict[str, Any]], now: list[dict[str, Any]], *flags: str
) -> tuple[int, str]:
    saved = tmp_path / "last.json"
    saved.write_text(json.dumps(before), encoding="utf-8")
    argv = ["ask", "--questions", _questions(tmp_path, len(now)), "--since", str(saved), *flags]
    return run_cli(_answering(*now), *argv)


def _cited(chunk_id: str) -> list[dict[str, Any]]:
    return [{"source_number": 1, "filename": "a.md", "page": 1, "chunk_id": chunk_id}]


@pytest.mark.parametrize(
    ("before", "now", "why"),
    [
        ({"answer": "Alice approves [1]."}, {"answer": "Alice  approves [1, 2]."}, None),
        ({"answer": "Alice approves it."}, {"answer": "It is approved by Alice."}, None),
        ({"answer": "45 euros."}, {"answer": "60 euros."}, "other figures"),
        (
            {"answer": "Alice approves it.", "sources": _cited("old")},
            {"answer": "Bob approves it.", "sources": _cited("edited")},
            "from other or edited passages",
        ),
        ({}, {"answer": "Not covered.", "answer_status": "insufficient_context"}, "no longer"),
        ({"answer": "No.", "answer_status": "insufficient_context"}, {}, "answered now"),
        (
            {"answer": "No.", "answer_status": "insufficient_context"},
            {"answer": "Not in the documents.", "answer_status": "insufficient_context"},
            None,
        ),
    ],
)
def test_since_shows_an_answer_that_changed_but_not_one_only_reworded(
    tmp_path: Path, before: dict[str, Any], now: dict[str, Any], why: str | None
) -> None:
    code, out = _since(tmp_path, [_answer("q1?", **before)], [_answer("q1?", **now)])
    if why is None:
        assert (code, out) == (0, "0 changed, 1 the same, 0 not asked before, 0 failed\n")
    else:
        assert code == 4
        assert why in out and "before: " in out and "now: " in out


def test_since_with_json_keeps_every_new_answer_for_the_next_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = [_answer("q1?", answer="It is 7 [1]."), _answer("q2?")]
    code, out = _since(tmp_path, [_answer("q1?", answer="It is 5 [1].")], now, "--json")
    assert (code, json.loads(out)) == (4, now)
    notes = capsys.readouterr().err
    assert "before: It is 5 [1]." in notes and "1 changed, 0 the same, 1 not asked before" in notes


def test_since_calls_a_failed_question_a_failure_not_a_change(tmp_path: Path) -> None:
    failed = {"question": "q1?", "answer": None, "error": "the model failed"}
    code, out = _since(tmp_path, [_answer("q1?")], [failed])
    assert code == 1
    assert "error: the model failed" in out and "0 changed, 0 the same" in out


def test_since_refuses_a_file_it_cannot_compare_before_asking(tmp_path: Path) -> None:
    def never(_: httpx.Request) -> httpx.Response:
        raise AssertionError("asked")

    questions = _questions(tmp_path, 1)
    for text in ("not json", '{"answer": "x"}', "[1]"):
        saved = tmp_path / "bad.json"
        saved.write_text(text, encoding="utf-8")
        argv = ["ask", "--questions", questions, "--since", str(saved)]
        assert run_cli(scripted_client(never), *argv)[0] == 1
    assert run_cli(scripted_client(never), "ask", "one?", "--since", str(saved))[0] == 2

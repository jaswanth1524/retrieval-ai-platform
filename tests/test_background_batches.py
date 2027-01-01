"""Batches of questions answered in the background: slots, limits, cancelling and whose they are."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from api.dependencies import clear_dependency_caches
from api.keys import key_table
from tests.helpers.answers import LEAVE_DOC, answering_client
from tests.routes_http.support import keyed_client, upload_and_wait, wait_until


def test_a_batch_runs_in_the_background_and_its_answers_can_be_read_as_they_come() -> None:
    answer = "Staff take annual leave of 28 days after asking their manager [1]."
    with answering_client(answer) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        started = client.post("/questions/batch/jobs", json={"questions": ["leave?", "days?"]})
        assert started.status_code == 202, started.text
        batch_id = started.json()["batch_id"]
        assert started.json()["total"] == 2
        wait_until(
            lambda: client.get(f"/questions/batch/jobs/{batch_id}").json()["state"] == "done"
        )
        job = client.get(f"/questions/batch/jobs/{batch_id}").json()
        assert job["done"] == 2 and [a["question"] for a in job["answers"]] == ["leave?", "days?"]
        assert all(a["answer"]["answer"] == answer for a in job["answers"])
        assert client.get("/questions/batch/jobs/nope").status_code == 404
        # Another workspace can't read it.
        other = client.get(f"/questions/batch/jobs/{batch_id}", headers={"X-Workspace": "x"})
        assert other.status_code in (400, 404)
    clear_dependency_caches()


def test_a_batch_waits_for_a_slot_and_can_be_cancelled() -> None:
    from api.batch_jobs import BatchJobStore, run_batch_job

    store = BatchJobStore()
    job = store.add("c", ["a", "b", "c"])
    assert job is not None
    free = threading.Event()
    answered: list[str] = []

    def take_slot() -> Any:
        return (lambda: None) if free.is_set() else None

    def answer(question: str, should_stop: Any) -> str:
        answered.append(question)
        if question == "a":
            job.cancel.set()
        return question

    runner = threading.Thread(target=run_batch_job, args=(job, take_slot, answer, None))
    runner.start()
    threading.Event().wait(0.2)
    assert job.state == "running" and answered == []  # waiting for a slot, not failing
    free.set()
    runner.join(5)
    assert answered == ["a"] and job.answers == ["a"] and job.state == "cancelled"


def test_at_most_two_batches_run_at_once() -> None:
    from api.batch_jobs import MAX_RUNNING_BATCH_JOBS, BatchJobStore

    store = BatchJobStore()
    jobs = [store.add("c", ["q"]) for _ in range(MAX_RUNNING_BATCH_JOBS)]
    assert all(jobs) and store.add("c", ["q"]) is None
    assert jobs[0] is not None
    jobs[0].state = "done"
    assert store.add("c", ["q"]) is not None


def test_the_cli_follows_a_background_batch(tmp_path: Any, monkeypatch: Any) -> None:
    import io

    import cli.question_commands as question_commands
    from cli.__main__ import main
    from cli.client import DocragClient

    monkeypatch.setattr(question_commands, "BATCH_POLL_SECONDS", 0.05)
    with answering_client(
        "Staff take annual leave of 28 days after asking their manager [1]."
    ) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        questions = tmp_path / "q.txt"
        questions.write_text("leave?\nmanager?\n", encoding="utf-8")
        out = io.StringIO()
        code = main(
            ["ask", "--questions", str(questions), "--background", "--quiet"],
            client=DocragClient("http://testserver", None, http=client),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "1. leave?" in out.getvalue() and "2. manager?" in out.getvalue()
    clear_dependency_caches()


def test_a_batch_that_ends_early_fails_the_cli(tmp_path: Any, monkeypatch: Any) -> None:
    import argparse
    import io

    import cli.question_commands as question_commands

    class _Client:
        def require_feature(self, *_: str) -> None:
            pass

        def start_batch_job(self, questions: list[str], **_: Any) -> dict[str, Any]:
            return {"batch_id": "b1", "total": len(questions)}

        def batch_job(self, batch_id: str) -> dict[str, Any]:
            answer = {"answer": "a [1].", "answer_status": "answered", "sources": []}
            return {
                "state": "cancelled",
                "done": 1,
                "total": 2,
                "answers": [{"question": "one?", "answer": answer}],
            }

    questions = tmp_path / "q.txt"
    questions.write_text("one?\ntwo?\n", encoding="utf-8")
    args = argparse.Namespace(
        questions=str(questions),
        background=True,
        batch=None,
        quiet=True,
        json=True,
        file=None,
        tag=None,
        provider=None,
        strict=False,
        format=None,
    )
    monkeypatch.setattr(question_commands, "question_options", lambda args: {})
    out = io.StringIO()
    assert question_commands.cmd_ask_many(_Client(), args, out) == 1  # type: ignore[arg-type]
    assert "not answered" in out.getvalue()


def test_a_batch_whose_thread_cant_start_doesnt_hold_a_running_place(monkeypatch: Any) -> None:
    import api.routes.questions as question_routes
    from api.batch_jobs import MAX_RUNNING_BATCH_JOBS, batch_job_store

    def no_thread(*args: Any) -> None:
        raise RuntimeError("can't start new thread")

    from fastapi.testclient import TestClient

    with answering_client("unused") as plain:
        client = TestClient(plain.app, raise_server_exceptions=False)
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        monkeypatch.setattr(question_routes, "_start_batch_thread", no_thread)
        for _ in range(MAX_RUNNING_BATCH_JOBS + 1):
            response = client.post("/questions/batch/jobs", json={"questions": ["q?"]})
            assert response.status_code == 500
        monkeypatch.undo()
        assert batch_job_store().add("elsewhere", ["q"]) is not None
    clear_dependency_caches()


def test_a_users_cancel_lets_the_question_being_answered_finish() -> None:
    from api.batch_jobs import BatchJobStore, run_batch_job

    job = BatchJobStore().add("c", ["a", "b"])
    assert job is not None
    stopped: list[bool] = []

    def answer(question: str, should_stop: Any) -> str:
        job.cancel.set()
        stopped.append(should_stop())
        return question

    run_batch_job(job, lambda: lambda: None, answer, lambda *_: None)
    assert stopped == [False] and job.answers == ["a"] and job.state == "cancelled"


def test_a_deleted_workspace_or_shutdown_stops_the_question_being_answered() -> None:
    from api.batch_jobs import BatchJobStore, run_batch_job

    store = BatchJobStore()
    job, other = store.add("gone", ["a", "b"]), store.add("stays", ["a"])
    assert job is not None and other is not None

    def answer(question: str, should_stop: Any) -> str:
        store.abort("gone")
        assert should_stop()
        raise RuntimeError("abandoned")

    run_batch_job(job, lambda: lambda: None, answer, lambda *_: "failed")
    assert job.answers == [] and job.state == "cancelled"
    assert not other.cancel.is_set()
    store.abort()
    assert other.abort.is_set()


def test_batches_are_capped_per_workspace_and_in_all() -> None:
    from api.batch_jobs import (
        MAX_RUNNING_BATCH_JOBS,
        MAX_RUNNING_BATCH_JOBS_TOTAL,
        BatchJobStore,
    )

    store = BatchJobStore()
    for number in range(MAX_RUNNING_BATCH_JOBS_TOTAL):
        assert store.add(f"w{number // MAX_RUNNING_BATCH_JOBS}", ["q"]) is not None
    assert store.add("another", ["q"]) is None
    full = BatchJobStore()
    for _ in range(MAX_RUNNING_BATCH_JOBS):
        assert full.add("one", ["q"]) is not None
    assert full.add("one", ["q"]) is None and full.add("two", ["q"]) is not None


def test_batches_always_leave_a_question_slot_free() -> None:
    from api.admission import QuestionSlots

    slots = QuestionSlots(3)
    held = [slots.try_acquire("batch") for _ in range(3)]
    assert [release is not None for release in held] == [True, True, False]
    chat = slots.try_acquire("question")
    assert chat is not None
    assert slots.try_acquire("question") is None
    chat()
    first = held[0]
    assert first is not None
    first()
    assert slots.try_acquire("batch") is not None
    # One slot: a batch may take it.
    assert QuestionSlots(1).try_acquire("batch") is not None
    # A refused batch gives back its own place.
    busy = QuestionSlots(2)
    chats = [busy.try_acquire(), busy.try_acquire()]
    assert busy.try_acquire("batch") is None
    for release in chats:
        assert release is not None
        release()
    assert busy.try_acquire("batch") is not None
    assert QuestionSlots(0).try_acquire("batch") is not None


def test_a_batch_read_as_done_has_all_its_answers() -> None:
    from api.batch_jobs import BatchJob
    from api.routes.questions import _batch_job_response

    class _Finishing(list):  # type: ignore[type-arg]
        """The job's thread finishes just as the answers are copied."""

        job: BatchJob

        def __iter__(self) -> Any:
            snapshot = list.copy(self)
            self.job.state = "done"
            return iter(snapshot)

    answers = _Finishing()
    job = BatchJob("id", "c", ["a"], answers=answers, state="running")
    answers.job = job
    assert _batch_job_response(job).state == "running"


def test_a_batchs_traces_keep_the_request_id() -> None:
    from api.batch_jobs import BatchJob
    from api.request_id import request_id_var
    from api.routes.questions import _start_batch_thread

    seen: list[Any] = []
    done = threading.Event()

    def answer(question: str, should_stop: Any) -> str:
        seen.append(request_id_var.get())
        done.set()
        return question

    token = request_id_var.set("req-23")
    try:
        _start_batch_thread(BatchJob("id", "c", ["a"]), lambda: lambda: None, answer, None)
    finally:
        request_id_var.reset(token)
    assert done.wait(5) and seen == ["req-23"]


def test_two_batches_sharing_one_slot_take_turns() -> None:
    from api.admission import QuestionSlots
    from api.batch_jobs import BATCH_YIELD_SECONDS, BatchJobStore, run_batch_job

    slots = QuestionSlots(2)  # one for batches
    store = BatchJobStore()
    jobs = [store.add("c", [name] * 3) for name in ("a", "b")]
    order: list[str] = []

    def answer(question: str, should_stop: Any) -> str:
        order.append(question)
        threading.Event().wait(0.05)
        return question

    runners = [
        threading.Thread(
            target=run_batch_job,
            args=(job, lambda: slots.try_acquire("batch"), answer, None, BATCH_YIELD_SECONDS),
        )
        for job in jobs
    ]
    for runner in runners:
        runner.start()
        threading.Event().wait(0.01)
    for runner in runners:
        runner.join(20)
    # Neither waits for the other to finish all of its own.
    assert len(order) == 6 and set(order[:3]) == {"a", "b"}, order


def test_with_one_slot_a_batch_stands_aside_for_a_refused_question() -> None:
    from api.admission import BATCH_STAND_ASIDE_SECONDS, QuestionSlots

    now = [100.0]
    slots = QuestionSlots(1, clock=lambda: now[0])
    batch = slots.try_acquire("batch")
    assert batch is not None and slots.try_acquire("question") is None  # told to retry
    batch()
    now[0] += 5  # the batch's next question must not take it before the retry
    assert slots.try_acquire("batch") is None
    chat = slots.try_acquire("question")
    assert chat is not None
    chat()
    # Served: the batch goes on at once.
    again = slots.try_acquire("batch")
    assert again is not None and slots.try_acquire("question") is None
    again()
    now[0] += BATCH_STAND_ASIDE_SECONDS + 0.1  # nobody came back
    assert slots.try_acquire("batch") is not None
    # With a slot to spare there is nothing to stand aside from.
    two = QuestionSlots(2, clock=lambda: now[0])
    held = [two.try_acquire("question"), two.try_acquire("question")]
    assert two.try_acquire("question") is None
    first = held[0]
    assert first is not None
    first()
    assert two.try_acquire("batch") is not None


def test_a_read_key_reads_and_cancels_only_its_own_batches(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("alice", "alice-key-1", "full", ["*"])
        + key_table("bob", "bob-key-2", "read", ["*"])
        + key_table("dana", "dana-key-3", "read", ["*"])
    )
    bob, dana, alice = (
        {"X-API-Key": "bob-key-2"},
        {"X-API-Key": "dana-key-3"},
        {"X-API-Key": "alice-key-1"},
    )
    with keyed_client("shared", api_keys_file=str(keys)) as client:
        upload_and_wait(client, "a.txt", b"Intro\nAlpha is first.", headers={"X-API-Key": "shared"})
        started = client.post("/questions/batch/jobs", json={"questions": ["alpha?"]}, headers=bob)
        assert started.status_code == 202, started.text
        batch = started.json()["batch_id"]
        path = f"/questions/batch/jobs/{batch}"
        assert client.get(path, headers=bob).status_code == 200
        # Another read key: not found, like an unknown id — nor can it cancel it.
        assert client.get(path, headers=dana).status_code == 404
        assert client.post(f"{path}/cancel", headers=dana).status_code == 404
        # A full key sees every batch of the workspace, as with traces.
        assert client.get(path, headers=alice).status_code == 200
        wait_until(lambda: client.get(path, headers=bob).json()["state"] == "done")


def test_a_cancel_after_the_last_answer_leaves_the_job_done() -> None:
    from api.batch_jobs import BatchJob, run_batch_job

    job = BatchJob("j", "c", ["a", "b"])

    def answer(question: str, should_stop: Any) -> str:
        if question == "b":
            job.cancel.set()  # pressed as the last one finished
        return question.upper()

    run_batch_job(job, lambda: lambda: None, answer, lambda q, e: None, report=lambda _j: None)
    assert job.state == "done" and job.answers == ["A", "B"]

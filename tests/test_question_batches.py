"""A file of questions answered in one request."""

from __future__ import annotations

from typing import Any

import pytest

from api.dependencies import clear_dependency_caches
from tests.helpers.answers import LEAVE_DOC, answering_client
from tests.routes_http.support import upload_and_wait


def test_a_file_of_questions_is_answered_in_one_batch(tmp_path: Any) -> None:
    import io

    from cli.__main__ import main
    from cli.client import DocragClient

    with answering_client(
        "Staff take annual leave of 28 days after asking their manager [1]."
    ) as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        answered = client.post(
            "/questions/batch",
            json={"questions": ["leave?", "manager?"], "filenames": ["leave.txt"]},
        ).json()
        assert [a["question"] for a in answered["answers"]] == ["leave?", "manager?"]
        assert all(a["answer"]["answer_status"] == "answered" for a in answered["answers"])
        assert client.post("/questions/batch", json={"questions": []}).status_code == 422
        assert (
            client.post(
                "/questions/batch",
                json={"questions": ["a"], "history": [{"role": "user", "content": "x"}]},
            ).status_code
            == 422
        )

        questions = tmp_path / "q.txt"
        questions.write_text("# leave checklist\nleave?\n\nmanager?\n", encoding="utf-8")
        out = io.StringIO()
        code = main(
            ["ask", "--questions", str(questions)],
            client=DocragClient("http://testserver", None, http=client),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "1. leave?" in out.getvalue() and "2. manager?" in out.getvalue()
        assert "[1] leave.txt" in out.getvalue()
    clear_dependency_caches()


def test_a_failing_answer_check_is_one_questions_error_in_a_sync_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.dependencies import clear_dependency_caches
    from tests.helpers.answers import LEAVE_DOC, answering_client
    from tests.routes_http.support import upload_and_wait

    calls = {"n": 0}
    import api.routes.questions as questions

    real = questions.answered_response

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Qdrant went away")
        return real(*args, **kwargs)

    monkeypatch.setattr(questions, "answered_response", flaky)
    with answering_client("Staff take annual leave of 28 days [1].") as client:
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        response = client.post("/questions/batch", json={"questions": ["leave?", "again?"]})
        assert response.status_code == 200
        first, second = response.json()["answers"]
        assert first["error"] and first.get("answer") is None
        assert second["answer"]["answer"]
    clear_dependency_caches()


def test_a_background_batch_refused_for_its_rate_is_not_left_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    import api.routes.questions as questions
    from api.batch_jobs import BatchJobStore
    from api.dependencies import clear_dependency_caches
    from tests.helpers.answers import answering_client

    store = BatchJobStore()
    monkeypatch.setattr(questions, "batch_job_store", lambda: store)

    def refuse(*_: Any) -> None:
        raise HTTPException(status_code=429, detail="Too many requests")

    monkeypatch.setattr(questions, "charge_batch", refuse)
    with answering_client("x") as client:
        response = client.post("/questions/batch/jobs", json={"questions": ["a?", "b?"]})
        assert response.status_code == 429
        assert not store._jobs
    clear_dependency_caches()


def test_each_answer_starts_with_no_prompt_passages_of_the_last() -> None:
    from types import SimpleNamespace

    from api.pipeline_core import PipelineCore

    # A batch: the last question's prompt passages are still held when a cached answer
    # comes back, and its self-check read them instead of the passages it cites.
    pipeline = PipelineCore.__new__(PipelineCore)
    pipeline._prompt_passages = {(None, "c1"): object()}  # type: ignore[dict-item]  # noqa: SLF001
    pipeline._log_hit = lambda *args: None  # type: ignore[method-assign]  # noqa: SLF001
    hit = SimpleNamespace(as_grounded=lambda timings: "the cached answer")
    assert pipeline.answer("q", cached=hit) == "the cached answer"  # type: ignore[arg-type,comparison-overlap]
    assert pipeline._prompt_passage(None, "c1") is None  # noqa: SLF001

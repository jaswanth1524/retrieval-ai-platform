"""Pass 26, second round: a Continue that adds nothing, and quieter fallback logs."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import upload_and_wait
from tests.test_pass17_answers import _sse_events
from tests.test_pass21_features import _DOC, _client

_CUT = "Staff take annual leave of 28 days [1] after asking their manager"


def _continue_with(second: str, finish: str = "length") -> dict[str, Any]:
    """The done frame of continuing a cut-off answer when the model's second reply is
    ``second``, ending with finish reason ``finish``."""

    from api.dependencies import get_generator
    from api.llm import reset_finish_reason

    class _Cut:
        calls = 0

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Any:
            type(self).calls += 1
            text = _CUT if type(self).calls == 1 else second
            if text:
                yield text
            reset_finish_reason("length" if type(self).calls == 1 else finish)

    with _client("unused", llm_auto_continue=0) as client:
        client.app.dependency_overrides[get_generator] = lambda: _Cut()
        assert upload_and_wait(client, "leave.txt", _DOC)["state"] == "done"
        first = _sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in first if e["type"] == "done")
        assert done["truncated"] is True
        events = _sse_events(
            client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
        )
    clear_dependency_caches()
    return next(e for e in events if e["type"] == "done")


@pytest.mark.parametrize(
    ("second", "finish"),
    [
        ("", "length"),  # a reasoning model that spent the whole budget thinking
        ("after asking their manager", "length"),  # the cut words again (gpt-4o-mini)
        (_CUT, "length"),  # the whole answer again from the top
        ("after asking their manager", "stop"),  # a repeat that claims to be finished
    ],
)
def test_a_continue_that_adds_nothing_says_so(second: str, finish: str) -> None:
    done = _continue_with(second, finish)
    # Still cut off where it was (pass 23), and said to have added nothing, so a
    # client stops offering a Continue that would only do the same again.
    assert done["truncated"] is True
    assert done["nothing_added"] is True
    assert done["answer"].rstrip().endswith("their manager")


def test_a_continue_that_adds_text_is_not_marked() -> None:
    done = _continue_with(" in writing [1].")
    assert done["nothing_added"] is False
    assert done["answer"].rstrip().endswith("in writing [1].")


def test_a_provider_status_error_is_logged_on_one_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import litellm

    from api.llm import _provider_failure

    busy = litellm.exceptions.ServiceUnavailableError(
        message="overloaded", llm_provider="openai", model="gpt-5-mini"
    )
    with caplog.at_level(logging.WARNING, logger="api.llm"):
        _provider_failure(busy)
        _provider_failure(RuntimeError("something unexpected"))
        # A connection failure carries a 500 too, but the provider never answered.
        _provider_failure(
            litellm.exceptions.APIConnectionError(
                message="unresolvable", llm_provider="openai", model="gpt-5-mini"
            )
        )
    status_record, other_record, connection_record = caplog.records
    # The fallback's everyday 429s and 5xx: what and which status, no traceback.
    assert status_record.exc_info is None
    assert "503" in status_record.getMessage()
    assert "ServiceUnavailableError" in status_record.getMessage()
    # Anything else keeps its traceback: it is a bug to look into.
    assert other_record.exc_info is not None
    assert connection_record.exc_info is not None


def test_docrag_continue_says_when_nothing_was_added(capsys: pytest.CaptureFixture[str]) -> None:
    import argparse
    import io

    from cli.client import StreamResult
    from cli.question_commands import cmd_continue

    class _Client:
        def __init__(self, done: dict[str, Any]) -> None:
            self.done = done

        def continue_answer(self, trace_id: str, on_delta: Any = None) -> Any:
            return StreamResult(self.done, [])

    args = argparse.Namespace(json=False, trace_id="t1")
    stalled = {"answer": "Cut", "truncated": True, "nothing_added": True, "trace_id": "t2"}
    cmd_continue(_Client(stalled), args, io.StringIO())  # type: ignore[arg-type]
    said = capsys.readouterr().err
    assert "added nothing" in said and "docrag continue t2" not in said
    cut = {"answer": "Cut", "truncated": True, "trace_id": "t3"}
    cmd_continue(_Client(cut), args, io.StringIO())  # type: ignore[arg-type]
    assert "docrag continue t3 goes on" in capsys.readouterr().err

"""``docrag continue``: what it shows when the join changed the answer or nothing was added."""

from __future__ import annotations

import argparse
import io
from typing import Any

import pytest


def _continue_args() -> argparse.Namespace:
    return argparse.Namespace(json=False, trace_id="t1")


class _Continues:
    def __init__(self, new: str, whole: str) -> None:
        self.new, self.whole = new, whole

    def continue_answer(self, trace_id: str, on_delta: Any = None) -> Any:
        from cli.client import StreamResult

        if on_delta is not None:
            on_delta(self.new)
        return StreamResult({"answer": self.whole, "truncated": False}, [])


def test_docrag_continue_shows_the_whole_answer_when_the_join_changed_it() -> None:
    from cli.question_commands import cmd_continue

    out = io.StringIO()
    # Streamed as the model wrote it; saved with its marker read as a citation.
    whole = "1. Book early [1].\n2. 假期为28天[1]。"
    assert cmd_continue(_Continues("2. 假期为28天【1】。", whole), _continue_args(), out) == 0  # type: ignore[arg-type]
    assert out.getvalue().endswith("[the whole answer as saved]\n" + whole + "\n")
    plain = io.StringIO()
    cmd_continue(_Continues(" receipts [1].", "1. Keep receipts [1]."), _continue_args(), plain)  # type: ignore[arg-type]
    assert "as saved" not in plain.getvalue()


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

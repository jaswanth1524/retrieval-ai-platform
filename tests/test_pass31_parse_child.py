"""Pass 31: the parse child's own body (api/parse_isolation._parse_in_child), run in this
process over a real pipe — coverage never sees the forkserver child — and how the
parent reads each answer it can send."""

from __future__ import annotations

import multiprocessing
import sys
import types
from multiprocessing.connection import Connection
from typing import Any

import pytest

import api.parse_isolation as isolation
from api.documents import DocumentParseError, EmptyDocumentError
from api.parsers.common import DocumentSection
from tests.factories import make_test_settings


def _child_says(monkeypatch: pytest.MonkeyPatch, parse: Any) -> tuple[str, object]:
    monkeypatch.setattr(isolation, "_parse", parse)
    receiver, sender = multiprocessing.Pipe(duplex=False)
    isolation._parse_in_child(sender, "f.txt", b"x", make_test_settings())
    try:
        return receiver.recv()  # type: ignore[no-any-return]
    finally:
        receiver.close()


def _raises(exc: BaseException) -> Any:
    def parse(*_: Any) -> Any:
        raise exc

    return parse


def test_the_child_sends_sections_and_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    section = DocumentSection(filename="f.txt", text="Alpha", page=1, section="Intro")
    parsed = isolation.ParsedSections([section], ["page 2 skipped"])
    status, payload = _child_says(monkeypatch, lambda *_: parsed)
    assert status == "ok"
    assert payload == ([section], ["page 2 skipped"])


@pytest.mark.parametrize(
    ("raised", "status"),
    [
        (MemoryError(), "memory"),
        (OSError("No space left on device"), "error"),
        (ImportError("no module named pdfplumber"), "error"),
        (IndexError("list index out of range"), "parser_fault"),
        (KeyboardInterrupt(), "error"),
    ],
)
def test_the_child_names_what_went_wrong(
    monkeypatch: pytest.MonkeyPatch, raised: BaseException, status: str
) -> None:
    assert _child_says(monkeypatch, _raises(raised))[0] == status


def test_a_document_error_crosses_the_pipe_as_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    status, payload = _child_says(monkeypatch, _raises(EmptyDocumentError("empty")))
    assert status == "document_error"
    assert isinstance(payload, EmptyDocumentError)


def test_an_unpicklable_result_is_sent_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unpicklable(DocumentParseError):
        def __reduce__(self) -> Any:
            raise TypeError("cannot pickle")

    status, payload = _child_says(monkeypatch, _raises(Unpicklable("odd")))
    # A document error that can't cross the pipe: reported as a plain error instead.
    assert status == "error"
    assert payload == "TypeError: cannot pickle"


def test_logging_and_the_memory_cap_failing_never_stop_the_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = types.ModuleType("api.logging_config")
    monkeypatch.setitem(sys.modules, "api.logging_config", broken)  # no configure_logging
    monkeypatch.setattr(isolation, "_limit_memory", _raises(ValueError("no rlimit")))
    assert _child_says(monkeypatch, lambda *_: isolation.ParsedSections([]))[0] == "ok"


def test_the_memory_cap_is_set_only_on_linux_and_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[int, Any]] = []
    fake = types.SimpleNamespace(
        RLIMIT_AS=9, setrlimit=lambda kind, pair: calls.append((kind, pair))
    )
    monkeypatch.setitem(sys.modules, "resource", fake)
    monkeypatch.setattr(isolation.platform, "system", lambda: "Darwin")
    isolation._limit_memory(make_test_settings(parse_memory_limit_mb=512))
    assert calls == []
    monkeypatch.setattr(isolation.platform, "system", lambda: "Linux")
    isolation._limit_memory(make_test_settings(parse_memory_limit_mb=0))
    assert calls == []
    isolation._limit_memory(make_test_settings(parse_memory_limit_mb=512))
    assert calls == [(9, (512 * 1024 * 1024, 512 * 1024 * 1024))]


def test_the_parent_reads_a_memory_answer_and_a_sections_only_answer() -> None:
    settings = make_test_settings(parse_timeout_seconds=60, parse_memory_limit_mb=256)
    with pytest.raises(isolation.ParseMemoryError, match="256 MB"):
        isolation.parse_with_limit("big.pdf", b"x", settings, _target=_sends_memory)
    with pytest.raises(DocumentParseError, match="damaged"):
        isolation.parse_with_limit("bad.pdf", b"x", settings, _target=_sends_fault)
    # An older child sending its sections alone.
    assert isolation.parse_with_limit("a.txt", b"x", settings, _target=_sends_sections) == []


def _sends_memory(connection: Connection, *_: Any) -> None:
    connection.send(("memory", None))
    connection.close()


def _sends_fault(connection: Connection, *_: Any) -> None:
    connection.send(("parser_fault", "IndexError: boom"))
    connection.close()


def _sends_sections(connection: Connection, *_: Any) -> None:
    connection.send(("ok", []))
    connection.close()

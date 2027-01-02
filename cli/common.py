"""Helpers the ``docrag`` command groups share (exit codes, following jobs)."""

from __future__ import annotations

import argparse
import json
import re
from typing import Any, TextIO, cast

from cli.client import (
    DocragClient,
)

# C0 and C1 controls but tab and newline: what a terminal acts on rather than shows.
_TERMINAL_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class TerminalSafe:
    """A terminal stream that shows control characters as U+FFFD: answers, passages and
    names are document text, and a document holding ``ESC]52;…`` could set the
    clipboard, hide a link's target or overwrite a citation line. Wraps only a
    terminal — piped output (JSON, files) is left exactly as the server sent it."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(_TERMINAL_CONTROLS.sub("\ufffd", text))
        return len(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def terminal_safe(stream: TextIO) -> TextIO:
    """``stream`` wrapped by :class:`TerminalSafe` when it is a terminal."""

    if isinstance(stream, TerminalSafe):
        return stream
    try:
        tty = stream.isatty()
    except (AttributeError, ValueError):
        return stream
    return cast(TextIO, TerminalSafe(stream)) if tty else stream


# `ask --strict`: the documents don't answer the question (a script can tell).
EXIT_NOT_ANSWERED = 3
# `ask --questions --since`: an answer isn't what it was.
EXIT_CHANGED = 4


def _wait_limit(args: argparse.Namespace) -> float | None:
    """``--timeout`` in seconds; 0 waits as long as indexing takes."""

    timeout = float(getattr(args, "timeout", 0) or 0)
    return timeout if timeout > 0 else None


def _job_error(status: dict[str, Any]) -> str:
    state = status.get("state")
    if state in ("done", "failed", "unknown"):
        return str(status.get("error") or "indexing failed")
    if state == "not_sent":
        return "not uploaded: the wait ended first"
    return f"still {state} when the wait ended; it goes on on the server"


# An option left out (``refresh --every``, whose None means "the server's interval").
_NOT_GIVEN: Any = object()


def _follow_import(
    client: DocragClient, import_id: str, args: argparse.Namespace, out: TextIO
) -> int:
    """Follow a background import (a backup, a zip, a rebuild) until its documents are
    indexed (an older server: queued); exits 1 unless it finished with nothing failed."""

    seen = ""

    def progress(status: dict[str, Any]) -> None:
        nonlocal seen
        said = f"queued {status.get('queued', 0)} so far…"
        if status.get("indexed"):
            said = f"queued {status.get('queued', 0)}, indexed {status['indexed']} so far…"
        if not args.json and said != seen:
            seen = said
            print(said, file=out)

    status = client.wait_for_import(import_id, timeout=_wait_limit(args), on_progress=progress)
    if args.json:
        print(json.dumps(status), file=out)
    else:
        for problem in status.get("problems", []):
            print(f"  {problem}", file=out)
        counts = f"{status.get('queued', 0)} queued, "
        if "indexed" in status:
            counts += f"{status['indexed']} indexed, "
        print(
            f"{counts}{status.get('skipped', 0)} skipped, {status.get('failed', 0)} failed "
            f"({status.get('state')}); `docrag jobs` lists their jobs",
            file=out,
        )
    return 0 if status.get("state") == "done" and not status.get("failed") else 1

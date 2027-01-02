"""``docrag ask``, ``chat``, ``summarize``, ``search`` and ``continue``."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from cli.answer_changes import changes, read_answers
from cli.client import (
    JOB_POLL_MAX_FAILURES,
    REFUSED_STATUSES,
    DocragClient,
    DocragError,
    StreamResult,
    _transient,
    grounding_notes,
    trim_history,
)
from cli.common import EXIT_CHANGED, EXIT_NOT_ANSWERED


def _print_sources(result: StreamResult, out: TextIO) -> None:
    sources = result.done.get("sources") or []
    if sources:
        print("\nSources:", file=out)
        for source in sources:
            page = source.get("page")
            end = source.get("page_end")
            pages = f"p.{page}-{end}" if end else f"p.{page}"
            print(
                f"  [{source.get('source_number')}] {source.get('filename')} {pages}"
                f" · {source.get('section') or '-'} ({source.get('chunk_id')})",
                file=out,
            )
            calculation = source.get("calculation")
            if isinstance(calculation, dict):
                skipped = calculation.get("rows_skipped")
                print(
                    f"      calculated from {calculation.get('rows_used')} row(s)"
                    + (f"; {skipped} skipped" if skipped else ""),
                    file=out,
                )
    read, total = result.done.get("chunks_read"), result.done.get("chunks_total")
    if isinstance(read, int) and isinstance(total, int) and read < total:
        print(f"\n(read {read} of {total} passages, evenly spaced)", file=out)
    skipped, cut = result.done.get("parts_skipped"), result.done.get("notes_truncated")
    if isinstance(skipped, int) and skipped > 0:
        print(f"\n({skipped} part(s) left out: the model failed on them twice)", file=out)
    if isinstance(cut, int) and cut > 0:
        print(f"\n(notes on {cut} part(s) stopped at the token limit)", file=out)
    for note in grounding_notes(result.done):
        print(f"\n({note})", file=out)
    if result.followups:
        print("\nYou could also ask:", file=out)
        for question in result.followups:
            print(f"  - {question}", file=out)


# The server's stage names, as the web UI words them; an unknown one prints as sent.
STAGE_NAMES = {
    "condensing": "reading the conversation",
    "searching": "searching documents",
    "waiting_for_model": "waiting for the model (another question is using it)",
    "joining_identical_question": "the same question is being answered; waiting for it",
    "calculating": "calculating over the spreadsheet",
    "reading_register": "looking it up in the registers",
    "reading": "reading the passages",
    "verifying_citations": "checking citations",
    "continuing": "continuing the answer",
    "reading_documents": "reading the document",
    "summarizing": "taking notes",
    "combining": "combining notes",
}


# How often a wait with nothing printed says it is still going.
TICK_SECONDS = 15.0


class StageReporter:
    """Prints each stage to stderr, and every ``TICK_SECONDS`` of silence the stage and
    the time waited — a local model can take minutes before its first word, and a
    terminal showing nothing for that long looks hung."""

    def __init__(
        self, err: TextIO, tick: float = TICK_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._err = err
        self._tick = tick
        self._clock = clock
        self._started = clock()
        self._label = "searching documents"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def stage(self, event: dict[str, Any]) -> None:
        name = str(event.get("stage"))
        step, steps = event.get("step"), event.get("steps")
        progress = f" {step}/{steps}" if step and steps else ""
        self._label = f"{STAGE_NAMES.get(name, name)}{progress}"
        eta = event.get("eta_ms")
        hint = (
            f", about {round(eta / 1000)}s" if isinstance(eta, (int, float)) and eta >= 5000 else ""
        )
        print(f"[{self._label}{hint}]", file=self._err, flush=True)

    def delta(self) -> None:
        """The answer is arriving: no more ticks."""

        self._stop.set()

    def __enter__(self) -> StageReporter:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def _run(self) -> None:
        while not self._stop.wait(self._tick):
            waited = round(self._clock() - self._started)
            print(f"[{self._label}… {waited}s]", file=self._err, flush=True)


def narrowing_options(args: argparse.Namespace) -> dict[str, Any]:
    """The narrowing flags ``ask``, ``chat`` and ``search`` share, as request fields."""

    return {
        "page_min": args.page_min,
        "page_max": args.page_max,
        "section": args.section,
        "exclude_filenames": args.exclude,
        "exclude_chunk_ids": args.exclude_chunk,
        "uploaded_after": args.uploaded_after,
        "uploaded_before": args.uploaded_before,
    }


def question_options(args: argparse.Namespace) -> dict[str, Any]:
    """The narrowing and answer-style flags ``ask`` and ``chat`` share."""

    return {
        **narrowing_options(args),
        "answer_format": args.answer_format,
        "answer_language": args.language,
        # Sent only when asked for (None is left out of the request).
        "passages_only": args.passages_only or None,
        "strong_matches_only": args.strong_only or None,
    }


_MARKER_RE = re.compile(r"\[(\d{1,6})\]")


def answer_markdown(result: StreamResult, label: str = "") -> str:
    """The answer as Markdown: its ``[n]`` markers as footnotes, each source a footnote
    with the quotes the answer rests on — ready to paste into a document or a ticket.
    ``label`` starts each footnote's name, for several answers in one document."""

    sources = result.done.get("sources") or []
    # Only a source's own number: `args[0]` in an answer about code isn't a citation.
    numbers = {str(source.get("source_number")) for source in sources}

    def footnote(match: re.Match[str]) -> str:
        return f"[^{label}{match[1]}]" if match[1] in numbers else match[0]

    lines = [_MARKER_RE.sub(footnote, str(result.done.get("answer", "")).strip())]
    notes = grounding_notes(result.done)
    if notes:
        lines.append("")
        lines.extend(f"> {note}" for note in notes)
    if sources:
        lines.append("")
    for source in sources:
        page, end = source.get("page"), source.get("page_end")
        pages = f"p.{page}-{end}" if end else f"p.{page}"
        line = (
            f"[^{label}{source.get('source_number')}]: {source.get('filename')}, {pages}"
            f" · {source.get('section') or '-'}"
        )
        quotes = [
            " ".join(str(span.get("quote", "")).split())
            for span in source.get("spans") or []
            if isinstance(span, dict) and span.get("quote")
        ]
        if quotes:
            line += " — " + " … ".join(f"“{quote}”" for quote in quotes)
        lines.append(line)
    return "\n".join(lines)


def _ask_once(
    client: DocragClient,
    args: argparse.Namespace,
    question: str,
    out: TextIO,
    history: list[dict[str, str]] | None = None,
) -> StreamResult:
    """Ask one question, streaming the answer to ``out`` (unless --json) with progress
    on stderr (unless --quiet), then print its sources and notes."""

    streamed: list[str] = []
    reporter = StageReporter(sys.stderr)
    output_format = "json" if args.json else getattr(args, "format", None) or "text"
    as_json = output_format == "json"
    # Markdown is written once the answer is final: its [n] markers become footnotes.
    streaming = output_format == "text"
    quiet = as_json or args.quiet

    def write(text: str) -> None:
        reporter.delta()
        streamed.append(text)
        out.write(text)
        out.flush()

    if quiet:
        reporter.delta()  # never ticks
    with reporter:
        result = client.ask(
            question,
            filenames=args.file or None,
            tags=args.tag or None,
            provider=args.provider,
            on_delta=write if streaming else None,
            on_stage=None if quiet else reporter.stage,
            history=history,
            options=question_options(args),
        )
    if output_format == "markdown":
        print(answer_markdown(result), file=out)
        return result
    if as_json:
        print(json.dumps({**result.done, "followups": result.followups}), file=out)
        return result
    print(file=out)
    # The answer kept can differ from what was streamed: a citation retry, citation
    # markers normalized, a cut-off part rejoined. The kept one is shown again.
    final = str(result.done.get("answer", ""))
    if final.strip() != "".join(streamed).strip():
        print(f"\n[the answer as saved]\n{final}", file=out)
    _print_sources(result, out)
    return result


# Questions one batch request carries (the server's BATCH_MAX_QUESTIONS).
BATCH_SIZE = 20


def _read_text(path: str) -> str:
    """The text of a file (``-``: stdin); a DocragError naming one that isn't UTF-8."""

    try:
        return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        name = "standard input" if path == "-" else path
        raise DocragError(f"{name} is not UTF-8 text ({exc.reason}, byte {exc.start})") from exc


def read_questions(path: str) -> list[str]:
    """A questions file's questions: one per line, blank lines and # comments left out."""

    return [
        line.strip()
        for line in _read_text(path).splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


_ENDED_EARLY = "not answered (the batch ended early)"
_INTERRUPTED = "not answered (interrupted)"


def _print_error(exc: DocragError) -> None:
    code = f" ({exc.status_code})" if exc.status_code else ""
    print(f"error{code}: {exc}", file=sys.stderr)


def cmd_ask_many(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """``ask --questions FILE``: each question answered in turn (POST /questions/batch,
    BATCH_SIZE at a time), with its sources. Exit 1 when one failed; with --strict,
    EXIT_NOT_ANSWERED when one wasn't answered. A request that fails after some were
    answered ends the asking, not the output: the rest are listed as not asked. With
    --since, EXIT_CHANGED when an answer isn't what it was in that file."""

    since = getattr(args, "since", None)
    # Read first: a wrong file is said before the questions are paid for.
    earlier = read_answers(_read_text(since), since) if since else None
    answers: list[dict[str, Any]] = []

    interrupted = False

    def unanswered(questions: list[str], why: str) -> None:
        answers.extend({"question": q, "error": why} for q in questions)

    if getattr(args, "batch", None) or getattr(args, "background", False):
        client.require_feature("batch_jobs", "background batches")
    if getattr(args, "batch", None):
        why = _ENDED_EARLY
        try:
            job = follow_batch(client, args.batch, quiet=args.quiet)
        except BatchUnread as exc:
            if not exc.job.get("answers"):
                raise
            _print_error(exc)
            job, why = exc.job, f"not read ({exc})"
        except BatchInterrupted as exc:
            if not exc.job.get("answers"):
                raise
            interrupted, job, why = True, exc.job, _INTERRUPTED
        answers = list(job.get("answers", []))
        missing = range(len(answers) + 1, int(job.get("total", 0)) + 1)
        unanswered([f"question {n}" for n in missing], why)
    else:
        questions = read_questions(args.questions)
        if not questions:
            print("error: no questions in that file", file=sys.stderr)
            return 2
        for start in range(0, len(questions), BATCH_SIZE):
            part = questions[start : start + BATCH_SIZE]
            later = questions[start + BATCH_SIZE :]
            scope = {
                "filenames": args.file or None,
                "tags": args.tag or None,
                "provider": args.provider,
                "options": question_options(args),
            }
            try:
                if not getattr(args, "background", False):
                    answers.extend(client.ask_batch(part, **scope))
                    continue
                started = client.start_batch_job(part, **scope)
            except KeyboardInterrupt:
                # The answers before were paid for: shown, not lost with this request.
                if not answers:
                    raise
                interrupted = True
                unanswered(part + later, _INTERRUPTED)
                break
            except DocragError as exc:
                if not answers:
                    raise
                _print_error(exc)
                unanswered(part + later, f"not asked ({exc})")
                break
            if not args.quiet:
                print(f"batch {started['batch_id']} started", file=sys.stderr)
            try:
                got = follow_batch(client, started["batch_id"], quiet=args.quiet)["answers"]
            except BatchUnread as exc:
                read = exc.job.get("answers", [])
                if not answers and not read:
                    raise
                # Asked, and maybe answered since: only the questions after it weren't.
                _print_error(exc)
                answers.extend(read)
                unanswered(part[len(read) :], f"not read ({exc})")
                unanswered(later, f"not asked (batch {started['batch_id']} couldn't be read)")
                break
            except BatchInterrupted as exc:
                read = exc.job.get("answers", [])
                if not answers and not read:
                    raise
                interrupted = True
                answers.extend(read)
                unanswered(part[len(read) :] + later, _INTERRUPTED)
                break
            answers.extend(got)
            if len(got) < len(part):
                # Cancelled or failed part way: the rest isn't asked, and the
                # questions it never answered make this a failure.
                unanswered(part[len(got) :] + later, _ENDED_EARLY)
                break
    as_json = args.json or getattr(args, "format", None) == "json"
    if as_json:
        print(json.dumps(answers), file=out)
    changed = False
    if earlier is not None:
        changed = _print_changes(earlier, answers, sys.stderr if as_json else out)
    elif as_json:
        pass
    elif getattr(args, "format", None) == "markdown":
        for index, item in enumerate(answers, start=1):
            print(f"## {index}. {item.get('question')}\n", file=out)
            if item.get("answer") is None:
                print(f"> error: {item.get('error')}\n", file=out)
            else:
                text = answer_markdown(StreamResult(item["answer"], []), f"{index}-")
                print(f"{text}\n", file=out)
    else:
        for index, item in enumerate(answers, start=1):
            print(f"{index}. {item.get('question')}", file=out)
            answer = item.get("answer")
            if answer is None:
                print(f"   error: {item.get('error')}", file=out)
            else:
                print(f"   {str(answer.get('answer', '')).strip()}", file=out)
                for source in answer.get("sources", []):
                    print(
                        f"   [{source.get('source_number')}] {source.get('filename')} "
                        f"p.{source.get('page')}, {source.get('section') or '-'}",
                        file=out,
                    )
                for note in grounding_notes(answer):
                    print(f"   ({note})", file=out)
            print(file=out)
    if interrupted:
        return 130  # the shell's code for a run ended by Ctrl-C
    if any(item.get("answer") is None for item in answers):
        return 1
    if args.strict and any(
        (item.get("answer") or {}).get("answer_status") in REFUSED_STATUSES for item in answers
    ):
        return EXIT_NOT_ANSWERED
    return EXIT_CHANGED if changed else 0


def _print_changes(
    earlier: list[dict[str, Any]], answers: list[dict[str, Any]], out: TextIO
) -> bool:
    """What --since found, each changed answer as it was and as it is; whether any did."""

    found, new = changes(earlier, answers)
    for change in found:
        print(f"{change.question}  ({change.why})", file=out)
        print(f"   before: {change.before}", file=out)
        print(f"   now:    {change.now}\n", file=out)
    failed = [item for item in answers if item.get("answer") is None]
    for item in failed:
        print(f"{item.get('question')}\n   error: {item.get('error')}\n", file=out)
    same = len(answers) - len(found) - new - len(failed)
    print(
        f"{len(found)} changed, {same} the same, {new} not asked before, {len(failed)} failed",
        file=out,
    )
    return bool(found)


# How often a followed background batch is read.
BATCH_POLL_SECONDS = 2.0


class BatchInterrupted(KeyboardInterrupt):
    """Ctrl-C while a background batch was followed; ``job`` is its last status read."""

    def __init__(self, job: dict[str, Any]) -> None:
        super().__init__()
        self.job = job


class BatchUnread(DocragError):
    """A background batch that could no longer be read; ``job`` is its last status read
    (empty when there was none)."""

    def __init__(self, batch_id: str, exc: DocragError, job: dict[str, Any]) -> None:
        # A lost server or a limit: the batch goes on there. A 404 says it is gone.
        hint = f"; `docrag ask --batch {batch_id}` reads it again" if _transient(exc) else ""
        super().__init__(f"{exc}{hint}", exc.status_code)
        self.job = job


def follow_batch(
    client: DocragClient, batch_id: str, *, quiet: bool = False, sleep: Any = time.sleep
) -> dict[str, Any]:
    """A background batch read until it ends (a progress line per answer on stderr);
    its last status, ``answers`` included. A dropped poll is tried again, as a job's is;
    ``BatchUnread`` when that doesn't help. Ctrl-C cancels it (the question being
    answered still finishes)."""

    shown = failures = 0
    job: dict[str, Any] = {}
    try:
        while True:
            try:
                job = client.batch_job(batch_id)
            except DocragError as exc:
                failures += 1
                if not _transient(exc) or failures >= JOB_POLL_MAX_FAILURES:
                    raise BatchUnread(batch_id, exc, job) from exc
                sleep(BATCH_POLL_SECONDS)
                continue
            failures = 0
            done = int(job.get("done", 0))
            if not quiet and done != shown:
                print(f"[{done}/{job.get('total')}] answered", file=sys.stderr)
                shown = done
            if job.get("state") in ("done", "cancelled", "failed"):
                if job.get("state") != "done" and not quiet:
                    reason = job.get("error") or job.get("state")
                    print(f"batch {batch_id} ended: {reason}", file=sys.stderr)
                return {**job, "answers": list(job.get("answers", []))}
            sleep(BATCH_POLL_SECONDS)
    except KeyboardInterrupt:
        # Best effort: a server out of reach must not turn the 130 into its own error.
        with contextlib.suppress(DocragError):
            job = client.cancel_batch_job(batch_id) or job
        raise BatchInterrupted(job) from None


def cmd_ask(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if getattr(args, "questions", None) or getattr(args, "batch", None):
        return cmd_ask_many(client, args, out)
    if getattr(args, "since", None):
        print("--since compares a file of questions: use it with --questions", file=sys.stderr)
        return 2
    if not args.question:
        print("ask needs a question, or --questions FILE", file=sys.stderr)
        return 2
    result = _ask_once(client, args, args.question, out)
    if args.strict and result.done.get("answer_status") in REFUSED_STATUSES:
        return EXIT_NOT_ANSWERED
    return 0


def cmd_chat(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Questions read from stdin, each asked with the conversation so far, so a
    follow-up ("and for contractors?") is read with it. An answer saying the documents
    don't cover it is left out of that history, as in the web UI: sent back, it primed
    the next question to be refused too. ``/new`` starts over; an empty line, ``/quit``
    or end of input stops."""

    history: list[dict[str, str]] = []
    prompt = "" if args.json else "> "
    line_editing = _start_line_editing() if sys.stdin.isatty() and prompt else None
    try:
        return _chat_loop(client, args, out, history, prompt, line_editing)
    finally:
        if line_editing is not None:
            line_editing()


def _start_line_editing() -> Callable[[], None] | None:
    """At a terminal: arrow keys, editing and earlier questions (↑) at the prompt, kept
    in ``$XDG_STATE_HOME/docrag/history``; the returned callable saves them. None where
    Python has no readline (Windows)."""

    try:
        import readline
    except ImportError:  # pragma: no cover - platform dependent
        return None
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    path = Path(base) / "docrag" / "history"
    try:
        readline.read_history_file(path)
    except OSError:
        pass  # none yet
    readline.set_history_length(CHAT_HISTORY_LINES)

    def save() -> None:
        try:
            # Owner-only, as the CLI's other files: every question asked is in it.
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            readline.write_history_file(path)
            path.chmod(0o600)
        except OSError:
            pass  # a read-only home: editing still worked

    return save


# Questions remembered for ↑ in `chat` across sessions.
CHAT_HISTORY_LINES = 500


def _chat_loop(
    client: DocragClient,
    args: argparse.Namespace,
    out: TextIO,
    history: list[dict[str, str]],
    prompt: str,
    line_editing: Callable[[], None] | None,
) -> int:
    # Read from a pipe or file, a failed question makes the run's exit code 1 (as `ask`),
    # so a script sees a wrong key or a server that's down.
    failed = False
    while True:
        if line_editing is not None:
            try:
                line = input(prompt) + "\n"
            except EOFError:
                print(file=out)
                line = ""
        else:
            if prompt:
                print(prompt, end="", file=out, flush=True)
            line = sys.stdin.readline()
        question = line.strip()
        if not line or not question or question in ("/quit", "/exit"):
            return 1 if failed and line_editing is None else 0
        if question == "/new":
            history = []
            print("(new conversation)", file=sys.stderr if args.json else out)
            continue
        try:
            result = _ask_once(client, args, question, out, list(history) or None)
        except KeyboardInterrupt:
            # Ctrl-C stops this answer (the connection closes, and with it the answer on
            # the server); the conversation goes on. At the prompt it still ends it.
            print("\n(stopped)", file=sys.stderr)
            continue
        except DocragError as exc:
            code = f" ({exc.status_code})" if exc.status_code else ""
            print(f"error{code}: {exc}", file=sys.stderr)
            failed = True
            continue
        if result.done.get("answer_status") in REFUSED_STATUSES:
            continue
        history.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": str(result.done.get("answer", ""))},
            ]
        )
        # Kept to what the server takes; ask() trims what it sends the same way.
        history = trim_history(history)


def cmd_summarize(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    reporter = StageReporter(sys.stderr)
    if args.json or args.quiet:
        reporter.delta()  # never ticks
    with reporter:
        result = client.summarize(
            args.files,
            instruction=args.focus,
            provider=args.provider,
            on_stage=None if args.json or args.quiet else reporter.stage,
            page_min=args.page_min,
            page_max=args.page_max,
            section=args.section,
        )
    if args.json:
        print(json.dumps(result.done), file=out)
        return 0
    print(result.done.get("answer", ""), file=out)
    _print_sources(result, out)
    return 0


VERIFY_MARKS = {
    "supported": "ok  ",
    "numbers_differ": "num ",
    "unsupported": "??  ",
    "no_claim": "    ",
    "other_language": "lang ",
}


def format_checks(result: dict[str, Any]) -> list[str]:
    """``/questions/verify``'s answer as lines: each sentence, how it fared, and the
    passage words that support it."""

    lines: list[str] = []
    if result.get("empty_scope"):
        lines.append(
            "Nothing was checked: no indexed document matches those files or tags "
            "(check the names with `docrag documents`)."
        )
    for check in result.get("sentences") or []:
        status = str(check.get("status"))
        lines.append(f"{VERIFY_MARKS.get(status, status + ' ')}{check.get('sentence')}")
        if check.get("filename"):
            where = f"{check['filename']} p.{check.get('page')}, {check.get('section') or '-'}"
            lines.append(f'      {where}: "{" ".join(str(check.get("quote") or "").split())}"')
        if check.get("missing_numbers"):
            lines.append(f"      not in it: {', '.join(check['missing_numbers'])}")
    if any(c.get("status") == "other_language" for c in result.get("sentences") or []):
        lines.append(
            "(lang: in another language than its passages, so only its figures were compared)"
        )
    if result.get("more"):
        lines.append("(only the first sentences were checked; send the rest separately)")
    return lines


def cmd_verify(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Check a text (a file, or - for stdin) against the documents, sentence by
    sentence: exit 1 when a sentence is unsupported or states other numbers."""

    result = client.verify(_read_text(args.path), args.file, args.tag)
    if args.json:
        print(json.dumps(result), file=out)
    else:
        for line in format_checks(result):
            print(line, file=out)
    if result.get("empty_scope"):
        return 2
    bad = {"unsupported", "numbers_differ"}
    return 1 if any(c.get("status") in bad for c in result.get("sentences") or []) else 0


def _saved_answer(text: str) -> tuple[str, list[dict[str, Any]]]:
    """The answer and cited passages of a saved ``docrag ask --json`` reply (or an API
    answer); ValueError saying what is missing."""

    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
        raise ValueError('it has no "answer"')
    sources = [
        {key: source[key] for key in ("source_number", "filename", "chunk_id")}
        | _saved_calculation(source)
        | {key: source[key] for key in ("register_row",) if isinstance(source.get(key), str)}
        for source in data.get("sources") or []
        if isinstance(source, dict)
        and all(key in source for key in ("source_number", "filename", "chunk_id"))
    ]
    if not sources:
        raise ValueError("it cites no sources, so there is nothing to check it against")
    return data["answer"], sources


def _saved_calculation(source: dict[str, Any]) -> dict[str, Any]:
    """The calculation a source's figure came from, for the server to do again."""

    calculation = source.get("calculation")
    query = calculation.get("query") if isinstance(calculation, dict) else None
    return {"calculation": query} if isinstance(query, dict) else {}


def cmd_recheck(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Whether a saved answer (a file, or - for stdin) still holds: exit 1 when a
    cited document is gone or a sentence is no longer supported, 2 for a file that
    isn't a saved answer."""

    try:
        text = sys.stdin.read() if args.path == "-" else Path(args.path).read_text("utf-8")
        answer, sources = _saved_answer(text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"error: {args.path}: {exc}", file=sys.stderr)
        return 2
    result = client.recheck(answer, sources)
    if args.json:
        print(json.dumps(result), file=out)
    else:
        for source in result.get("sources") or []:
            print(
                f"  [{source.get('source_number')}] {source.get('filename')}: "
                f"{source.get('state')}",
                file=out,
            )
        for line in format_checks(result):
            print(line, file=out)
        print("still holds" if result.get("still_holds") else "no longer holds", file=out)
    return 0 if result.get("still_holds") else 1


def read_history_file(path: str) -> list[dict[str, str]]:
    """A conversation for a follow-up: a JSON list of ``{"role", "content"}`` turns
    (``user`` or ``assistant``); a ValueError says what is wrong with it."""

    turns = json.loads(Path(path).read_text("utf-8"))
    if not isinstance(turns, list) or not all(
        isinstance(turn, dict)
        and turn.get("role") in ("user", "assistant")
        and isinstance(turn.get("content"), str)
        for turn in turns
    ):
        raise ValueError('expected a JSON list of {"role": "user"|"assistant", "content": "..."}')
    # Kept as the web UI keeps it, so a long earlier answer isn't a 422.
    return trim_history(turns)


def cmd_search(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if not (args.query or "").strip() and not args.like:
        print("search needs a query, or --like CHUNK_ID", file=sys.stderr)
        return 2
    options = narrowing_options(args)
    if args.like:
        options["like_chunk_id"] = args.like
    if getattr(args, "answer_order", False):
        options["order"] = "answer"
    if args.explain or args.expect:
        options["explain"] = True
    if args.expect:
        # A chunk id has the form a passage's id has (hex); anything else is a file.
        target = "expect_filename" if "." in args.expect else "expect_chunk_id"
        options[target] = args.expect
    history: list[dict[str, str]] | None = None
    if getattr(args, "history_file", None):
        try:
            history = read_history_file(args.history_file)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            print(f"error: {args.history_file}: {exc}", file=sys.stderr)
            return 2
    response = client.search_response(
        args.query or "",
        filenames=args.file or None,
        top_k=args.top_k,
        tags=args.tag or None,
        options=options,
        history=history,
    )
    results: list[dict[str, Any]] = response.get("results", [])
    explanation = response.get("explanation")
    if args.json:
        print(json.dumps(response if options.get("explain") or history else results), file=out)
        return 0
    if response.get("searched_as"):
        print(f"(searched as: {response['searched_as']})", file=out)
    if response.get("weak_matches") and results:
        print("(no strong matches; the closest passages:)", file=out)
    for item in results:
        text = " ".join(str(item.get("text", "")).split())
        legs = (
            f" dense #{item.get('dense_rank') or '-'} · BM25 #{item.get('sparse_rank') or '-'}"
            if options.get("explain")
            else ""
        )
        print(
            f"{item.get('rank')}. {item.get('filename')} p.{item.get('page')} "
            f"({item.get('rerank_score', 0):.2f}){legs}\n   {text[:240]}",
            file=out,
        )
    if isinstance(explanation, dict):
        print(
            f"\n{explanation.get('target')}: {explanation.get('outcome')} — "
            f"{explanation.get('detail')}",
            file=out,
        )
    return 0


def cmd_continue(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """The rest of an answer cut off at the output limit (its trace id is in ``ask
    --json``'s output and in ``docrag traces``); prints the whole answer."""

    streaming = not args.json
    streamed: list[str] = []

    def write(text: str) -> None:
        streamed.append(text)
        out.write(text)
        out.flush()

    result = client.continue_answer(args.trace_id, on_delta=write if streaming else None)
    if args.json:
        print(json.dumps(result.done), file=out)
        return 0
    print(file=out)
    # Only the new part streams; the whole answer as joined (a half-written citation
    # dropped, markers normalized) is shown when the new part doesn't simply end it.
    final = str(result.done.get("answer", ""))
    if not final.rstrip().endswith("".join(streamed).strip()):
        print(f"\n[the whole answer as saved]\n{final}", file=out)
    if result.done.get("nothing_added"):
        print(
            "(the model added nothing; it is still cut off. Continuing again would most "
            "likely do the same: ask again, or raise LLM_MAX_TOKENS)",
            file=sys.stderr,
        )
    elif result.done.get("truncated"):
        print(
            f"(still cut off: docrag continue {result.done.get('trace_id')} goes on)",
            file=sys.stderr,
        )
    return 0

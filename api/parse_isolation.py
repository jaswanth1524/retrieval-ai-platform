"""Parse an upload in a child process, within PARSE_TIMEOUT_SECONDS.

The parsers (pypdf, pdfplumber, BeautifulSoup, python-docx, openpyxl) are pure Python
over untrusted bytes. In the API process a pathological file held one of the two ingest
workers for as long as it liked — a thread can't be stopped — and its parsing held the
GIL that question answering needs. In a child process it runs on its own interpreter,
its memory goes back to the system when it ends, and past the limit it is killed.

Children are forked from a ``forkserver`` that has already imported the parsers, so
each parse starts in milliseconds instead of re-importing them; ``fork`` from the API
process itself (threads, ONNX runtime) isn't safe. ``PARSE_TIMEOUT_SECONDS=0`` parses in
the API process with no limit (the tests do, to patch the parsers).
"""

from __future__ import annotations

import logging
import multiprocessing
import platform
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from multiprocessing.connection import Connection
from typing import Any, cast

from api.documents import (
    DocumentError,
    DocumentParseError,
    damaged_file_message,
    parse_document_bytes,
)
from api.parsers.common import DocumentSection, collect_parse_warnings
from api.settings import AppSettings

logger = logging.getLogger(__name__)


_context_lock = threading.Lock()
_context: Any = None


def _forkserver_context() -> Any:
    global _context
    with _context_lock:
        if _context is None:
            context = multiprocessing.get_context("forkserver")
            # Imported once, in the server every child forks from: the parsers import
            # their libraries lazily, which cost each child ~100-200 ms per library.
            # (An unavailable one is skipped. Never the OCR engine: forking after ONNX
            # Runtime starts its threads isn't safe.)
            context.set_forkserver_preload(
                ["api.documents", "pdfplumber", "docx", "openpyxl", "pptx", "bs4"]
            )
            _context = context
        return _context


def start_parse_server(settings: AppSettings) -> None:
    """Start the forkserver now (it imports the parsers), so the first upload after
    boot doesn't wait for it. Nothing when parsing runs in this process. Never raises:
    the first parse starts it otherwise."""

    if float(settings.parse_timeout_seconds) <= 0:
        return
    try:
        _forkserver_context()
        from multiprocessing import forkserver

        forkserver.ensure_running()
    except Exception:  # noqa: BLE001 - only a warmup
        logger.warning("Could not start the parse server at boot.", exc_info=True)


# A pathological PDF had pypdf log ten multi-kilobyte font dictionaries per parse.
_PARSER_LOGGERS = ("pypdf", "pdfminer")
_SAMPLE_CHARS = 200


class _CountingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.count = 0
        self.first = ""

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1
        if not self.first:
            self.first = record.getMessage()[:_SAMPLE_CHARS]


@contextmanager
def summarized_parser_warnings(filename: str) -> Iterator[None]:
    """Hold back the parser libraries' warnings while ``filename`` is parsed and log one
    line about them afterwards: how many, and the first (cut short)."""

    handler = _CountingHandler()
    saved = []
    for name in _PARSER_LOGGERS:
        library = logging.getLogger(name)
        saved.append((library, library.propagate))
        library.addHandler(handler)
        library.propagate = False
    try:
        yield
    finally:
        for library, propagate in saved:
            library.removeHandler(handler)
            library.propagate = propagate
        if handler.count:
            logger.warning(
                "Parsing %s: the parser reported %d problem(s) with the file; the first: %s",
                filename,
                handler.count,
                handler.first,
            )


class ParseInterruptedError(DocumentParseError):
    """The parse was stopped (PARSE_TIMEOUT_SECONDS) or its process died: not proof the
    file is bad — a load spike or a busy machine can cause either — so it is a transient
    failure (error type ``parse_timeout``), retried, not given up on."""


class ParseMemoryError(ParseInterruptedError):
    """The parse needed more memory than PARSE_MEMORY_LIMIT_MB allows: a limit the
    operator can raise, not proof the file is bad — so transient too (error type
    ``parse_memory``), retried once the limit is raised, not given up on."""


class ParseStoppedError(ParseInterruptedError):
    """Ctrl-C stopped the parser process along with the server."""


class ParseEnvironmentError(ParseInterruptedError):
    """The parser process failed on something other than the document — a full or
    unwritable temp directory, a missing module, a permission error. Not proof the file
    is bad, so transient (error type ``parse_failed``): the watcher, the re-indexer and
    the URL refresher retry it instead of giving the file up for good."""


# The address space OCR (the ocr extra: onnxruntime, OpenCV) maps to read a page,
# measured 3-4 GB on linux/arm64 at 2-8 CPUs: under a smaller PARSE_MEMORY_LIMIT_MB a
# scanned page hung until PARSE_TIMEOUT_SECONDS, or read as empty.
OCR_PARSE_MEMORY_MB = 4096


def _limit_memory(settings: AppSettings) -> None:
    """PARSE_MEMORY_LIMIT_MB in the parse child (Linux): an address-space cap, so a
    parser blowing up fails with MemoryError in the child instead of the container's
    OOM killer picking a process — possibly the API's, which holds the models."""

    if platform.system() != "Linux":
        return
    _kill_me_first()
    limit_mb = int(settings.parse_memory_limit_mb)
    if limit_mb <= 0:
        return
    import resource

    limit = limit_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _kill_me_first() -> None:
    """Make this parse child the OOM killer's first choice (Linux): it shares the API's
    memory cgroup, and without PARSE_MEMORY_LIMIT_MB a parser blowing up could get the
    API process (which holds the models) killed instead. Raising one's own score needs no
    privilege, even with every capability dropped."""

    try:
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as handle:
            handle.write("1000")
    except OSError:
        logger.debug("Could not raise the parse child's OOM score.", exc_info=True)


class ParsedSections(list[DocumentSection]):
    """A parse's sections, with what it left out or couldn't read (``warnings``: a cap
    reached, a page OCR failed on), for the job result."""

    def __init__(self, sections: list[DocumentSection], warnings: list[str] | None = None):
        super().__init__(sections)
        self.warnings = list(warnings or [])


# How much text a parse may render per byte of the file, past a floor every file gets.
# A table repeats its header on every row and JSON its key path on every leaf, so a 1 MB
# CSV with a 64 KB header cell rendered ~1 GB, sent whole to the API process (measured
# in pass 36: real documents 1.1-1.9x, a 50-column sparse CSV 15x, that CSV 1885x).
PARSE_OUTPUT_RATIO = 32
PARSE_OUTPUT_FLOOR_BYTES = 64 * 1024 * 1024


class ParseOutputTooLargeError(DocumentParseError):
    """A file whose text is far larger than the file (a header or key repeated on every
    row): refused, never retried."""


def check_output_size(filename: str, content_bytes: int, sections: list[DocumentSection]) -> None:
    """Refuse a parse whose text exceeds PARSE_OUTPUT_RATIO times the file's size (and
    PARSE_OUTPUT_FLOOR_BYTES)."""

    limit = max(PARSE_OUTPUT_RATIO * content_bytes, PARSE_OUTPUT_FLOOR_BYTES)
    total = 0
    for section in sections:
        total += len(section.text) + len(section.section)
        if total > limit:
            raise ParseOutputTooLargeError(
                f"'{filename}' expands to more than {limit // (1024 * 1024)} MB of text "
                f"({PARSE_OUTPUT_RATIO}x its size), usually a very long table header or "
                "key repeated on every row. Shorten the header or split the file."
            )


def _parse(filename: str, content: bytes, settings: AppSettings) -> ParsedSections:
    with summarized_parser_warnings(filename), collect_parse_warnings() as warnings:
        sections = parse_document_bytes(filename, content, settings)
    check_output_size(filename, len(content), sections)
    return ParsedSections(sections, warnings)


def _parse_in_child(
    connection: Connection, filename: str, content: bytes, settings: AppSettings
) -> None:
    _work_in_child(_parsed, connection, filename, content, settings)


def _parsed(filename: str, content: bytes, settings: AppSettings) -> object:
    parsed = _parse(filename, content, settings)
    # Plain values across the pipe: the sections and the warnings.
    return list(parsed), parsed.warnings


def _work_in_child(
    work: Callable[[str, bytes, AppSettings], object],
    connection: Connection,
    filename: str,
    content: bytes,
    settings: AppSettings,
) -> None:
    """The child's whole life: ``work`` done on the file, and its result (or what went
    wrong) sent back."""

    if multiprocessing.parent_process() is not None:
        # Ctrl-C reaches the child too. It ends by the signal, which its exit code then
        # says, not by a KeyboardInterrupt some parser may catch.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        # The child starts with no logging set up: its warnings bypassed LOG_FORMAT=json
        # and LOG_LEVEL.
        from api.logging_config import configure_logging

        configure_logging(settings.log_level, settings.log_format)
    except Exception:  # noqa: BLE001, S110 - logging is no reason to fail a parse
        pass
    try:
        _limit_memory(settings)
    except Exception:  # noqa: BLE001, S110 - parse without the cap rather than not at all
        pass
    try:
        result: tuple[str, object] = ("ok", work(filename, content, settings))
    except DocumentError as exc:
        result = ("document_error", exc)
    except MemoryError:
        result = ("memory", None)
    except (OSError, ImportError) as exc:
        # The process's surroundings (a full temp directory, a missing module).
        result = ("error", f"{type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - a parser tripping over this file's content
        result = ("parser_fault", f"{type(exc).__name__}: {exc}")
    except BaseException as exc:  # noqa: BLE001 - reported to the parent, never raised here
        result = ("error", f"{type(exc).__name__}: {exc}")
    try:
        connection.send(result)
    except Exception as exc:  # noqa: BLE001 - an unpicklable exception or result
        connection.send(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        connection.close()


def parse_with_limit(
    filename: str,
    content: bytes,
    settings: AppSettings,
    *,
    _target: Callable[[Connection, str, bytes, AppSettings], None] = _parse_in_child,
) -> ParsedSections:
    """``parse_document_bytes`` in a child process that is killed after
    ``settings.parse_timeout_seconds``; in this process when that is 0.

    ``_target`` is the child's entry point (tests swap in one that crashes)."""

    if float(settings.parse_timeout_seconds) <= 0:
        return _parse(filename, content, settings)
    payload = _in_child(_target, filename, content, settings)
    if isinstance(payload, tuple) and len(payload) == 2:
        sections, warnings = payload
        return ParsedSections(list(sections), [str(warning) for warning in warnings])
    if isinstance(payload, list):  # a child that sends sections only
        return ParsedSections(payload)
    raise ParseEnvironmentError(f"Could not read '{filename}' (a server-side problem).")


def read_with_limit[T](
    work: Callable[[str, bytes, AppSettings], T],
    filename: str,
    content: bytes,
    settings: AppSettings,
) -> T:
    """``work`` (a module's function, or a ``partial`` of one) done on a document's bytes
    under a parse's limits: in a child process, stopped after PARSE_TIMEOUT_SECONDS."""

    if float(settings.parse_timeout_seconds) <= 0:
        return work(filename, content, settings)
    return cast(T, _in_child(partial(_work_in_child, work), filename, content, settings))


def _in_child(
    target: Callable[[Connection, str, bytes, AppSettings], None],
    filename: str,
    content: bytes,
    settings: AppSettings,
) -> object:
    """What ``target`` sends back from its child process; its failure raised here."""

    timeout = float(settings.parse_timeout_seconds)
    context = _forkserver_context()
    receiver, sender = context.Pipe(duplex=False)
    try:
        process = context.Process(
            target=target,
            args=(sender, filename, content, settings),
            name="docrag-parse",
            daemon=True,
        )
        process.start()
    except BaseException:
        # No child (the forkserver died, or no file descriptors left): nothing else
        # would close the pipe.
        receiver.close()
        sender.close()
        raise
    sender.close()  # the child holds the only writing end now
    try:
        if not receiver.poll(timeout):
            raise ParseInterruptedError(
                f"Reading '{filename}' took longer than PARSE_TIMEOUT_SECONDS "
                f"({timeout:g} s) and was stopped. If the file is valid, raise the limit."
            )
        try:
            status, payload = receiver.recv()
        except EOFError:
            # The child died without a word: killed for memory, or a crash in native code.
            process.join(timeout=5)  # for its exit code
            if process.exitcode == -signal.SIGINT:
                raise ParseStoppedError(
                    f"Reading '{filename}' was stopped along with the server."
                ) from None
            raise ParseInterruptedError(
                f"Reading '{filename}' failed: the parser process exited unexpectedly "
                f"(exit code {process.exitcode})."
            ) from None
    finally:
        receiver.close()
        if process.is_alive():
            process.kill()
        process.join(timeout=5)
    if status == "ok":
        return payload
    if status == "document_error" and isinstance(payload, DocumentError):
        raise payload
    if status == "memory":
        raise ParseMemoryError(
            f"Reading '{filename}' needed more memory than PARSE_MEMORY_LIMIT_MB "
            f"({settings.parse_memory_limit_mb} MB) allows."
        )
    logger.warning("Parsing %s failed in the parser process: %s", filename, payload)
    if status == "parser_fault":
        # A parser broke on this file's content (an IndexError deep in a PDF or DOCX
        # library): the same bytes break it again, so it is the document's fault and
        # permanent — the watcher and the re-indexer used to retry it for ever.
        raise DocumentParseError(damaged_file_message(filename))
    # What is left is the process's environment (an OSError, a missing module).
    raise ParseEnvironmentError(f"Could not read '{filename}' (a server-side problem).")

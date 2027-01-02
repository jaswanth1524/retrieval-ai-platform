"""A small synchronous client for the DocRAG REST API (shared by the CLI and MCP server)."""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import ipaddress
import json
import math
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote, urlencode

import httpx

DEFAULT_URL = "http://127.0.0.1:8000"
# A summary or a whole-corpus question on a local model takes minutes; the stream sends
# a keepalive every 15 s, so this only bounds a server that went silent.
READ_TIMEOUT_SECONDS = 120.0
# Uploads that meet a full indexing queue (503 + Retry-After) wait and try again, as
# the web UI does.
UPLOAD_MAX_ATTEMPTS = 40
# A question, summary or search turned away with a 429 (every question slot taken, or
# RATE_LIMIT_PER_MINUTE) is tried again this many times in all, after Retry-After.
BUSY_MAX_ATTEMPTS = 4
JOB_POLL_SECONDS = 1.0
# Job states after which a job never changes; "unknown" is this client's own, for a job
# the server no longer knows (evicted from its job store, or the server restarted).
FINISHED_JOB_STATES = ("done", "failed", "unknown")
# History the server takes (REQUEST_HISTORY_MAX_MESSAGES and _MESSAGE_MAX_CHARS in
# api/schemas), and the total the web UI keeps it to (useChat.buildHistory).
HISTORY_MAX_MESSAGES = 12
HISTORY_MESSAGE_MAX_CHARS = 4000
HISTORY_CHAR_BUDGET = 8000
# A poll that fails this many times in a row (the server unreachable, a 5xx or a
# 429) ends the wait as "unknown"; fewer are a blip, and the job goes on on the server.
JOB_POLL_MAX_FAILURES = 3
# An upload's job goes on after a restart, which loads the models first: about two minutes.
UPLOAD_POLL_MAX_FAILURES = 120
# `index_files` keeps at most this many uploads indexing at once: enough to keep the
# server's ingest workers busy, well under its job retention (INGEST_JOBS_MAX_RETAINED,
# 50 by default — a finished job is evicted past it, and would read as unknown) and its
# in-flight cap (an upload past it waits on a 503).
INGEST_WINDOW = 8
# Name and hash pairs per POST /documents/missing (the server takes 2000).
MISSING_BATCH = 1000


class Cancelled(Exception):
    """``should_stop`` asked a stream to stop (an MCP tool call was cancelled). The
    connection is closed, which stops the answer on the server and frees its slot."""


def _clip_message(content: str, max_chars: int = HISTORY_MESSAGE_MAX_CHARS) -> str:
    """``content`` cut to ``max_chars`` (the "…" included) at a word when one is near."""

    if len(content) <= max_chars:
        return content
    budget = max_chars - 1
    hard = content[:budget]
    last_break = hard.rfind(" ")
    cut = hard[:last_break] if last_break >= budget - int(max_chars * 0.12) else hard
    return cut.rstrip() + "…"


def trim_history(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Conversation history the server accepts, kept as the web UI keeps it: user and
    assistant messages with text, the last ``HISTORY_MAX_MESSAGES``, each cut at a word
    to ``HISTORY_MESSAGE_MAX_CHARS``, the newest within ``HISTORY_CHAR_BUDGET``, and
    starting on a question. An agent passing back a whole earlier answer, sources and
    quotes included, no longer gets a 422."""

    turns = [
        {"role": str(message["role"]), "content": str(message.get("content", ""))}
        for message in messages
        if isinstance(message, dict)
        and message.get("role") in ("user", "assistant")
        and str(message.get("content", "")).strip()
    ][-HISTORY_MAX_MESSAGES:]
    kept: list[dict[str, str]] = []
    used = 0
    for turn in reversed(turns):
        content = _clip_message(turn["content"])
        used += len(content)
        if used > HISTORY_CHAR_BUDGET and kept:
            break
        kept.insert(0, {"role": turn["role"], "content": content})
    while kept and kept[0]["role"] == "assistant":
        kept.pop(0)
    return kept


class DocragError(RuntimeError):
    """The server refused a request, or could not be reached; ``str()`` says why."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _transient(exc: DocragError) -> bool:
    """A failure that may pass on its own (a restart, a dropped connection, a limit)."""

    status = exc.status_code
    return status is None or status in (408, 429) or status >= 500


@dataclass(frozen=True)
class StreamResult:
    """A finished streamed answer: the ``done`` frame, plus any ``followups``."""

    done: dict[str, Any]
    followups: list[str]


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text.strip() or response.reason_phrase
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):  # FastAPI validation errors
        return "; ".join(str(item.get("msg", item)) for item in detail if isinstance(item, dict))
    return str(detail) if detail else response.reason_phrase


def upload_bound(value: str, *, end_of_day: bool = False) -> float:
    """An upload-date bound as Unix seconds: an ISO date or date-time, local time when it
    names no zone. A bare date as the upper bound means through that whole day (the
    server's ``uploaded_before`` includes its value), as the web UI reads it: its
    midnight would leave out every document uploaded that day. ValueError if it isn't
    one."""

    text = value.strip()
    moment = datetime.datetime.fromisoformat(text)
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return moment.timestamp()  # a date-time: exactly that moment
    return moment.timestamp() + (86_399 if end_of_day else 0)


# The longest a Retry-After is waited out: a proxy's "86400" kept the CLI (or an MCP
# client) asleep for a day.
MAX_RETRY_AFTER_SECONDS = 300.0


def _retry_after(response: httpx.Response, default: float = 5.0) -> float:
    try:
        value = float(response.headers.get("Retry-After", default))
    except ValueError:
        return default
    if not math.isfinite(value):  # "nan" and "inf" parse, and time.sleep raises on them
        return default
    return min(max(value, 0.0), MAX_RETRY_AFTER_SECONDS)


def _response_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:  # a proxy's HTML page, a truncated body
        raise DocragError(
            f"The server sent a response that is not JSON (HTTP {response.status_code}); "
            "is the URL a DocRAG server?"
        ) from exc


def _event(data: list[str]) -> dict[str, Any]:
    try:
        event = json.loads("\n".join(data))
    except ValueError as exc:
        raise DocragError("The server sent a malformed stream frame.") from exc
    if not isinstance(event, dict):
        raise DocragError("The server sent a malformed stream frame.")
    return event


def sse_events(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    """JSON events from an SSE body, by the SSE rules: ``data:`` lines (optional space,
    several per event) joined until a blank line; comments (``: ping``) ignored. A frame
    that is not a JSON object raises :class:`DocragError`."""

    data: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r")
        if not line:
            if data:
                yield _event(data)
                data = []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if field == "data":
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        yield _event(data)


# The server's drill budget (600 s) and room for its reply.
DRILL_READ_TIMEOUT_SECONDS = 660.0


def _batch_body(
    questions: list[str],
    filenames: list[str] | None,
    tags: list[str] | None,
    provider: str | None,
    options: dict[str, Any] | None,
) -> dict[str, Any]:
    """What a batch asks, answered at once or in the background."""

    body: dict[str, Any] = {"questions": questions}
    if filenames:
        body["filenames"] = filenames
    if tags:
        body["tags"] = tags
    if provider:
        body["llm_provider"] = provider
    body.update({k: v for k, v in (options or {}).items() if v is not None})
    return body


def calculated_text(source: dict[str, Any]) -> str:
    """ " · Calculated: ..." for a source whose figure was worked out over its sheet (it
    stands in none of the passage's rows), else nothing."""

    calculation = source.get("calculation")
    text = calculation.get("text") if isinstance(calculation, dict) else None
    return f" · Calculated: {text}" if text else ""


def register_text(done: Mapping[str, Any]) -> str:
    """What a register said on the question (an answer's ``register_use``), or nothing."""

    register = done.get("register_use")
    return str(register.get("text") or "") if isinstance(register, dict) else ""


def is_half_character(exc: UnicodeEncodeError) -> bool:
    """Whether ``exc`` is about a lone surrogate (an emoji cut in two, a name that isn't
    UTF-8), rather than an ASCII-only place given an ordinary letter (a key in a header)."""

    return "\ud800" <= exc.object[exc.start] <= "\udfff"


def _sendable(name: str) -> str:
    """``name``; a DocragError when it isn't UTF-8 (possible on Linux), which no request
    can carry: the traceback ended a whole folder's upload."""

    try:
        name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DocragError("its name is not valid UTF-8; rename it") from exc
    return name


def _register_view(filters: Sequence[str], sort: str | None, descending: bool) -> dict[str, Any]:
    view: dict[str, Any] = {"filter": list(filters)} if filters else {}
    if sort:
        view["sort"] = sort
        if descending:
            view["descending"] = "true"
    return view


class DocragClient:
    """Thin wrapper over the endpoints the CLI and the MCP server use."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        workspace: str | None = None,
    ) -> None:
        url = (base_url or os.environ.get("DOCRAG_URL") or DEFAULT_URL).rstrip("/")
        try:
            httpx.URL(url)
        except httpx.InvalidURL as exc:  # a mistyped port, say: not an httpx.HTTPError
            raise DocragError(f"{url!r} is not a server URL: {exc}") from exc
        key = api_key if api_key is not None else os.environ.get("DOCRAG_API_KEY", "")
        # Sent per request, not set on the client, so an injected client (tests pass the
        # app's own TestClient) gets it too without being changed.
        self._headers = {"X-API-Key": key} if key else {}
        if key:
            _warn_if_plain_http(url)
        # The workspace to work in (WORKSPACES_ENABLED); none is the default workspace.
        space = workspace if workspace is not None else os.environ.get("DOCRAG_WORKSPACE", "")
        self.workspace = ""
        self.use_workspace(space)
        self._owns_http = http is None
        self._http = http or httpx.Client(
            base_url=url,
            timeout=httpx.Timeout(30.0, read=READ_TIMEOUT_SECONDS),
            transport=transport,
        )
        self._sleep = sleep
        self._clock = clock
        self._poll_failures: dict[str, int] = {}

    def use_workspace(self, name: str) -> None:
        """Work in workspace ``name`` from now on ("" or "default" is the default one)."""

        space = "" if name in ("", "default") else name
        if not space.isascii():  # no header can carry it, and no workspace has it
            raise DocragError(f"No workspace '{space}': names are a-z, 0-9 and hyphens.")
        if space:
            self._headers["X-Workspace"] = space
        else:
            self._headers.pop("X-Workspace", None)
        self.workspace = space

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> DocragClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _unreachable(self, exc: httpx.HTTPError) -> DocragError:
        return DocragError(f"Cannot reach DocRAG at {self._http.base_url}: {exc}")

    def _request(
        self, method: str, path: str, *, attempts: int = 1, **kwargs: Any
    ) -> httpx.Response:
        """One request; a 429 is tried again after Retry-After, ``attempts`` times in all
        (only for bodies that can be sent twice)."""

        for attempt in range(attempts):
            try:
                response = self._http.request(method, path, headers=self._headers, **kwargs)
            except httpx.HTTPError as exc:
                raise self._unreachable(exc) from exc
            if response.status_code == 429 and attempt + 1 < attempts:
                self._sleep(_retry_after(response))
                continue
            break
        if response.status_code >= 400:
            raise DocragError(_detail(response), response.status_code)
        return response

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        return _response_json(self._request(method, path, **kwargs))

    # -- reads -------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", "/health")
        return result

    def require_feature(self, feature: str, what: str) -> None:
        """Refuse ``what`` against a server whose /health doesn't list ``feature``. An
        older one ignores a parameter it doesn't know: a "dry run" restored for real."""

        if feature not in (self.health().get("features") or []):
            raise DocragError(
                f"This server doesn't support {what}; upgrade it (its /health lists no "
                f"'{feature}' feature). Nothing was sent."
            )

    def readiness(self) -> dict[str, Any]:
        """``GET /health/ready``: Qdrant, the generation provider, each model and the
        index, whether ready (200) or degraded (503, with the same body)."""

        try:
            response = self._http.request("GET", "/health/ready", headers=self._headers)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code not in (200, 503):
            raise DocragError(_detail(response), response.status_code)
        result: dict[str, Any] = _response_json(response)
        return result

    def traces(self, statuses: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Recent question traces, newest first (one line each); with ``statuses``
        only those answered that way (answered, uncited, insufficient_context,
        no_context)."""

        params = [("answer_status", status) for status in statuses]
        result: dict[str, Any] = self._json("GET", "/traces", params=params or None)
        return list(result.get("traces", []))

    def trace(self, trace_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", f"/traces/{_quote(trace_id)}")
        return result

    def score_report(self) -> dict[str, Any]:
        """Best rerank scores of answered against unanswered questions, and a suggested
        RERANK_MIN_SCORE when there are enough of both."""

        result: dict[str, Any] = self._json("GET", "/traces/score-report")
        return result

    def ask_batch(
        self,
        questions: list[str],
        *,
        filenames: list[str] | None = None,
        tags: list[str] | None = None,
        provider: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """``POST /questions/batch``: each question's answer (or error), in order."""

        body = _batch_body(questions, filenames, tags, provider, options)
        # No read limit: the server answers nothing until every question is done
        # (minutes each on a local model). A 429 comes before any is answered.
        result: dict[str, Any] = self._json(
            "POST",
            "/questions/batch",
            json=body,
            attempts=BUSY_MAX_ATTEMPTS,
            timeout=httpx.Timeout(30.0, read=None),
        )
        return list(result.get("answers", []))

    def start_batch_job(
        self,
        questions: list[str],
        *,
        filenames: list[str] | None = None,
        tags: list[str] | None = None,
        provider: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``POST /questions/batch/jobs``: the same batch answered in the background;
        its ``batch_id`` to follow with ``batch_job``."""

        body = _batch_body(questions, filenames, tags, provider, options)
        result: dict[str, Any] = self._json(
            "POST", "/questions/batch/jobs", json=body, attempts=BUSY_MAX_ATTEMPTS
        )
        return result

    def batch_job(self, batch_id: str) -> dict[str, Any]:
        """``GET /questions/batch/jobs/{id}``: its state and the answers so far."""

        result: dict[str, Any] = self._json("GET", f"/questions/batch/jobs/{_quote(batch_id)}")
        return result

    def cancel_batch_job(self, batch_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            "POST", f"/questions/batch/jobs/{_quote(batch_id)}/cancel"
        )
        return result

    def start_extraction(
        self, fields: list[dict[str, str]], filenames: list[str]
    ) -> dict[str, Any]:
        """``POST /extractions``: ``fields`` (name, description) read out of each of
        ``filenames`` in the background; its ``extraction_id`` to follow."""

        result: dict[str, Any] = self._json(
            "POST", "/extractions", json={"fields": fields, "filenames": filenames}
        )
        return result

    def extraction(self, extraction_id: str) -> dict[str, Any]:
        """``GET /extractions/{id}``: its state and the rows so far."""

        result: dict[str, Any] = self._json("GET", f"/extractions/{_quote(extraction_id)}")
        return result

    def cancel_extraction(self, extraction_id: str) -> dict[str, Any]:
        """``POST /extractions/{id}/cancel``: stop before its next document."""

        result: dict[str, Any] = self._json("POST", f"/extractions/{_quote(extraction_id)}/cancel")
        return result

    def calibrate(self, *, apply: bool = False, labels: str = "model") -> dict[str, Any]:
        """``POST /admin/calibrate``: this workspace's suggested RERANK_MIN_SCORE, made its
        own with ``apply``."""

        result: dict[str, Any] = self._json(
            "POST", "/admin/calibrate", json={"apply": apply, "labels": labels}
        )
        return result

    def trace_diff(self, trace_id: str, other_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            "GET", f"/traces/{_quote(trace_id)}/diff/{_quote(other_id)}"
        )
        return result

    def rerun_trace(self, trace_id: str, overrides: dict[str, Any]) -> dict[str, Any]:
        """A traced question searched again under other ranking settings (no LLM call)."""

        result: dict[str, Any] = self._json(
            "POST", f"/traces/{_quote(trace_id)}/rerun", json=overrides
        )
        return result

    def trace_what_if(self, body: dict[str, Any]) -> dict[str, Any]:
        """The latest traced questions searched again under other ranking settings: how
        many would be answered (POST /traces/what-if; no LLM call, nothing stored)."""

        result: dict[str, Any] = self._json("POST", "/traces/what-if", json=body)
        return result

    def feedback(self, limit: int = 100) -> list[dict[str, Any]]:
        """Recorded answer ratings, newest first (FEEDBACK_ENABLED, full key)."""

        result: dict[str, Any] = self._json("GET", "/feedback", params={"limit": limit})
        return list(result.get("feedback", []))

    def config(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", "/config")
        return result

    def documents(self, **params: Any) -> dict[str, Any]:
        """The listing; ``limit``/``cursor``/``prefix``/``tag`` ask for one page of it."""

        result: dict[str, Any] = self._json("GET", "/documents", params=params or None)
        return result

    def duplicates(self) -> dict[str, Any]:
        """``GET /documents/duplicates``: groups of documents holding identical bytes."""

        result: dict[str, Any] = self._json("GET", "/documents/duplicates")
        return result

    def missing(self, documents: list[tuple[str, str]]) -> list[str]:
        """``POST /documents/missing``: the names (of at most ``MISSING_BATCH`` name and
        SHA-256 pairs) that aren't indexed with exactly those bytes."""

        result: dict[str, Any] = self._json(
            "POST",
            "/documents/missing",
            json={"documents": [{"name": name, "sha256": digest} for name, digest in documents]},
        )
        return list(result.get("missing", []))

    def content(self, filename: str, **params: Any) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            "GET", f"/documents/{_quote_name(filename)}/content", params=params
        )
        return result

    def search(
        self,
        query: str,
        filenames: list[str] | None = None,
        top_k: int | None = None,
        tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = self.search_response(query, filenames, top_k, tags)[
            "results"
        ]
        return results

    def verify(
        self, text: str, filenames: list[str] | None = None, tags: list[str] | None = None
    ) -> dict[str, Any]:
        """Each sentence of ``text`` checked against the documents (no LLM)."""

        body: dict[str, Any] = {"text": text}
        if filenames:
            body["filenames"] = filenames
        if tags:
            body["tags"] = tags
        result: dict[str, Any] = self._json("POST", "/questions/verify", json=body)
        return result

    def search_response(
        self,
        query: str,
        filenames: list[str] | None = None,
        top_k: int | None = None,
        tags: list[str] | None = None,
        options: Mapping[str, Any] | None = None,
        history: Sequence[Mapping[str, str]] | None = None,
    ) -> dict[str, Any]:
        """The whole ``POST /search`` response: ``results`` and ``weak_matches`` (none
        cleared the relevance bar; these are the closest). ``options``: narrowing
        fields (``page_min``, ``section``, ``exclude_chunk_ids``, ``uploaded_after``…).
        ``history``: a follow-up's conversation (the server rewrites the query first)."""

        body: dict[str, Any] = {
            key: value for key, value in (options or {}).items() if value not in (None, "", [])
        }
        body["query"] = query
        if filenames:
            body["filenames"] = filenames
        if tags:
            body["tags"] = tags
        if top_k:
            body["rerank_top_k"] = top_k
        if history:
            body["history"] = [dict(message) for message in history]
        response: dict[str, Any] = self._json(
            "POST", "/search", json=body, attempts=BUSY_MAX_ATTEMPTS
        )
        return response

    # -- answers -----------------------------------------------------------------------

    def ask(
        self,
        question: str,
        filenames: list[str] | None = None,
        provider: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        tags: list[str] | None = None,
        history: list[dict[str, str]] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> StreamResult:
        """``history``: the conversation so far ({role: user|assistant, content}),
        oldest first, so a follow-up ("and for contractors?") is read with it.

        ``options``: more request fields — narrowing (``page_min``, ``page_max``,
        ``section``, ``exclude_filenames``, ``chunk_ids``) and ``answer_format`` /
        ``answer_language``; None and empty values are left out."""

        body: dict[str, Any] = {
            key: value for key, value in (options or {}).items() if value not in (None, "", [])
        }
        body["question"] = question
        trimmed = trim_history(history or [])
        if trimmed:
            body["history"] = trimmed
        if filenames:
            body["filenames"] = filenames
        if tags:
            body["tags"] = tags
        if provider:
            body["llm_provider"] = provider
        return self._stream("/questions/stream", body, on_delta, on_stage, should_stop)

    def summarize(
        self,
        filenames: list[str],
        instruction: str | None = None,
        provider: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        *,
        page_min: int | None = None,
        page_max: int | None = None,
        section: str | None = None,
    ) -> StreamResult:
        """One document summarized (only ``page_min``-``page_max`` or ``section`` of it
        when given), two compared, or one brief across more."""

        body: dict[str, Any] = {
            # One document: a summary; two: a comparison; more: one brief across them.
            "mode": {1: "summarize", 2: "compare"}.get(len(filenames), "brief"),
            "filenames": filenames,
        }
        if instruction:
            body["instruction"] = instruction
        if provider:
            body["llm_provider"] = provider
        for key, value in (("page_min", page_min), ("page_max", page_max), ("section", section)):
            if value is not None:
                body[key] = value
        return self._stream("/questions/summary/stream", body, on_delta, on_stage, should_stop)

    def continue_answer(
        self,
        trace_id: str,
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> StreamResult:
        """``POST /questions/continue``: the rest of an answer cut off at the output
        limit; ``done`` carries the whole answer."""

        return self._stream(
            "/questions/continue", {"trace_id": trace_id}, on_delta, on_stage, should_stop
        )

    def rate(
        self,
        question: str,
        answer: str,
        rating: str,
        *,
        trace_id: str | None = None,
        cited_filenames: Sequence[str] = (),
        citation_source_number: int | None = None,
        kind: str = "question",
    ) -> dict[str, Any]:
        """``POST /feedback``: a thumbs up or down for an answer (FEEDBACK_ENABLED)."""

        body: dict[str, Any] = {
            "question": question[:4000],
            "answer_excerpt": answer[:2000] or "(empty)",
            "rating": rating,
            "kind": kind,
            "cited_filenames": list(cited_filenames)[:50],
        }
        if trace_id:
            body["trace_id"] = trace_id
        if citation_source_number is not None:
            body["citation_source_number"] = citation_source_number
        result: dict[str, Any] = self._json("POST", "/feedback", json=body)
        return result

    def _stream(
        self,
        path: str,
        body: dict[str, Any],
        on_delta: Callable[[str], None] | None,
        on_stage: Callable[[dict[str, Any]], None] | None,
        should_stop: Callable[[], bool] | None = None,
    ) -> StreamResult:
        """Read one SSE answer. ``should_stop`` is checked on every line the server
        sends — keepalive comments too, every 15 s while it retrieves or the model
        thinks — so a cancelled caller is let go within that, not when the answer ends.
        """

        done: dict[str, Any] | None = None
        followups: list[str] = []
        for attempt in range(BUSY_MAX_ATTEMPTS):
            try:
                with self._http.stream("POST", path, json=body, headers=self._headers) as response:
                    if response.status_code == 429 and attempt + 1 < BUSY_MAX_ATTEMPTS:
                        # Turned away before the stream began (no slot, rate limit).
                        response.read()
                        self._sleep(_retry_after(response))
                        continue
                    if response.status_code >= 400:
                        response.read()
                        raise DocragError(_detail(response), response.status_code)
                    lines = response.iter_lines()
                    if should_stop is not None:
                        lines = _until(lines, should_stop)
                    for event in sse_events(lines):
                        kind = event.get("type")
                        if kind == "delta" and on_delta is not None:
                            on_delta(str(event.get("text", "")))
                        elif kind == "stage" and on_stage is not None:
                            on_stage(event)
                        elif kind == "done":
                            done = event
                        elif kind == "followups":
                            questions = event.get("questions", [])
                            if isinstance(questions, list):
                                followups = [q for q in questions if isinstance(q, str)]
                        elif kind == "error":
                            if done is not None:
                                break  # the answer is complete; only the follow-ups failed
                            raise DocragError(str(event.get("detail", "The answer failed.")))
            except httpx.HTTPError as exc:
                # After `done` the answer is whole: a reset while follow-ups were still
                # being written loses only those (the web UI's sawDone guard).
                if done is None:
                    raise self._unreachable(exc) from exc
            except DocragError:
                if done is None:
                    raise
            break
        if done is None:
            raise DocragError("The stream ended before the answer finished.")
        return StreamResult(done, followups)

    # -- changes -----------------------------------------------------------------------

    def upload(
        self,
        path: Path,
        *,
        deadline: float | None = None,
        tags: Sequence[str] = (),
        name: str | None = None,
        if_absent: bool = False,
    ) -> dict[str, Any]:
        """Upload one file (with ``tags``); waits out a full indexing queue (503) or a
        rate limit (429), each with its Retry-After — but not past ``deadline`` (this
        client's clock). ``if_absent``: refused (409) when the name is indexed."""

        filename = _sendable(path.name)
        stored_as = _sendable(name or filename)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise DocragError(f"Cannot read {path}: {exc.strerror or exc}") from exc
        # The name is always sent: httpx percent-encodes a quote in the file's own name,
        # and it was stored as %22. It may carry folders.
        file = (filename, content, "application/octet-stream")
        return self._post_document(file, stored_as, tags, if_absent, deadline)

    def _post_document(
        self,
        file: tuple[str, bytes, str],
        name: str,
        tags: Sequence[str],
        if_absent: bool,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """``POST /documents``, waiting out a full indexing queue (503) or a rate limit
        (429), but not past ``deadline``."""

        for attempt in range(UPLOAD_MAX_ATTEMPTS):
            try:
                response = self._http.post(
                    "/documents",
                    files={"file": file},
                    data={
                        **({"tags": list(tags)} if tags else {}),
                        "name": name,
                        **({"if_absent": "true"} if if_absent else {}),
                    },
                    headers=self._headers,
                )
            except httpx.HTTPError as exc:
                raise self._unreachable(exc) from exc
            if response.status_code in (429, 503) and attempt + 1 < UPLOAD_MAX_ATTEMPTS:
                wait = _retry_after(response)
                if deadline is not None and self._clock() + wait > deadline:
                    raise DocragError(
                        f"{_detail(response)} (still, when the wait ended)",
                        response.status_code,
                    )
                self._sleep(wait)
                continue
            if response.status_code >= 400:
                raise DocragError(_detail(response), response.status_code)
            result: dict[str, Any] = _response_json(response)
            return result
        raise DocragError("The indexing queue stayed full.")  # pragma: no cover

    def upload_text(
        self, name: str, text: str, *, tags: Sequence[str] = (), if_absent: bool = False
    ) -> dict[str, Any]:
        """Index ``text`` as a document named ``name`` (a note), as an upload would.
        ``if_absent``: the server refuses (409) when the name is indexed already."""

        file = (name.rsplit("/", 1)[-1], text.encode("utf-8"), "text/markdown")
        return self._post_document(file, name, tags, if_absent)

    def add_sitemap(
        self,
        url: str,
        *,
        tags: Sequence[str] = (),
        refresh_minutes: int | None = None,
        max_pages: int | None = None,
        same_host: bool = True,
        folder: str | None = None,
        dry_run: bool = False,
        same_host_redirects: bool = False,
    ) -> dict[str, Any]:
        """Have the server add the pages a sitemap or feed lists (fetched and queued in
        the background; the pages it is adding are returned). ``dry_run``: only what
        each page would be (``pages``). ``same_host_redirects``: no fetch follows a
        redirect to another host."""

        body: dict[str, Any] = {"url": url, "same_host": same_host}
        if same_host_redirects:
            body["same_host_redirects"] = True
        if dry_run:
            body["dry_run"] = True
        if tags:
            body["tags"] = list(tags)
        if refresh_minutes is not None:
            body["refresh_minutes"] = refresh_minutes
        if max_pages is not None:
            body["max_pages"] = max_pages
        if folder:
            body["folder"] = folder
        result: dict[str, Any] = self._json(
            "POST", "/documents/from-sitemap", json=body, attempts=BUSY_MAX_ATTEMPTS
        )
        return result

    def sitemap_import(self, import_id: str) -> dict[str, Any]:
        """A sitemap import's progress (GET /documents/sitemap-imports/{id})."""

        result: dict[str, Any] = self._json(
            "GET", f"/documents/sitemap-imports/{_quote(import_id)}"
        )
        return result

    def wait_for_sitemap_import(
        self, import_id: str, *, timeout: float | None = None, poll_seconds: float = 2.0
    ) -> dict[str, Any]:
        """Poll a sitemap import until it has gone through every page (or ``timeout``
        seconds pass: its status as it is then)."""

        deadline = None if timeout is None else self._clock() + timeout
        failures = 0
        status: dict[str, Any] = {}
        while True:
            try:
                status = self.sitemap_import(import_id)
                failures = 0
            except DocragError as exc:
                # A restart or a dropped connection: asked again, as a job's poll is.
                failures += 1
                if not _transient(exc) or failures >= JOB_POLL_MAX_FAILURES:
                    raise
                self._sleep(poll_seconds)
                continue
            if status.get("finished_at") is not None:
                return status
            if deadline is not None and self._clock() >= deadline:
                return status
            self._sleep(poll_seconds)

    def upload_archive(
        self,
        path: Path,
        *,
        tags: Sequence[str] = (),
        background: bool = False,
        keep_paths: bool = False,
    ) -> dict[str, Any]:
        """A zip of documents, each indexed as its own (POST /documents/archive); with
        ``background`` the server queues every document as room frees and returns an
        ``import_id`` (``wait_for_import``). ``keep_paths``: named by their path in the
        zip, not their base name."""

        filename = _sendable(path.name)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise DocragError(f"Cannot read {path}: {exc.strerror or exc}") from exc
        # Bytes, not a handle: a busy server (429/503) is asked again, from the start.
        result: dict[str, Any] = self._json(
            "POST",
            "/documents/archive",
            files={"file": (filename, content, "application/zip")},
            data={
                **({"tags": list(tags)} if tags else {}),
                **({"background": "true"} if background else {}),
                **({"keep_paths": "true"} if keep_paths else {}),
            }
            or None,
            attempts=BUSY_MAX_ATTEMPTS,
        )
        return result

    def upload_url(
        self,
        url: str,
        filename: str | None = None,
        *,
        tags: Sequence[str] = (),
        refresh_minutes: int | None = None,
        replace: bool = False,
        folder: str | None = None,
        same_host_redirects: bool = False,
    ) -> dict[str, Any]:
        """Have the server fetch and index ``url`` (URL_INGEST_ENABLED), with ``tags``,
        and checked again every ``refresh_minutes`` (0 = never; None = the server's).
        ``replace``: a document of that name from another source is replaced (the
        server refuses it otherwise). ``same_host_redirects``: the fetch follows no
        redirect to another host."""

        body: dict[str, Any] = {"url": url}
        if same_host_redirects:
            body["same_host_redirects"] = True
        if replace:
            body["replace"] = True
        if filename:
            body["filename"] = filename
        if tags:
            body["tags"] = list(tags)
        if refresh_minutes is not None:
            body["refresh_minutes"] = refresh_minutes
        if folder:
            body["folder"] = folder
        result: dict[str, Any] = self._json(
            "POST", "/documents/from-url", json=body, attempts=BUSY_MAX_ATTEMPTS
        )
        return result

    def wait_for_job(
        self,
        job_id: str,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Poll a job until it is done or failed. Past ``timeout`` seconds (None: no
        limit) a DocragError says it is still running — it goes on on the server."""

        deadline = None if timeout is None else self._clock() + timeout
        while True:
            status = self._poll_job(job_id)
            if status.get("state") == "unknown":
                raise DocragError(str(status.get("error")), status.get("status_code"))
            if status.get("state") != "unreachable":
                if on_progress is not None:
                    on_progress(status)
                if status.get("state") in ("done", "failed"):
                    return status
            if deadline is not None and self._clock() >= deadline:
                state = (
                    "unconfirmed (the server isn't answering)"
                    if status.get("state") == "unreachable"
                    else status.get("state", "running")
                )
                raise DocragError(
                    f"Still {state} after {timeout:g} s (job {job_id}); it goes on on the server."
                )
            self._sleep(JOB_POLL_SECONDS)

    def wait_for_jobs(
        self,
        job_ids: list[str],
        *,
        timeout: float | None = None,
        on_finished: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Poll several jobs together until each finishes or ``timeout`` seconds pass.

        Every job's last status by id: a finished one ``done``/``failed``, one the
        server no longer knows ``unknown`` (with the error), one still running at the
        timeout whatever state it was in. ``on_finished`` hears of each as it ends.
        """

        deadline = None if timeout is None else self._clock() + timeout
        pending = list(dict.fromkeys(job_ids))
        statuses: dict[str, dict[str, Any]] = {}
        while pending:
            for job_id, status in self._job_statuses(pending).items():
                # A failed poll keeps the last status the server reported.
                if status.get("state") != "unreachable" or job_id not in statuses:
                    statuses[job_id] = status
                if status.get("state") in FINISHED_JOB_STATES:
                    pending.remove(job_id)
                    if on_finished is not None:
                        on_finished(job_id, status)
            if not pending or (deadline is not None and self._clock() >= deadline):
                break
            self._sleep(JOB_POLL_SECONDS)
        return statuses

    def index_files(
        self,
        paths: list[Path],
        *,
        window: int = INGEST_WINDOW,
        timeout: float | None = None,
        on_finished: Callable[[Path, dict[str, Any]], None] | None = None,
        tags: Sequence[str] = (),
        names: dict[Path, str] | None = None,
    ) -> dict[Path, dict[str, Any]]:
        """Upload ``paths`` and wait for them, at most ``window`` indexing at once (the
        server indexes those side by side); the next goes up as soon as one finishes.

        Every path's last status: ``done``/``failed``/``unknown`` once finished (an
        upload the server refused is ``failed`` with its reason), else the state it was
        in when ``timeout`` seconds ran out — ``not_sent`` for one never uploaded.
        ``on_finished`` hears of each finished one as it ends.
        """

        deadline = None if timeout is None else self._clock() + timeout
        queue = list(paths)
        indexing: dict[str, Path] = {}
        statuses: dict[Path, dict[str, Any]] = {}

        def finish(path: Path, status: dict[str, Any]) -> None:
            statuses[path] = status
            if on_finished is not None:
                on_finished(path, status)

        while queue or indexing:
            timed_out = deadline is not None and self._clock() >= deadline
            while queue and len(indexing) < window and not timed_out:
                path = queue.pop(0)
                try:
                    accepted = self.upload(
                        path, deadline=deadline, tags=tags, name=(names or {}).get(path)
                    )
                    indexing[accepted["job_id"]] = path
                except DocragError as exc:
                    finish(path, {"state": "failed", "error": str(exc)})
            finished = 0
            for job_id, status in self._job_statuses(list(indexing)).items():
                if status.get("state") in FINISHED_JOB_STATES:
                    finish(indexing.pop(job_id), status)
                    finished += 1
                elif status.get("state") != "unreachable" or indexing[job_id] not in statuses:
                    statuses[indexing[job_id]] = status
            if timed_out or (deadline is not None and self._clock() >= deadline):
                break
            # Straight on when a slot freed up and more are waiting to go.
            if indexing and not (finished and queue):
                self._sleep(JOB_POLL_SECONDS)
        for path in queue:
            statuses[path] = {"state": "not_sent"}
        return statuses

    def _job_statuses(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        """One status per job (see ``_poll_job``)."""

        return {job_id: self._poll_job(job_id) for job_id in job_ids}

    def _poll_job(self, job_id: str) -> dict[str, Any]:
        """The job's status; ``unknown`` (with the error) for one the server lost, or
        after ``UPLOAD_POLL_MAX_FAILURES`` failed polls in a row; ``unreachable`` for one
        failed poll before that — a restart or a dropped connection is no reason to
        report a job that is still indexing as failed."""

        try:
            status: dict[str, Any] = self._json("GET", f"/documents/jobs/{_quote(job_id)}")
        except DocragError as exc:
            failures = self._poll_failures.get(job_id, 0) + 1
            error = {"job_id": job_id, "error": str(exc), "status_code": exc.status_code}
            if _transient(exc) and failures < UPLOAD_POLL_MAX_FAILURES:
                self._poll_failures[job_id] = failures
                return {**error, "state": "unreachable"}
            self._poll_failures.pop(job_id, None)
            return {**error, "state": "unknown"}
        self._poll_failures.pop(job_id, None)
        return status

    def delete(self, filename: str) -> None:
        self._request("DELETE", f"/documents/{_quote_name(filename)}")

    def set_tags(self, filename: str, tags: list[str]) -> list[str]:
        """Replace a document's tags; the tags as stored."""

        result: dict[str, Any] = self._json(
            "PATCH", f"/documents/{_quote_name(filename)}/tags", json={"tags": tags}
        )
        return list(result.get("tags", []))

    def reindex(self, filename: str) -> dict[str, Any]:
        """Re-index one document from its stored original; the accepted job."""

        result: dict[str, Any] = self._json("POST", f"/documents/{_quote_name(filename)}/reindex")
        return result

    def rename(self, filename: str, new_name: str) -> dict[str, Any]:
        """Index a document again under ``new_name`` and delete the old one; the job."""

        result: dict[str, Any] = self._json(
            "POST", f"/documents/{_quote_name(filename)}/rename", json={"new_name": new_name}
        )
        return result

    def reindex_stale(self) -> dict[str, Any]:
        """Re-index every document chunked under older settings: ``jobs`` and ``deferred``."""

        result: dict[str, Any] = self._json("POST", "/documents/reindex")
        return result

    def refresh(self, filename: str, *, accept_redirect: bool = False) -> dict[str, Any]:
        """Fetch a URL-ingested document again: the accepted job, or ``unchanged``. One
        whose URL now leads to another page is a 409, unless ``accept_redirect``."""

        body = {"json": {"accept_redirect": True}} if accept_redirect else {}
        result: dict[str, Any] = self._json(
            "POST", f"/documents/{_quote_name(filename)}/refresh", **body
        )
        return result

    def set_refresh_interval(self, filename: str, minutes: int | None) -> dict[str, Any]:
        """A fetched document's own refresh interval (0 = never, None = the server's)."""

        result: dict[str, Any] = self._json(
            "PATCH",
            f"/documents/{_quote_name(filename)}/refresh-settings",
            json={"refresh_minutes": minutes},
        )
        return result

    def versions(self, filename: str) -> list[dict[str, Any]]:
        """Earlier versions of a document's original, newest first."""

        result: dict[str, Any] = self._json("GET", f"/documents/{_quote_name(filename)}/versions")
        return list(result.get("versions", []))

    def restore_version(self, filename: str, version: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            "POST", f"/documents/{_quote_name(filename)}/versions/{_quote(version)}/restore"
        )
        return result

    def query_log(self, limit: int = 200, uncovered: bool = False) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if uncovered:
            params["uncovered"] = "true"
        result: dict[str, Any] = self._json("GET", "/query-log", params=params)
        return list(result.get("queries", []))

    def recheck_unanswered(self, limit: int = 20) -> dict[str, Any]:
        """The latest unanswered logged questions searched again now (no LLM call)."""

        result: dict[str, Any] = self._json("POST", "/query-log/recheck", params={"limit": limit})
        return result

    def active_jobs(self) -> list[dict[str, Any]]:
        """Queued and running indexing jobs, whoever started them."""

        result: dict[str, Any] = self._json("GET", "/documents/jobs")
        return list(result.get("jobs", []))

    def finished_jobs(self, *, failed_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        """Finished indexing jobs the server still keeps, newest first."""

        state = "failed" if failed_only else "recent"
        result: dict[str, Any] = self._json(
            "GET", "/documents/jobs", params={"state": state, "limit": limit}
        )
        return list(result.get("jobs", []))

    def preview(self, path: Path) -> dict[str, Any]:
        """How the server would index ``path`` (sections, passages), indexing nothing."""

        filename = _sendable(path.name)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise DocragError(f"Cannot read {path}: {exc.strerror or exc}") from exc
        try:
            response = self._http.post(
                "/documents/preview",
                files={"file": (filename, content, "application/octet-stream")},
                headers=self._headers,
            )
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= 400:
            # A 400 (unsupported type), 413 or 429 body is an error, not a preview.
            raise DocragError(_detail(response), response.status_code)
        result: dict[str, Any] = _response_json(response)
        return result

    def job(self, job_id: str) -> dict[str, Any]:
        """One indexing job's status (``GET /documents/jobs/{id}``)."""

        result: dict[str, Any] = self._json("GET", f"/documents/jobs/{_quote(job_id)}")
        return result

    def retry_job(self, job_id: str) -> dict[str, Any]:
        """Run a failed job again (a URL fetched again, a re-index rerun): the new job."""

        result: dict[str, Any] = self._json("POST", f"/documents/jobs/{_quote(job_id)}/retry")
        return result

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("DELETE", f"/documents/jobs/{_quote(job_id)}")
        return result

    def workspaces(self) -> dict[str, Any]:
        """``enabled`` and the ``workspaces`` besides the default one."""

        result: dict[str, Any] = self._json("GET", "/workspaces")
        return result

    def create_workspace(self, name: str) -> None:
        self._request("POST", "/workspaces", json={"name": name})

    def delete_workspace(self, name: str) -> None:
        self._request("DELETE", f"/workspaces/{_quote(name)}")

    def watch_status(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", "/watch")
        return result

    def watch_scan(self, *, allow_deletions: bool = False, workspace: str | None = None) -> None:
        body: dict[str, Any] = {"allow_deletions": True} if allow_deletions else {}
        if workspace:
            body["workspace"] = workspace
        # Without a body as before: a server older than these options takes none.
        if body:
            self._request("POST", "/watch/scan", json=body)
        else:
            self._request("POST", "/watch/scan")

    def export(self, destination: Path, *, include_versions: bool = False) -> int:
        """Stream ``GET /export`` into ``destination``; returns the bytes written.

        The download goes to a temporary file beside ``destination``, which replaces it
        only once the whole zip arrived: a failed or interrupted export never truncates
        an existing backup, and leaves nothing behind."""

        path = "/export?include_versions=true" if include_versions else "/export"
        return self.download(path, destination)

    def background_imports(self) -> list[dict[str, Any]]:
        """``GET /documents/imports``: this workspace's background imports, newest first."""

        result: dict[str, Any] = self._json("GET", "/documents/imports")
        return list(result.get("imports", []))

    def sitemap_imports(self) -> list[dict[str, Any]]:
        """``GET /documents/sitemap-imports``: this workspace's sitemap imports."""

        result: dict[str, Any] = self._json("GET", "/documents/sitemap-imports")
        return list(result.get("imports", []))

    def cancel_sitemap_import(self, import_id: str) -> dict[str, Any]:
        """Stop a sitemap import before its next page (``DELETE``)."""

        result: dict[str, Any] = self._json(
            "DELETE", f"/documents/sitemap-imports/{_quote(import_id)}"
        )
        return result

    def cancel_import(self, import_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("DELETE", f"/documents/imports/{_quote(import_id)}")
        return result

    def workspace_settings(self, name: str) -> dict[str, Any]:
        """A workspace's own settings ("default" for the default one) and the ones in
        effect."""

        result: dict[str, Any] = self._json("GET", f"/workspaces/{_quote(name)}/settings")
        return result

    def set_workspace_settings(self, name: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """Replace a workspace's own settings (an unset one is the server's)."""

        result: dict[str, Any] = self._json(
            "PUT", f"/workspaces/{_quote(name)}/settings", json=dict(values)
        )
        return result

    def glossary(self, name: str) -> list[dict[str, str]]:
        """A workspace's word list ("default" for the default one)."""

        result: dict[str, Any] = self._json("GET", f"/workspaces/{_quote(name)}/glossary")
        return list(result.get("entries", []))

    def set_glossary(self, name: str, entries: Sequence[Mapping[str, str]]) -> dict[str, Any]:
        """Replace a workspace's word list: its ``entries`` now, and whether they are
        ``kept`` across a restart."""

        result: dict[str, Any] = self._json(
            "PUT",
            f"/workspaces/{_quote(name)}/glossary",
            json={"entries": [dict(entry) for entry in entries]},
        )
        return result

    def answer_cache(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", "/answer-cache")
        return result

    def clear_answer_cache(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("DELETE", "/answer-cache")
        return result

    def shares(self, mine: bool = False) -> list[dict[str, Any]]:
        """This workspace's shared answers (``mine``: only this key's), newest first."""

        params = {"mine": "true"} if mine else None
        result: dict[str, Any] = self._json("GET", "/shares", params=params)
        return list(result.get("shares", []))

    def read_share(self, share_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", f"/shares/{_quote(share_id)}")
        return result

    def create_share(self, title: str, turns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """``POST /shares``: a link to these answers (``turns``: question, answer,
        sources as the answer gave them)."""

        result: dict[str, Any] = self._json(
            "POST", "/shares", json={"title": title, "turns": [dict(turn) for turn in turns]}
        )
        return result

    def access(self) -> dict[str, Any]:
        """``GET /access``: what this key unlocks (full, read or open), its name, and the
        workspaces it may use (None: every one)."""

        result: dict[str, Any] = self._json("GET", "/access")
        return result

    def metrics(self) -> str:
        """``GET /metrics``: the server's Prometheus metrics, as text (full key)."""

        return self._request("GET", "/metrics").text

    def delete_share(self, share_id: str) -> None:
        self._request("DELETE", f"/shares/{_quote(share_id)}")

    def schedules(self) -> list[dict[str, Any]]:
        """This workspace's scheduled questions, newest first."""

        result: dict[str, Any] = self._json("GET", "/schedules")
        return list(result.get("schedules", []))

    def create_schedule(
        self,
        question: str,
        every_hours: int = 24,
        filenames: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"question": question, "every_hours": every_hours}
        if filenames:
            body["filenames"] = list(filenames)
        if tags:
            body["tags"] = list(tags)
        result: dict[str, Any] = self._json("POST", "/schedules", json=body)
        return result

    def run_schedule(self, schedule_id: str) -> dict[str, Any]:
        """Ask it now; its answer comes with a later ``schedules``."""

        result: dict[str, Any] = self._json("POST", f"/schedules/{_quote(schedule_id)}/run")
        return result

    def delete_schedule(self, schedule_id: str) -> None:
        self._request("DELETE", f"/schedules/{_quote(schedule_id)}")

    def registers(self) -> list[dict[str, Any]]:
        """This workspace's registers (extractions kept as tables), newest first."""

        result: dict[str, Any] = self._json("GET", "/registers")
        return list(result.get("registers", []))

    def create_register(
        self,
        name: str,
        extraction_id: str,
        tags: Sequence[str] | None = None,
        all_documents: bool = False,
    ) -> dict[str, Any]:
        """A finished extraction kept, over its own documents unless told more."""

        body: dict[str, Any] = {"name": name, "extraction_id": extraction_id}
        if tags:
            body["tags"] = list(tags)
        if all_documents:
            body["all_documents"] = True
        result: dict[str, Any] = self._json("POST", "/registers", json=body)
        return result

    def register(
        self,
        register_id: str,
        *,
        filters: Sequence[str] = (),
        sort: str | None = None,
        descending: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """A page of a register's rows; ``filters`` as "value >= 40,000 EUR"."""

        params = _register_view(filters, sort, descending)
        result: dict[str, Any] = self._json(
            "GET",
            f"/registers/{_quote(register_id)}",
            params={**params, "offset": offset, "limit": limit},
        )
        return result

    def register_csv(
        self,
        register_id: str,
        *,
        filters: Sequence[str] = (),
        sort: str | None = None,
        descending: bool = False,
    ) -> str:
        """Every row the filters leave, as the server's CSV."""

        return self._request(
            "GET",
            f"/registers/{_quote(register_id)}/csv",
            params=_register_view(filters, sort, descending),
        ).text

    def rename_register(self, register_id: str, name: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            "PATCH", f"/registers/{_quote(register_id)}", json={"name": name}
        )
        return result

    def run_register(self, register_id: str) -> dict[str, Any]:
        """Have what waits, and what failed, read now."""

        result: dict[str, Any] = self._json("POST", f"/registers/{_quote(register_id)}/run")
        return result

    def delete_register(self, register_id: str) -> None:
        self._request("DELETE", f"/registers/{_quote(register_id)}")

    def recheck(self, answer: str, sources: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """``POST /questions/recheck``: a saved answer against the documents now."""

        result: dict[str, Any] = self._json(
            "POST",
            "/questions/recheck",
            json={"answer": answer, "sources": [dict(source) for source in sources]},
        )
        return result

    def outline(self, filename: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", f"/documents/{_quote_name(filename)}/outline")
        return result

    def calculate(self, filename: str, query: Mapping[str, Any]) -> dict[str, Any]:
        """``POST /documents/{name}/calculate``: a figure over a sheet's rows."""

        result: dict[str, Any] = self._json(
            "POST", f"/documents/{_quote_name(filename)}/calculate", json=dict(query)
        )
        return result

    def add_archive_url(
        self, url: str, *, tags: Sequence[str] = (), keep_paths: bool = False
    ) -> dict[str, Any]:
        """``POST /documents/archive-from-url``: the server fetches a zip and imports its
        documents in the background (``wait_for_import``)."""

        body: dict[str, Any] = {"url": url, "keep_paths": keep_paths}
        if tags:
            body["tags"] = list(tags)
        result: dict[str, Any] = self._json("POST", "/documents/archive-from-url", json=body)
        return result

    def export_traces(self, destination: Path) -> int:
        """Every kept trace as JSON Lines (``GET /traces/export``, full key)."""

        return self.download("/traces/export", destination)

    def original(self, filename: str, destination: Path) -> int:
        """A document's stored original (RAW_DOCUMENT_DIR) into ``destination``."""

        return self.download(f"/documents/{_quote_name(filename)}/original", destination)

    def download(self, path: str, destination: Path) -> int:
        """Stream ``GET path`` into ``destination`` through a temporary file beside it
        (see ``export``); returns the bytes written."""

        written = 0
        connected = False
        try:
            with self._http.stream("GET", path, headers=self._headers) as response:
                connected = True
                if response.status_code >= 400:
                    response.read()
                    raise DocragError(_detail(response), response.status_code)
                try:
                    fd, partial = tempfile.mkstemp(
                        dir=destination.parent, prefix=f".{destination.name}.", suffix=".part"
                    )
                except OSError as exc:
                    raise DocragError(f"Cannot write {destination}: {exc.strerror or exc}") from exc
                try:
                    with os.fdopen(fd, "wb") as out:
                        for block in response.iter_bytes():
                            out.write(block)
                            written += len(block)
                    os.replace(partial, destination)
                except BaseException:
                    Path(partial).unlink(missing_ok=True)
                    raise
        except httpx.HTTPError as exc:
            if connected:
                raise DocragError(f"The download was interrupted: {exc}") from exc
            raise self._unreachable(exc) from exc
        except OSError as exc:
            raise DocragError(f"Cannot write {destination}: {exc.strerror or exc}") from exc
        return written

    def download_resumable(self, path: str, destination: Path, attempts: int = 5) -> int:
        """``GET path`` into ``destination``, resumed where a cut connection left it
        (a Range request) up to ``attempts`` times, then checked against the server's
        ``X-Content-SHA256`` when it sends one; returns the bytes written."""

        partial = destination.with_name(f".{destination.name}.part")
        written = 0
        expected: str | None = None
        try:
            for attempt in range(attempts):
                headers = dict(self._headers)
                if written:
                    headers["Range"] = f"bytes={written}-"
                try:
                    with self._http.stream("GET", path, headers=headers) as response:
                        if response.status_code >= 400:
                            response.read()
                            raise DocragError(_detail(response), response.status_code)
                        expected = response.headers.get("X-Content-SHA256") or expected
                        if written and response.status_code != 206:
                            written = 0  # the server sent it whole again
                        with _owner_only(partial, append=bool(written)) as out:
                            for block in response.iter_bytes():
                                out.write(block)
                                written += len(block)
                    break
                except httpx.HTTPError as exc:
                    if attempt + 1 >= attempts:
                        raise DocragError(f"The download was interrupted: {exc}") from exc
                    self._sleep(min(2.0**attempt, 30.0))
            if expected is not None:
                digest = hashlib.sha256()
                with partial.open("rb") as handle:
                    for block in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(block)
                if digest.hexdigest() != expected:
                    raise DocragError(
                        "The downloaded bundle doesn't match the server's checksum; download "
                        "it again."
                    )
            os.replace(partial, destination)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            raise DocragError(f"Cannot write {destination}: {exc.strerror or exc}") from exc
        except DocragError as exc:
            # What arrived is kept: it may be all there is, if the server's copy went.
            if not written:
                partial.unlink(missing_ok=True)
                raise
            raise DocragError(
                f"{exc} What was downloaded is kept in {partial}.", exc.status_code
            ) from exc
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        return written

    def restore(self, archive: Path, *, background: bool = False) -> dict[str, Any]:
        """``POST /import``; with ``background`` the server queues every document as
        room frees and returns an ``import_id`` (``wait_for_import``)."""

        try:
            handle = archive.open("rb")
        except OSError as exc:
            raise DocragError(f"Cannot read {archive}: {exc.strerror or exc}") from exc
        with handle:
            result: dict[str, Any] = self._json(
                "POST",
                "/import",
                files={"file": (_sendable(archive.name), handle, "application/zip")},
                data={"background": "true"} if background else None,
            )
        return result

    def background_import(self, import_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("GET", f"/documents/imports/{_quote(import_id)}")
        return result

    def wait_for_import(
        self,
        import_id: str,
        *,
        timeout: float | None = None,
        poll_seconds: float = 2.0,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Poll a background import until it ends (or ``timeout``: its status then)."""

        deadline = None if timeout is None else self._clock() + timeout
        failures = 0
        while True:
            try:
                status = self.background_import(import_id)
                failures = 0
            except DocragError as exc:
                # As a job's poll: a restart doesn't end an import that resumes after it.
                failures += 1
                if not _transient(exc) or failures >= JOB_POLL_MAX_FAILURES:
                    raise
                self._sleep(poll_seconds)
                continue
            if on_progress is not None:
                on_progress(status)
            if status.get("finished_at") is not None:
                return status
            if deadline is not None and self._clock() >= deadline:
                return status
            self._sleep(poll_seconds)

    # -- stored backups and the consistency report (full key) -------------------------

    def backups(self) -> dict[str, Any]:
        """``GET /backups``: this workspace's scheduled backups, newest first."""

        result: dict[str, Any] = self._json("GET", "/backups")
        return result

    def run_backup(self) -> dict[str, Any]:
        result: dict[str, Any] = self._json("POST", "/backups/run")
        return result

    def verify_backup(self, archive: Path) -> dict[str, Any]:
        """A backup zip read through by the server without restoring anything."""

        try:
            handle = archive.open("rb")
        except OSError as exc:
            raise DocragError(f"Cannot read {archive}: {exc.strerror or exc}") from exc
        with handle:
            result: dict[str, Any] = self._json(
                "POST",
                "/backups/verify",
                files={"file": (_sendable(archive.name), handle, "application/zip")},
            )
        return result

    def verify_stored_backup(self, name: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("POST", f"/backups/{_quote(name)}/verify")
        return result

    def restore_stored_backup(
        self,
        name: str,
        only: list[str] | None = None,
        *,
        background: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Restore a stored backup; ``only`` these documents when given. ``background``:
        on the server's import thread (the reply has its ``import_id``), so a large
        restore isn't deferred by a full indexing queue."""

        params: dict[str, Any] = {}
        if only:
            params["only"] = only
        if background:
            params["background"] = "true"
        if dry_run:
            params["dry_run"] = "true"
        result: dict[str, Any] = self._json(
            "POST", f"/backups/{_quote(name)}/restore", params=params or None
        )
        return result

    def drill_stored_backup(self, name: str, sample: int = 20) -> dict[str, Any]:
        """``POST /backups/{name}/drill``: originals parsed and chunked, nothing indexed."""

        result: dict[str, Any] = self._json(
            "POST",
            f"/backups/{_quote(name)}/drill",
            params={"sample": sample},
            # The server stops a drill after 600 s (DRILL_BUDGET_SECONDS): a stalled
            # server no longer hangs the command.
            timeout=httpx.Timeout(30.0, read=DRILL_READ_TIMEOUT_SECONDS),
        )
        return result

    def delete_stored_backup(self, name: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json("DELETE", f"/backups/{_quote(name)}")
        return result

    def migrate_pack(self, destination: Path, extras: Mapping[str, str] | None = None) -> int:
        """``GET /admin/migrate/export`` into ``destination``; the bytes written.
        ``extras``: the opt-in query parameters (``include_shares``, ``include_audit``)."""

        return self.download("/admin/migrate/export" + _query(extras), destination)

    def migrate_pack_in_background(
        self,
        destination: Path,
        timeout: float | None = None,
        extras: Mapping[str, str] | None = None,
    ) -> int:
        """``POST /admin/migrate/export``, followed until the bundle is written, then
        downloaded into ``destination``; the bytes written. For a server whose pack
        outlasts a proxy's request timeout."""

        started: dict[str, Any] = self._json("POST", "/admin/migrate/export" + _query(extras))
        import_id = str(started["import_id"])
        status = self.wait_for_import(import_id, timeout=timeout)
        if status.get("state") != "done":
            problems = "; ".join(status.get("problems") or []) or str(status.get("state"))
            raise DocragError(f"The server didn't finish the bundle: {problems}")
        path = f"/admin/migrate/export/{_quote(import_id)}"
        written = self.download_resumable(path, destination)
        # It arrived whole (checked against its checksum): the server's copy can go.
        # A server that can't be told keeps it until a newer one or for a day.
        with contextlib.suppress(DocragError):
            self._request("DELETE", path)
        return written

    def migrate_unpack(self, bundle: Path) -> dict[str, Any]:
        """``POST /admin/migrate/import``: the server unpacks it in the background."""

        try:
            handle = bundle.open("rb")
        except OSError as exc:
            raise DocragError(f"Cannot read {bundle}: {exc.strerror or exc}") from exc
        with handle:
            result: dict[str, Any] = self._json(
                "POST",
                "/admin/migrate/import",
                files={"file": (_sendable(bundle.name), handle, "application/zip")},
            )
        return result

    def notify_test(self) -> dict[str, Any]:
        """``POST /admin/notify-test``: send one notification through NOTIFY_URL now."""

        result: dict[str, Any] = self._json("POST", "/admin/notify-test")
        return result

    def rebuild(self, workspace: str = "") -> dict[str, Any]:
        """``POST /admin/rebuild``: index every stored original that has no document, in
        ``workspace`` when given (which may be one whose index is gone altogether)."""

        body: dict[str, Any] = {"json": {"workspace": workspace}} if workspace else {}
        result: dict[str, Any] = self._json("POST", "/admin/rebuild", **body)
        return result

    def repair(self, **remedies: bool) -> dict[str, Any]:
        """``POST /admin/consistency/repair`` with the remedies asked for."""

        result: dict[str, Any] = self._json("POST", "/admin/consistency/repair", json=remedies)
        return result

    def audit(
        self,
        *,
        event: str | None = None,
        since: float | None = None,
        limit: int = 100,
        all_workspaces: bool = False,
    ) -> list[dict[str, Any]]:
        """``GET /admin/audit``: stored audit events, newest first (AUDIT_LOG_PATH)."""

        params: dict[str, Any] = {"limit": limit}
        if event:
            params["event"] = event
        if since is not None:
            params["since"] = since
        if all_workspaces:
            params["all_workspaces"] = "true"
        result: dict[str, Any] = self._json("GET", "/admin/audit", params=params)
        return list(result.get("entries", []))

    def doctor(self) -> list[dict[str, Any]]:
        """``GET /admin/doctor``: the server's risky configurations (full key)."""

        result: dict[str, Any] = self._json("GET", "/admin/doctor")
        return list(result.get("findings", []))

    def consistency(self) -> dict[str, Any]:
        """``GET /admin/consistency``: how the index and stored originals agree."""

        result: dict[str, Any] = self._json("GET", "/admin/consistency")
        return result


def _until(lines: Iterator[str], should_stop: Callable[[], bool]) -> Iterator[str]:
    for line in lines:
        if should_stop():
            raise Cancelled
        yield line


def _query(params: Mapping[str, str] | None) -> str:
    return f"?{urlencode(params)}" if params else ""


def _path_part(segment: str) -> str:
    """Refuse a path segment HTTP clients would resolve: ``..`` or ``.`` (and an empty
    one) would send the request to another route (``../backups/x`` deletes a backup)."""

    if segment in ("", ".", ".."):
        raise DocragError(f"{segment or 'An empty name'!r} is not a name the server can have.")
    return segment


def _quote(segment: str) -> str:
    return quote(_path_part(_sendable(segment)), safe="")


def _quote_name(name: str) -> str:
    """A document's name in a URL path: each part quoted, the ``/`` between folders
    kept (a name may carry them: reports/2024/q1.pdf). No part may be ``.`` or ``..``."""

    return "/".join(quote(_path_part(part), safe="") for part in _sendable(name).split("/"))


# What an answer's grounding means, for a person (CLI) or an agent (MCP). The server's
# answer_status is a code; "uncited" in particular is not "the documents lack it".
STATUS_MESSAGES = {
    "insufficient_context": (
        "the documents don't answer this — try `docrag search` for the closest "
        "passages, or ask without --file/--tag"
    ),
    "no_context": "nothing in the searched documents matched this question",
    "uncited": "answered without citing its sources — check it against the documents",
    "empty_scope": (
        "none of the documents or tags it was limited to are indexed — check the "
        "--file/--tag names (`docrag documents`)"
    ),
}
REFUSED_STATUSES = frozenset({"insufficient_context", "no_context", "empty_scope"})


def grounding_notes(
    done: dict[str, Any], messages: Mapping[str, str] = STATUS_MESSAGES
) -> list[str]:
    """What to know about how an answer (a ``done`` frame) was grounded, as sentences."""

    notes: list[str] = []
    status = done.get("answer_status")
    if isinstance(status, str) and status in messages:
        notes.append(messages[status])
    elif done.get("weak_matches"):
        notes.append("weak match: no passage matched the question closely; check the sources")
    if done.get("citation_backfilled"):
        notes.append(
            "the model cited nothing; the citations were added by matching its sentences "
            "to the passages"
        )
    if done.get("truncated"):
        notes.append("the answer was cut off at the model's output limit")
    if said := register_text(done):
        notes.append(said)
    searched = done.get("retrieval_query")
    if isinstance(searched, str) and searched.strip():
        # A follow-up is searched as its rewrite: what was looked for, to check.
        notes.append(f"searched as: {' '.join(searched.split())[:300]}")
    return notes


def _owner_only(path: Path, *, append: bool) -> BinaryIO:
    """``path`` opened for writing (appended to or truncated), readable by this user
    only: a download may be a whole server's bundle."""

    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    descriptor = os.open(path, flags, 0o600)
    if hasattr(os, "fchmod"):
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
    return os.fdopen(descriptor, "ab" if append else "wb")


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_warned_plain_http: set[str] = set()


def _is_loopback_address(host: str) -> bool:
    """A loopback IP literal; a DNS name that merely starts with 127. is not one."""

    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _warn_if_plain_http(url: str) -> None:
    """Warn (once per server) that the key would cross the network in clear text."""

    parsed = httpx.URL(url)
    host = (parsed.host or "").lower()
    if parsed.scheme != "http" or host in _LOOPBACK_HOSTS or _is_loopback_address(host):
        return
    if host in _warned_plain_http:
        return
    _warned_plain_http.add(host)
    print(
        f"Warning: {url} is plain http, so DOCRAG_API_KEY is sent unencrypted to {host}. "
        "Use https for a server on another machine.",
        file=sys.stderr,
    )

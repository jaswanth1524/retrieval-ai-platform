"""A slim, persistent log of what was asked (QUERY_LOG_ENABLED, off by default).

Traces (``api.tracing``) live in a 100-entry in-memory ring buffer, so "what did people
ask that the documents don't cover?" could only be answered for the last few minutes.
This keeps one small row per question or summary — the text, the workspace, how it
went and the best passage score — in its own sqlite file, newest first on
``GET /query-log`` (full key; ``?uncovered=true`` for the questions the documents
didn't answer). It holds what users typed: off unless the operator turns it on, capped
at ``QUERY_LOG_MAX_ROWS``, and never part of a backup.

Fed by the same sink the pipeline records traces through (``CompositeTraceSink``), so a
question is logged however it was asked (sync, streamed, a summary).
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from api.sqlite_store import CappedRowLog, add_missing_columns
from api.tracing import QueryTrace, TraceSink

_CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS queries (
        created_at REAL NOT NULL,
        workspace TEXT NOT NULL DEFAULT '',
        question TEXT NOT NULL,
        status TEXT NOT NULL,
        top_score REAL,
        mode TEXT NOT NULL,
        trace_id TEXT,
        filenames_json TEXT,
        kind TEXT NOT NULL DEFAULT 'question',
        retrieval_query TEXT,
        top_filename TEXT,
        scope_json TEXT,
        cached INTEGER NOT NULL DEFAULT 0,
        cited INTEGER NOT NULL DEFAULT 0,
        key_name TEXT NOT NULL DEFAULT ''
    )
"""
# Columns added after the first release, with their declarations: an older log gains
# them on open (its rows: questions, no rewrite, no top document recorded).
_ADDED_COLUMNS = (
    ("filenames_json", "TEXT"),
    ("kind", "TEXT NOT NULL DEFAULT 'question'"),
    ("retrieval_query", "TEXT"),
    ("top_filename", "TEXT"),
    ("scope_json", "TEXT"),
    ("cached", "INTEGER NOT NULL DEFAULT 0"),
    ("cited", "INTEGER NOT NULL DEFAULT 0"),
    ("key_name", "TEXT NOT NULL DEFAULT ''"),
)
# A status that means the documents didn't answer it.
UNCOVERED_STATUSES = ("insufficient_context",)


@dataclass(frozen=True)
class LoggedQuery:
    created_at: float
    workspace: str
    question: str
    # The trace's status: ok, insufficient_context (nothing cleared the bar, or the model
    # said the documents don't cover it), error.
    status: str
    # Best cross-encoder score among the candidates (0-1); None for a summary.
    top_score: float | None
    mode: str
    trace_id: str | None
    # The documents its answer cited (the prompt's documents for an answer citing
    # none, and a summary's documents), for answered questions only: what "questions
    # that cited this document" counts.
    filenames: tuple[str, ...] = ()
    # "question" or "summary" (its question is the task line).
    kind: str = "question"
    # What was searched, when it differs from the question: a follow-up's rewrite.
    retrieval_query: str | None = None
    # The document of the best-scoring passage.
    top_filename: str | None = None
    # What the question was asked over: ``filenames``, ``tags`` and ``narrowing`` (the
    # trace's record), only the parts given; None for the whole workspace (and for rows
    # logged before scopes were). A re-check searches the same scope.
    scope: dict[str, Any] | None = None
    # Answered from the answer cache, or by joining an identical question in flight:
    # no trace of its own (``trace_id`` is the one it was served from).
    cached: bool = False
    # ``filenames`` are the documents the answer cited; False when they are the prompt's
    # (an answer citing none), a summary's, or the row predates this. A dataset drafted
    # from the log labels only cited documents as where the answer is.
    cited: bool = False
    # The name of the key that asked (API_KEYS_FILE; "full"/"read"/"open"); "" on a row
    # logged before names were. Filled in by the sink from the request.
    key_name: str = ""


class QueryLogStore(CappedRowLog):
    """Sqlite-backed query log (``CappedRowLog``: newest QUERY_LOG_MAX_ROWS kept)."""

    _table = "queries"

    def __init__(self, path: str, max_rows: int, *, max_age_days: int = 0) -> None:
        super().__init__(path, max_rows)
        # QUERY_LOG_RETENTION_DAYS: rows older than this go too (0 = by count only).
        self._max_age_seconds = max_age_days * 86_400
        self._aged_at = float("-inf")
        with self._connect() as conn:
            conn.execute(_CREATE_TABLE)
            add_missing_columns(conn, "queries", _ADDED_COLUMNS)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS queries_workspace_created_at "
                "ON queries (workspace, created_at)"
            )

    def _drop_old(self, conn: sqlite3.Connection) -> None:
        """QUERY_LOG_RETENTION_DAYS: rows past it deleted, at most once an hour (the
        count trim runs every 100 inserts, which a quiet server may take months to
        reach)."""

        now = time.time()
        if not self._max_age_seconds or now - self._aged_at < 3600:
            return
        self._aged_at = now
        conn.execute("DELETE FROM queries WHERE created_at < ?", (now - self._max_age_seconds,))

    def add(self, query: LoggedQuery) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO queries (created_at, workspace, question, status, top_score, "
                "mode, trace_id, filenames_json, kind, retrieval_query, top_filename, "
                "scope_json, cached, cited, key_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    query.created_at,
                    query.workspace,
                    query.question,
                    query.status,
                    query.top_score,
                    query.mode,
                    query.trace_id,
                    json.dumps(list(query.filenames)),
                    query.kind,
                    query.retrieval_query,
                    query.top_filename,
                    None if query.scope is None else json.dumps(query.scope),
                    int(query.cached),
                    int(query.cited),
                    query.key_name,
                ),
            )
            self._added_one(conn)
            self._drop_old(conn)

    def recent(
        self,
        workspace: str,
        *,
        limit: int,
        uncovered: bool = False,
        filename: str | None = None,
    ) -> list[LoggedQuery]:
        """``workspace``'s logged questions, newest first: only unanswered ones with
        ``uncovered``, only those drawn from ``filename`` when it is given."""

        where = "workspace = ?"
        params: list[object] = [workspace]
        if uncovered:
            where += f" AND status IN ({', '.join('?' for _ in UNCOVERED_STATUSES)})"
            params.extend(UNCOVERED_STATUSES)
        if filename is not None:
            # The name as it appears inside the JSON list: an exact element, not a
            # substring of a longer name.
            where += " AND instr(filenames_json, ?) > 0"
            params.append(json.dumps(filename))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT created_at, workspace, question, status, top_score, mode, trace_id, "
                "filenames_json, kind, retrieval_query, top_filename, scope_json, cached, cited, "
                f"key_name FROM queries WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [
            LoggedQuery(
                created_at=float(row[0]),
                workspace=str(row[1]),
                question=str(row[2]),
                status=str(row[3]),
                top_score=None if row[4] is None else float(row[4]),
                mode=str(row[5]),
                trace_id=None if row[6] is None else str(row[6]),
                filenames=_filenames(row[7]),
                kind=str(row[8] or "question"),
                retrieval_query=None if row[9] is None else str(row[9]),
                top_filename=None if row[10] is None else str(row[10]),
                scope=_scope(row[11]),
                cached=bool(row[12]),
                cited=bool(row[13]),
                key_name=str(row[14] or ""),
            )
            for row in rows
        ]


def logged_query(trace: QueryTrace) -> LoggedQuery:
    """What the log keeps of a trace: no prompt, answer or candidates."""

    scored = [c for c in trace.candidates if c.rerank_score is not None]
    scores = [c.rerank_score for c in scored if c.rerank_score is not None]
    top = max(scored, key=lambda c: c.rerank_score or 0.0) if scored else None
    # Only an answer counts as drawn from its documents: one that declined ("not in the
    # documents") read the closest passages and used none of them. Of an answer, the
    # documents it cited; one citing none (or traced before citations were recorded per
    # candidate) counts the prompt's.
    drawn_from: dict[str, None] = {}
    cited = False
    # Every summary trace says so (a scoped question with no candidates is a question).
    summary = trace.kind == "summary"
    if trace.status == "ok":
        if summary and trace.config is not None and trace.config.filenames:
            drawn_from = dict.fromkeys(trace.config.filenames)
        else:
            drawn_from = dict.fromkeys(c.filename for c in trace.candidates if c.cited)
            cited = bool(drawn_from)
            drawn_from = drawn_from or dict.fromkeys(
                c.filename for c in trace.candidates if c.selected_for_context
            )
    rewrite = trace.condensed_question
    return LoggedQuery(
        created_at=trace.created_at,
        workspace=trace.workspace,
        question=trace.question,
        status=trace.status,
        top_score=max(scores) if scores else None,
        mode=trace.mode,
        trace_id=trace.trace_id,
        filenames=tuple(drawn_from),
        kind="summary" if summary else "question",
        retrieval_query=rewrite if rewrite and rewrite != trace.question else None,
        top_filename=top.filename if top is not None else None,
        scope=_trace_scope(trace),
        cited=cited,
    )


def _trace_scope(trace: QueryTrace) -> dict[str, Any] | None:
    config = trace.config
    if config is None:
        return None
    scope: dict[str, Any] = {
        key: value
        for key, value in (
            ("filenames", sorted(config.filenames or ())),
            ("tags", sorted(config.tags or ())),
            ("narrowing", config.narrowing),
        )
        if value
    }
    return scope or None


def _scope(value: object) -> dict[str, Any] | None:
    try:
        scope = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return scope if isinstance(scope, dict) and scope else None


def _filenames(value: object) -> tuple[str, ...]:
    try:
        names = json.loads(value) if isinstance(value, str) else []
    except ValueError:
        return ()
    return tuple(name for name in names if isinstance(name, str)) if isinstance(names, list) else ()


class QueryLogSink:
    """A ``TraceSink`` that logs each trace's question; failures are swallowed (a full
    disk must not fail the answer that was just given)."""

    def __init__(self, store: QueryLogStore) -> None:
        self._store = store

    def add(self, trace: QueryTrace) -> None:
        if trace.continues is not None:
            return  # the rest of an answer already logged
        query = logged_query(trace)
        if trace.spans:
            # An answer across workspaces: logged in the request's workspace, where a key
            # kept out of the others reads the log — so without the documents it cited.
            from dataclasses import replace

            query = replace(query, filenames=(), top_filename=None)
        self.add_logged(query)

    def add_logged(self, query: LoggedQuery) -> None:
        if not query.key_name:
            from dataclasses import replace

            from api.audit import actor_name

            # The key behind the request that asked ("system": background work).
            query = replace(query, key_name=actor_name())
        try:
            self._store.add(query)
        except sqlite3.Error:
            import logging

            logging.getLogger(__name__).warning("Could not log a question.", exc_info=True)


class CompositeTraceSink:
    """Hands each trace to every sink: the trace buffer and the query log."""

    def __init__(self, sinks: Sequence[TraceSink]) -> None:
        self._sinks = list(sinks)

    def add(self, trace: QueryTrace) -> None:
        for sink in self._sinks:
            sink.add(trace)

    @property
    def sinks(self) -> list[TraceSink]:
        return list(self._sinks)


def log_served(sink: TraceSink | None, query: LoggedQuery) -> None:
    """Log a question answered without a trace of its own (``cached``: from the answer
    cache, or by joining the identical question in flight) through the query log
    among ``sink``'s, if it has one: the log counts every time a question was asked."""

    sinks = sink.sinks if isinstance(sink, CompositeTraceSink) else [sink]
    for each in sinks:
        if isinstance(each, QueryLogSink):
            each.add_logged(query)

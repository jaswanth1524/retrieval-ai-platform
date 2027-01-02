"""Questions asked again on a schedule (SCHEDULED_QUESTIONS_ENABLED), with a notice when
the answer changes: "What is the notice period?" over contracts that are being edited.

Each question belongs to a workspace and is due every so many hours. A due question
costs a model call only when something it could be answered from changed: the documents
(``ScheduleStore.note_documents`` keeps what each one's content was, and when a change
was seen) or the settings its answer depends on. Its first answer is the one later ones
are held against, by ``api/answer_compare.py``; a different one is kept beside the one
before, reported as ``answer_changed`` to NOTIFY_URL, and becomes the answer to compare
with. The notice names no question and no answer: both can quote a document.

A run that fails (the model is down, its reply was cut off) changes nothing and is tried
again with a growing wait. After the server was away, a question that came due several
times is asked once. Runs take question slots as background batches do, so a person
asking comes first. One sqlite file; not part of backups or migrations.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence, Set
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from threading import Lock
from typing import Any

from api.admission import Release
from api.answer_cache import answer_cache_key
from api.answer_compare import ChangeReason, KeptAnswer, ask_whether_right, compare, marks
from api.answer_recheck import CitedSource, Recheck, recheck_answer_now
from api.background import BackgroundLoop
from api.backoff import doubled_wait
from api.calculation import Calculation
from api.errors import public_error_message
from api.generation import GroundedAnswer
from api.llm import ChatGenerator, begin_usage, was_degraded
from api.notify import notify
from api.pipeline import AnswerOverrides, QuestionAbandoned, RagPipeline
from api.repository import DocumentMetadata
from api.run_coordination import drain, wait_for_model, wait_for_slot
from api.settings import AppSettings
from api.sqlite_store import enable_wal, sqlite_transaction
from api.whole_text import whole_text

logger = logging.getLogger(__name__)

# How often the loop looks for questions that are due.
CHECK_INTERVAL_SECONDS = 60.0
RETRY_SECONDS = 900.0
MAX_RETRY_SECONDS = 86400.0
# Changes kept for each question, the newest first.
KEPT_CHANGES = 10

_CREATE = """
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    question TEXT NOT NULL,
    filenames_json TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    every_hours INTEGER NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL,
    due_at REAL NOT NULL,
    checked_at REAL,
    asked_at REAL,
    documents_at REAL,
    baseline_at REAL,
    fingerprint TEXT NOT NULL DEFAULT '',
    kept_json TEXT,
    changes_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS schedules_workspace ON schedules (workspace, created_at);
CREATE TABLE IF NOT EXISTS schedule_documents (
    workspace TEXT NOT NULL,
    filename TEXT NOT NULL,
    content TEXT NOT NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (workspace, filename)
)
"""
_COLUMNS = (
    "id, workspace, question, filenames_json, tags_json, every_hours, created_at, "
    "created_by, due_at, checked_at, asked_at, documents_at, baseline_at, fingerprint, "
    "kept_json, changes_json, error, failures"
)


class ScheduleLimitError(Exception):
    """The workspace already has SCHEDULED_QUESTIONS_MAX_PER_WORKSPACE of them."""


@dataclass(frozen=True)
class AnswerChange:
    at: float
    why: str
    before: str
    after: str


@dataclass(frozen=True)
class Schedule:
    id: str
    workspace: str
    question: str
    filenames: tuple[str, ...]
    tags: tuple[str, ...]
    every_hours: int
    created_at: float
    created_by: str
    due_at: float
    # Last looked at, and last put to the model.
    checked_at: float | None = None
    asked_at: float | None = None
    # The documents as of this moment are the ones the last run saw, and the ones the
    # kept answer was given from.
    documents_at: float | None = None
    baseline_at: float | None = None
    # The settings the last answer depended on; and, after a "+", all settings of a later
    # run whose answer was no use (``NothingToCompare``).
    fingerprint: str = ""
    kept: KeptAnswer | None = None
    changes: tuple[AnswerChange, ...] = field(default=())
    error: str | None = None
    failures: int = 0


def _read(row: Sequence[Any]) -> Schedule:
    values = dict(zip(_COLUMNS.split(", "), row, strict=True))
    kept = values.pop("kept_json")
    return Schedule(
        filenames=tuple(json.loads(values.pop("filenames_json"))),
        tags=tuple(json.loads(values.pop("tags_json"))),
        changes=tuple(AnswerChange(**each) for each in json.loads(values.pop("changes_json"))),
        kept=KeptAnswer.from_dict(json.loads(kept)) if kept else None,
        **values,
    )


def _json(value: Any) -> str:
    return whole_text(json.dumps(value, ensure_ascii=False))


class ScheduleStore:
    """Sqlite-backed; a short-lived connection per call, under one lock (as
    ``ShareStore``). ``clock`` is for tests."""

    def __init__(
        self, path: str, *, max_per_workspace: int, clock: Callable[[], float] = time.time
    ) -> None:
        self._path = path
        self._max = max_per_workspace
        self._clock = clock
        self._lock = Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        enable_wal(path)
        with self._connect() as conn:
            for statement in _CREATE.split(";"):
                conn.execute(statement)

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return sqlite_transaction(self._path)

    def now(self) -> float:
        return self._clock()

    def add(
        self,
        *,
        workspace: str,
        question: str,
        every_hours: int,
        created_by: str,
        filenames: Sequence[str] = (),
        tags: Sequence[str] = (),
    ) -> Schedule:
        """A new question, due at once: its first answer is what later ones are held
        against."""

        now = self._clock()
        schedule = Schedule(
            id=secrets.token_hex(8),
            workspace=workspace,
            question=whole_text(question),
            filenames=tuple(dict.fromkeys(filenames)),
            tags=tuple(dict.fromkeys(tags)),
            every_hours=every_hours,
            created_at=now,
            created_by=created_by,
            due_at=now,
        )
        with self._lock, self._connect() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM schedules WHERE workspace = ?", (workspace,)
            ).fetchone()
            if count >= self._max:
                raise ScheduleLimitError
            conn.execute(
                "INSERT INTO schedules (id, workspace, question, filenames_json, tags_json, "
                "every_hours, created_at, created_by, due_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    schedule.id,
                    workspace,
                    schedule.question,
                    _json(schedule.filenames),
                    _json(schedule.tags),
                    every_hours,
                    now,
                    created_by,
                    now,
                ),
            )
        return schedule

    def of_workspace(self, workspace: str) -> list[Schedule]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM schedules WHERE workspace = ? "  # noqa: S608
                "ORDER BY created_at DESC, id",
                (workspace,),
            ).fetchall()
        return [_read(row) for row in rows]

    def get(self, schedule_id: str, workspace: str | None = None) -> Schedule | None:
        """The question, when it is ``workspace``'s (any, without one)."""

        with self._lock, self._connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM schedules WHERE id = ?",  # noqa: S608
                (schedule_id,),
            ).fetchone()
        found = _read(row) if row is not None else None
        return found if found and workspace in (None, found.workspace) else None

    def due(self) -> list[Schedule]:
        """What is due now, the longest waiting first."""

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM schedules WHERE due_at <= ? ORDER BY due_at, id",  # noqa: S608
                (self._clock(),),
            ).fetchall()
        return [_read(row) for row in rows]

    def make_due(self, schedule_id: str) -> None:
        """Ask it at the next pass, whether or not anything changed."""

        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE schedules SET due_at = ?, documents_at = NULL WHERE id = ?",
                (self._clock(), schedule_id),
            )

    def delete(self, schedule_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))

    def rename_document(self, workspace: str, old: str, new: str) -> None:
        """Questions asked of ``old`` alone are asked of ``new``, and kept answers read
        from it are held against it: the same document, not one gone and one added."""

        def renamed(name: Any) -> Any:
            return new if name == old else name

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, filenames_json, kept_json FROM schedules WHERE workspace = ?",
                (workspace,),
            ).fetchall()
            for schedule_id, filenames, kept_json in rows:
                kept = json.loads(kept_json) if kept_json else None
                if kept is not None:
                    for source in kept.get("sources") or []:
                        source["filename"] = renamed(source.get("filename"))
                    passages = kept.get("passages") or {}
                    kept["passages"] = {renamed(name): text for name, text in passages.items()}
                conn.execute(
                    "UPDATE schedules SET filenames_json = ?, kept_json = ? WHERE id = ?",
                    (
                        _json([renamed(name) for name in json.loads(filenames)]),
                        _json(kept) if kept is not None else None,
                        schedule_id,
                    ),
                )
            conn.execute(
                "UPDATE OR REPLACE schedule_documents SET filename = ? "
                "WHERE workspace = ? AND filename = ?",
                (whole_text(new), workspace, whole_text(old)),
            )

    def delete_workspace(self, workspace: str) -> int:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM schedule_documents WHERE workspace = ?", (workspace,))
            return conn.execute("DELETE FROM schedules WHERE workspace = ?", (workspace,)).rowcount

    def save(self, schedule: Schedule, **values: Any) -> None:
        """Change the row ``schedule`` was read from. One deleted meanwhile stays
        deleted; one asked for meanwhile (``make_due``) stays due."""

        names = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT due_at FROM schedules WHERE id = ?", (schedule.id,)
            ).fetchone()
            conn.execute(
                f"UPDATE schedules SET {names} WHERE id = ?",  # noqa: S608
                (*values.values(), schedule.id),
            )
            if row is not None and row[0] != schedule.due_at:
                conn.execute(
                    "UPDATE schedules SET due_at = ?, documents_at = NULL WHERE id = ?",
                    (row[0], schedule.id),
                )

    def note_documents(self, workspace: str, contents: Mapping[str, str | None]) -> float:
        """Record what each document of ``workspace`` holds now (a hash; None: being
        written, so what was known stands); one added, edited or gone since the last look
        is marked as seen changing now. The moment to ask ``changed_since`` from later."""

        now = self._clock()
        with self._lock, self._connect() as conn:
            known = dict(
                conn.execute(
                    "SELECT filename, content FROM schedule_documents WHERE workspace = ?",
                    (workspace,),
                ).fetchall()
            )
            differing = {
                name: content
                for name, content in contents.items()
                if content is not None and known.get(name) != content
            }
            # Gone: kept without content, so that an answer that cited it is known to
            # have lost it.
            differing |= {
                name: "" for name, content in known.items() if content and name not in contents
            }
            conn.executemany(
                "INSERT OR REPLACE INTO schedule_documents VALUES (?, ?, ?, ?)",
                [(workspace, whole_text(name), text, now) for name, text in differing.items()],
            )
            # A deletion every kept answer already knows of says nothing more.
            conn.execute(
                "DELETE FROM schedule_documents WHERE workspace = ? AND content = '' AND "
                "seen_at < (SELECT MIN(COALESCE(baseline_at, created_at)) FROM schedules "
                "WHERE workspace = ?)",
                (workspace, workspace),
            )
        return now

    def changed_since(self, workspace: str, moment: float) -> frozenset[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT filename FROM schedule_documents WHERE workspace = ? AND seen_at > ?",
                (workspace, moment),
            ).fetchall()
        return frozenset(name for (name,) in rows)


def content_of(metadata: DocumentMetadata) -> str | None:
    """What says a document changed: its bytes' hash, or for one indexed before that was
    kept, when it was uploaded and how many passages it has; and its tags, which decide
    what a question over a tag reads. None while an ingest is writing it."""

    if metadata.incomplete:
        return None
    content = metadata.content_sha256 or f"{metadata.uploaded_at}/{metadata.chunk_count}"
    return " ".join((content, *sorted(metadata.tags)))


def settings_fingerprint(schedule: Schedule, settings: AppSettings) -> str:
    """The settings the answer depends on, as the answer cache keys them (its last part
    is the documents, which ``note_documents`` follows across restarts)."""

    key = answer_cache_key(
        schedule.question, settings, schedule.filenames or None, schedule.tags or None
    )[:-1]
    return hashlib.sha256(repr(key).encode("utf-8", "replace")).hexdigest()


@dataclass(frozen=True)
class AskedWorkspace:
    """What a run needs of a workspace, with its settings as they are now."""

    pipeline: RagPipeline
    settings: AppSettings
    documents: Callable[[], Mapping[str, DocumentMetadata]]


class RunFailed(Exception):
    """This run gave no answer to compare; the message is for the question's reader."""


class NothingToCompare(RunFailed):
    """An answer came, but no use: the same documents and settings would give it again,
    so it isn't asked for again until one changes (or someone asks)."""


_NEXT = "It is asked again when a document or a setting changes, or when you ask for it."


class ScheduledQuestions(BackgroundLoop):
    """Asks what is due; ``run_once`` is one pass (tests call it directly).

    ``pipeline_for`` gives a workspace's pipeline, or None when the workspace is gone."""

    def __init__(
        self,
        store: ScheduleStore,
        pipeline_for: Callable[[str], AskedWorkspace | None],
        generator: ChatGenerator,
        take_slot: Callable[[], Release | None],
        *,
        interval: float = CHECK_INTERVAL_SECONDS,
    ) -> None:
        super().__init__("docrag-schedules", interval, "Scheduled questions pass failed.", logger)
        self._store = store
        self._pipeline_for = pipeline_for
        self._generator = generator
        self._take_slot = take_slot

    def run_pass(self) -> int:
        return self.run_once()

    def run_once(self) -> int:
        """Ask every question that is due; how many answers changed."""

        changed: dict[str, int] = {}
        moments: dict[str, float] = {}
        for schedule in self._store.due():
            if self._stop.is_set():
                break
            try:
                if self._ask_again(schedule, moments) is not None:
                    changed[schedule.workspace] = changed.get(schedule.workspace, 0) + 1
            except QuestionAbandoned:
                break
            except Exception as exc:  # noqa: BLE001 - one question's failure is its own
                if self._stop.is_set():
                    # The server is closing under the run (a recheck given up, a client
                    # closed): no failure of the question's, which is still due.
                    logger.info("Scheduled question %s was stopped: %r", schedule.id, exc)
                    break
                self._failed(schedule, exc)
        total = sum(changed.values())
        if total:
            names = ", ".join(f"'{name or 'default'}'" for name in sorted(changed))
            notify(
                "answer_changed",
                f"{total} scheduled question{'s have' if total > 1 else ' has'} a new answer "
                f"(workspace {names}): see Scheduled questions.",
            )
        return total

    def _failed(self, schedule: Schedule, exc: Exception) -> None:
        why = str(exc) if isinstance(exc, RunFailed) else public_error_message(exc)
        failures = schedule.failures + 1
        wait = min(
            doubled_wait(RETRY_SECONDS, schedule.failures, MAX_RETRY_SECONDS),
            schedule.every_hours * 3600.0,
        )
        now = self._store.now()
        self._store.save(
            schedule, checked_at=now, due_at=now + wait, error=why[:500], failures=failures
        )
        logger.warning("Scheduled question %s got no answer: %s", schedule.id, why)

    def _ask_again(self, schedule: Schedule, moments: dict[str, float]) -> ChangeReason | None:
        found = self._pipeline_for(schedule.workspace)
        if found is None:
            raise RunFailed("Its workspace is gone.")
        pipeline, settings = found.pipeline, found.settings
        # Once per pass and workspace: every question of the pass sees one state.
        if schedule.workspace not in moments:
            listed = found.documents()
            moments[schedule.workspace] = self._store.note_documents(
                schedule.workspace, {name: content_of(each) for name, each in listed.items()}
            )
        moment = moments[schedule.workspace]
        fingerprint = settings_fingerprint(schedule, settings)
        answered_under, _, useless_under = schedule.fingerprint.partition("+")
        same_settings = fingerprint == answered_under
        # Any setting may be what cures an answer that was no use (a longer limit, say).
        everything = f"{fingerprint} {settings.model_dump_json()}"
        tried = hashlib.sha256(everything.encode("utf-8", "replace")).hexdigest()
        as_before = tried == useless_under if useless_under else same_settings
        if schedule.documents_at is not None and as_before:
            changed = self._store.changed_since(schedule.workspace, schedule.documents_at)
            if schedule.filenames:
                changed &= set(schedule.filenames)
            if not changed:
                # What was wrong with the last answer still is.
                still_wrong = schedule.error
                if schedule.failures:  # that of a run that never got to ask
                    still_wrong = f"The last answer can't be compared. {_NEXT}"
                self._done(
                    schedule, documents_at=moment, error=still_wrong if useless_under else None
                )
                return None
        try:
            now = self._ask(schedule, pipeline, settings)
        except NothingToCompare as exc:
            self._done(
                schedule,
                asked_at=self._store.now(),
                documents_at=moment,
                fingerprint=f"{answered_under}+{tried}",
                error=str(exc),
            )
            logger.warning("Scheduled question %s got no usable answer: %s", schedule.id, exc)
            return None
        values: dict[str, Any] = {
            "asked_at": self._store.now(),
            "documents_at": moment,
            "fingerprint": fingerprint,
        }
        kept, why, settled = schedule.kept, None, False
        if kept is not None and schedule.baseline_at is not None:
            changed = self._store.changed_since(schedule.workspace, schedule.baseline_at)
            why = compare(
                kept,
                now,
                changed,
                still_holds=lambda: self._still_holds(schedule, kept, pipeline, settings),
                reread=lambda: self._reread(kept, pipeline),
                still_right=lambda answer, text, altered: self._still_right(
                    schedule.question, answer, text, settings, altered
                ),
            )
            # The same again from an edited document: compared from here on, or that edit
            # would be judged anew at every later run.
            both = not kept.refused and not now.refused
            settled = both and bool((kept.passages.keys() | now.passages.keys()) & changed)
            if why is not None:
                change = AnswerChange(self._store.now(), why, kept.answer, now.answer)
                values["changes_json"] = _json(
                    [asdict(each) for each in (change, *schedule.changes)][:KEPT_CHANGES]
                )
        # An answer under other settings, or one where there was none, is the better one
        # to compare with, though no document is behind the difference.
        better = kept is None or not same_settings or (kept.refused and not now.refused)
        if better or why is not None or settled:
            values |= {"kept_json": _json(asdict(now)), "baseline_at": moment}
        self._done(schedule, **values)
        return why

    def _done(self, schedule: Schedule, *, error: str | None = None, **values: Any) -> None:
        now = self._store.now()
        self._store.save(
            schedule,
            checked_at=now,
            due_at=now + schedule.every_hours * 3600.0,
            error=error,
            failures=0,
            **values,
        )

    def _slot(self) -> Release:
        return wait_for_slot(self._take_slot, self._stop)

    def _ask(self, schedule: Schedule, pipeline: RagPipeline, settings: AppSettings) -> KeptAnswer:
        release = self._slot()
        try:
            begin_usage()
            grounded = pipeline.answer(
                schedule.question,
                filenames=list(schedule.filenames) or None,
                tags=list(schedule.tags) or None,
                should_stop=self._stop.is_set,
                # A cached answer comes without what its prompt was shown, and all of it
                # would look new at the next run.
                use_cache=False,
            )
            if was_degraded():
                raise RunFailed("The model answered only in part; it is asked again later.")
            if grounded.truncated or grounded.prompt_cut:
                raise NothingToCompare(f"The answer was cut off, so it can't be compared. {_NEXT}")
            if grounded.answer_status == "uncited":
                raise NothingToCompare(
                    f"The model cited no source, so the answer can't be compared. {_NEXT}"
                )
            return _kept(grounded, pipeline)
        finally:
            release()

    def _still_holds(
        self, schedule: Schedule, kept: KeptAnswer, pipeline: RagPipeline, settings: AppSettings
    ) -> bool:
        """Whether the documents still say what ``kept`` said, though the model just
        declined the question: by the sentences' words, or, where a document was worded
        anew, by the model's word on what the question finds now."""

        found = self._recheck(kept, pipeline)
        if found.still_holds or any(state == "deleted" for _, state in found.states):
            return found.still_holds
        chunks = pipeline.retrieve(
            schedule.question,
            AnswerOverrides(),
            filenames=list(schedule.filenames) or None,
            tags=list(schedule.tags) or None,
            for_generation=False,
        ).context_chunks
        text = "\n".join(pipeline.neighbour_texts(chunks)) if chunks else ""
        return bool(text) and self._still_right(schedule.question, kept.answer, text, settings)

    def _recheck(self, kept: KeptAnswer, pipeline: RagPipeline) -> Recheck:
        release = self._slot()
        try:
            return recheck_answer_now(pipeline, kept.answer, _cited(kept), self._stop.is_set)
        finally:
            release()

    def _reread(self, kept: KeptAnswer, pipeline: RagPipeline) -> dict[str, str]:
        """What ``kept`` rested on, as it reads now: its passages, or where one changed,
        its document's closest to each sentence."""

        texts: dict[str, str] = {}
        for name, chunks in self._recheck(kept, pipeline).passages.items():
            # A calculation done again is under its passage's id: its own text beside.
            whole = [*pipeline.neighbour_texts(chunks), *(chunk.text for chunk in chunks)]
            texts[name] = "\n".join(whole)
        return texts

    def _still_right(
        self,
        question: str,
        answer: str,
        text: str,
        settings: AppSettings,
        altered: Set[str] = frozenset(),
    ) -> bool:
        release = self._slot()
        try:
            slot = drain(wait_for_model(settings, self._stop.is_set))
            try:
                return ask_whether_right(question, answer, text, self._generator, settings, altered)
            finally:
                slot.release()
        finally:
            release()


def _cited(kept: KeptAnswer) -> list[CitedSource]:
    return [
        CitedSource(
            source["source_number"],
            source["filename"],
            source["chunk_id"],
            Calculation.from_dict(source["calculation"]).query
            if source.get("calculation")
            else None,
        )
        for source in kept.sources
    ]


def _kept(grounded: GroundedAnswer, pipeline: RagPipeline) -> KeptAnswer:
    """``grounded`` with the text it drew on from each document it cites: the passages
    with their neighbours, as its prompt had them, and what was calculated."""

    whole = pipeline.cited_passages(grounded.sources)
    chunks = [whole[source.chunk_id] for source in grounded.sources if source.chunk_id in whole]
    texts = dict(
        zip((c.chunk_id for c in chunks), pipeline.neighbour_texts(chunks), strict=True)
        if chunks
        else ()
    )
    passages: dict[str, list[str]] = {}
    for source in grounded.sources:
        text = texts.get(source.chunk_id, source.text)
        passages.setdefault(source.filename, []).append(text)
        if source.calculation is not None:
            passages[source.filename].append(source.calculation.text)
        if source.register_row is not None:
            passages[source.filename].append(source.register_row)
    rested_on = {name: "\n".join(dict.fromkeys(texts)) for name, texts in passages.items()}
    prompted = [chunk.prompt_text for chunk in pipeline.prompt_passages()]
    kept = KeptAnswer(
        answer=grounded.answer,
        answer_status=grounded.answer_status,
        sources=[asdict(source) for source in grounded.sources],
        passages=rested_on,
        shown=sorted(marks([*prompted, *rested_on.values()])),
    )
    return replace(kept, declined="\n".join(prompted)) if kept.refused else kept

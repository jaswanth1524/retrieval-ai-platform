"""Refresh URL-fetched documents in the background (URL_REFRESH_INTERVAL_MINUTES, off by
default).

A document added from a URL (POST /documents/from-url) keeps where it came from and the
server's validators (ETag, Last-Modified). Once a minute this checks every workspace for
such documents whose last check is URL_REFRESH_INTERVAL_MINUTES old and fetches each
again the way POST /documents/{f}/refresh does: conditionally, so an unchanged page is
a 304 and nothing is downloaded (whole when the document is out of date here or its
original is missing: ``document_ops.refresh_validators``), and through the same fetch
slots and backlog as the routes. At most URL_REFRESH_BATCH are fetched per pass.

When each document was last checked, and how, is kept by a ``RefreshStateStore``
(api/url_refresh_state.py): in memory, or in URL_REFRESH_STATE_PATH to survive a
restart. A document never checked counts as checked when it was last indexed. A
document can set its own interval (``refresh_minutes``; 0 = never), and a failing
one waits twice as long after each failure, up to a day. A changed page whose new
version can't be indexed (its job fails as a document error) counts as a failure too:
otherwise it was downloaded and parsed again at every interval, each time adding a
failed job.

A page whose URL now leads to another page (a site that has begun to ask for a sign-in
answers every page with its own) doesn't replace its document: the check is recorded as
"redirected", told about once, and waits for someone to accept the new address.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import time
from collections.abc import Callable, Sequence

from api.audit import audit
from api.background import BackgroundLoop, OwnedJobs
from api.backoff import doubled_wait
from api.document_names import indexing_now
from api.document_ops import enqueue_refreshed, record_final_url, refresh_validators
from api.documents import CHUNKER_VERSION, chunking_fingerprint
from api.ingest_jobs import IngestQueue
from api.jobs import IngestJob
from api.metrics import url_refresh_overdue, url_refresh_total
from api.notify import notify
from api.qdrant_schema import CollectionSchemaError
from api.raw_documents import RawDocumentStore
from api.repository import DocumentMetadata, VectorRepository
from api.settings import AppSettings
from api.storage import low_on_space
from api.url_fetch import (
    BacklogFullError,
    FetchedDocument,
    fetch_document,
    fetch_slots,
    loggable_url,
    redirected_elsewhere,
)
from api.url_refresh_state import MemoryRefreshStateStore, RefreshState, RefreshStateStore
from api.workspace_target import WorkspaceTarget
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)

# A source that failed this many checks in a row is worth telling the operator about
# (one blip isn't).
NOTIFY_AFTER_FAILURES = 3

URL_REFRESH_PASS_SECONDS = 60.0
# The longest a failing document waits between checks (unless its interval is longer).
MAX_BACKOFF_SECONDS = 86_400.0

Fetch = Callable[..., FetchedDocument]


def refresh_interval_seconds(meta: DocumentMetadata, default_seconds: float) -> float | None:
    """How often ``meta``'s document is checked: its own interval, else the server's;
    None when it is never checked (its interval is 0, or the refresh is off)."""

    minutes = meta.source_refresh_minutes
    seconds = default_seconds if minutes is None else float(minutes) * 60.0
    return seconds if seconds > 0 else None


def refresh_due(
    meta: DocumentMetadata, state: RefreshState | None, default_seconds: float
) -> float | None:
    """When ``meta``'s document is next checked (Unix seconds), or None for never.

    From its last check when there was one, after a wait doubled for each failure in a
    row (at most a day, or its interval when that is longer); from its upload otherwise.
    """

    interval = refresh_interval_seconds(meta, default_seconds)
    if interval is None or not meta.source_url:
        return None
    if state is None:
        return (meta.uploaded_at or 0.0) + interval
    wait = interval
    if state.failures > 0:
        wait = doubled_wait(interval, state.failures, max(MAX_BACKOFF_SECONDS, interval))
    return state.last_checked + wait


def record_check(
    store: RefreshStateStore,
    settings: AppSettings,
    name: str,
    meta: DocumentMetadata,
    outcome: str,
    clock: Callable[[], float] = time.time,
) -> None:
    """A check made outside the scheduled pass (POST /documents/{name}/refresh): the
    refresher starts its wait from it, and a failing streak ends, instead of fetching
    the same URL again on its next pass."""

    checked = RefreshState(clock(), outcome, 0, 0.0)
    every = float(settings.url_refresh_interval_minutes) * 60.0
    store.record(
        settings.qdrant_collection,
        name,
        dataclasses.replace(checked, next_due=refresh_due(meta, checked, every) or 0.0),
    )


# Fetches a pass may make per URL_REFRESH_BATCH, counting the unchanged ones: a 304
# costs a request and no indexing, so a large URL corpus can still be checked in time.
CHECKS_PER_BATCH = 10


def _original_kept(store: RawDocumentStore | None, name: str, meta: DocumentMetadata) -> bool:
    """Nothing to store for ``name``: its original is there, and is what is indexed (an
    older one, left by a full disk, counts as missing); or originals aren't kept."""

    if store is None:
        return True
    return store.size(name) is not None and (
        meta.content_sha256 is None or store.content_sha256(name) == meta.content_sha256
    )


def _same_as_indexed(
    fetched: FetchedDocument, meta: DocumentMetadata, fingerprint: str, counter_mode: str = "hf"
) -> bool:
    """The download is the bytes indexed, with the validators stored, under today's
    chunker and chunking settings (``fingerprint``: chunk size, dense model): a site
    that sends neither ETag nor Last-Modified never answers 304, and queued a job per
    document per pass that changed nothing — filling the batch. New validators, a stale
    document (``DocumentMetadata.is_stale``, as the listing and the job judge it — sized
    by the word heuristic while the tokenizer works now included) or an incomplete one
    still go through the job."""

    return (
        meta.content_sha256 is not None
        and not meta.incomplete
        and meta.chunker_version == CHUNKER_VERSION
        and not meta.is_stale(fingerprint, counter_mode)
        and (fetched.etag, fetched.last_modified) == (meta.source_etag, meta.source_last_modified)
        and hashlib.sha256(fetched.content).hexdigest() == meta.content_sha256
    )


class UrlRefresher(BackgroundLoop):
    """The background loop; ``run_once`` is one pass (tests call it directly)."""

    def __init__(
        self,
        settings: AppSettings,
        repository: VectorRepository,
        targets: Callable[[], Sequence[WorkspaceTarget]],
        *,
        fetch: Fetch = fetch_document,
        clock: Callable[[], float] = time.time,
        interval: float = URL_REFRESH_PASS_SECONDS,
        state: RefreshStateStore | None = None,
    ) -> None:
        self._every = float(settings.url_refresh_interval_minutes) * 60.0
        self._batch = int(settings.url_refresh_batch)
        self._repository = repository
        self._targets = targets
        self._fetch = fetch
        self._clock = clock
        super().__init__(
            "docrag-url-refresh",
            interval,
            "Background URL refresh pass failed.",
            logger,
            first_pass_delayed=True,
        )
        self._state: RefreshStateStore = state if state is not None else MemoryRefreshStateStore()
        # The refreshes it queued, until they finish, with what to record when one
        # fails: (collection, filename, metadata, failures before it).
        self._jobs: OwnedJobs[tuple[str, str, DocumentMetadata, int]] = OwnedJobs()
        # Documents told about as redirected, across a failed check in between.
        self._told: set[tuple[str, str]] = set()

    def run_pass(self) -> dict[str, int]:
        return self.run_once()

    def _running(self) -> int:
        """How many of the jobs this refresher queued are still queued or running; one
        that failed as a document error is recorded as a failed check."""

        def finished(queued: tuple[str, str, DocumentMetadata, int], job: IngestJob) -> None:
            if job.state == "failed" and job.error_type == "document":
                self._record_failed_job(*queued)

        return self._jobs.running(finished)

    def _record_failed_job(
        self, collection: str, name: str, meta: DocumentMetadata, failures: int
    ) -> None:
        # ``failures``: those in a row before this fetch. Queuing it recorded none, so a
        # page that never indexes was fetched, and told about, at every interval.
        previous = self._state.get_all(collection).get(name)
        if previous is None:
            return  # forgotten since (the document is gone)
        failures += 1
        checked = RefreshState(previous.last_checked, "failed", failures, 0.0)
        self._state.record(
            collection,
            name,
            dataclasses.replace(checked, next_due=refresh_due(meta, checked, self._every) or 0.0),
        )
        url_refresh_total.labels(outcome="failed").inc()
        if failures == NOTIFY_AFTER_FAILURES:
            notify(
                "url_refresh_failed",
                f"The scheduled refresh of '{name}' has fetched a file that couldn't be "
                f"indexed {failures} times in a row; the indexed version is unchanged. It "
                "keeps trying, less often.",
            )

    def run_once(self) -> dict[str, int]:
        """Check what is due in every workspace, earliest due first; how many of each
        outcome.

        At most URL_REFRESH_BATCH queued (changed) documents a pass, and none while that
        many of its own jobs are still indexing; checks that came back unchanged (a
        304, or the same bytes) cost no indexing and count against their own, larger
        cap (``CHECKS_PER_BATCH`` × the batch): a run of changed pages must not fill the backlog the
        uploads share. The first fetch deferred (no backlog room or fetch slot) ends
        the pass — the rest would be deferred for the same reason. The state of
        documents (and workspaces) that are gone is dropped.
        """

        outcomes = {"unchanged": 0, "queued": 0, "failed": 0, "deferred": 0}
        now = self._clock()
        room = self._batch - self._running()
        targets = list(self._targets())
        self._state.forget_collections_except(
            {target.settings.qdrant_collection for target in targets}
        )
        checks = max(room, 0) * CHECKS_PER_BATCH

        def spent() -> bool:
            # Queued and failed fetches use the batch; every fetch uses a check.
            return (
                outcomes["queued"] + outcomes["failed"] >= room or sum(outcomes.values()) >= checks
            )

        waiting = 0
        for target in targets:
            # Past the pass's budget the rest are only counted (the overdue gauge).
            stopped = bool(outcomes["deferred"]) or spent()
            queue = target.queue
            if queue is None:
                continue
            try:
                metadata = self._repository.filename_metadata(target.settings)
            except CollectionSchemaError as exc:
                logger.debug("Not refreshing workspace: %s", exc)
                continue
            collection = target.settings.qdrant_collection
            states = self._state.get_all(collection)
            self._state.forget(
                collection,
                [name for name in states if name not in metadata or not metadata[name].source_url],
            )
            busy = indexing_now(target.settings)
            due: list[tuple[float, str, DocumentMetadata]] = []
            for name, meta in metadata.items():
                when = refresh_due(meta, states.get(name), self._every)
                if when is not None and when <= now and name not in busy and meta.source_url:
                    due.append((when, name, meta))
            handled = 0
            for _, name, meta in sorted(due):
                if stopped or spent():
                    break
                assert meta.source_url is not None
                previous = states.get(name)
                before = previous.failures if previous is not None else 0
                outcome = self._refresh(target, queue, name, meta.source_url, meta, previous)
                # Its own page again, now or at the check before: another redirect is news.
                last = previous.last_outcome if previous is not None else None
                if outcome != "redirected" and {outcome, last} & {"unchanged", "queued"}:
                    self._told.discard((target.settings.qdrant_collection, name))
                outcomes[outcome] = outcomes.get(outcome, 0) + 1
                url_refresh_total.labels(outcome=outcome).inc()
                if outcome == "deferred":
                    break
                failures = before + 1 if outcome == "failed" else 0
                if failures == NOTIFY_AFTER_FAILURES:
                    notify(
                        "url_refresh_failed",
                        f"The scheduled refresh of '{name}' has failed {failures} times in "
                        "a row; the indexed version is unchanged. It keeps trying, less "
                        "often.",
                    )
                checked = RefreshState(now, outcome, failures, 0.0)
                self._state.record(
                    collection,
                    name,
                    dataclasses.replace(
                        checked, next_due=refresh_due(meta, checked, self._every) or 0.0
                    ),
                )
                handled += 1
            waiting += len(due) - handled
        url_refresh_overdue.set(waiting)
        return outcomes

    def _keep_final_url(
        self,
        target: WorkspaceTarget,
        name: str,
        url: str,
        meta: DocumentMetadata,
        fetched: FetchedDocument,
    ) -> None:
        if meta.source_final_url is None:
            record_final_url(
                self._repository, target.settings, target.raw_store, name, url, fetched.final_url
            )

    def _tell_redirected(
        self, target: WorkspaceTarget, name: str, final_url: str, previous: RefreshState | None
    ) -> None:
        """Say once that ``name``'s URL leads elsewhere: not at every check, nor again
        after a check that failed in between."""

        key = (target.settings.qdrant_collection, name)
        before = previous.last_outcome if previous is not None else None
        if before == "redirected" or (before == "failed" and key in self._told):
            self._told.add(key)
            return
        self._told.add(key)
        logger.warning(
            "Scheduled refresh of %s: its URL now leads to %s; not replaced.",
            name,
            loggable_url(final_url),
        )
        notify(
            "url_refresh_failed",
            f"The address of '{name}' now leads to another page: {loggable_url(final_url)}. "
            "The indexed version is unchanged. If the page has moved there, refresh the "
            "document and accept the new address.",
        )

    def _refresh(
        self,
        target: WorkspaceTarget,
        queue: IngestQueue,
        name: str,
        url: str,
        meta: DocumentMetadata,
        previous: RefreshState | None,
    ) -> str:
        if not queue.backlog.has_room(1) or not fetch_slots.acquire(blocking=False):
            return "deferred"  # the routes' fetches and uploads come first
        if low_on_space(target.settings, target.settings.raw_document_dir) is not None:
            # Until there is room: a refresh whose original can't be saved lost it.
            fetch_slots.release()
            return "deferred"
        validators = refresh_validators(
            target.settings, queue.ingest_service.counter_mode, target.raw_store
        )
        etag, last_modified = validators(name, meta) or (None, None)
        try:
            fetched = self._fetch(
                url,
                target.settings,
                # Only its type is used: it is queued under ``name``.
                filename=name.rpartition("/")[2],
                has_room=queue.backlog.has_room,
                etag=etag,
                last_modified=last_modified,
            )
        except BacklogFullError:
            return "deferred"
        except Exception as exc:  # noqa: BLE001 - a fetch error is this document's
            logger.warning("Scheduled refresh of %s failed: %s", name, exc)
            return "failed"
        finally:
            fetch_slots.release()
        if redirected_elsewhere(url, meta.source_final_url, fetched.final_url):
            self._tell_redirected(target, name, fetched.final_url, previous)
            return "redirected"
        if fetched.not_modified:
            self._keep_final_url(target, name, url, meta, fetched)
            return "unchanged"
        # The same bytes, indexed under today's chunker with the original kept: nothing a
        # job would change (a stale document, or one whose original is missing, still
        # goes through it — the job re-indexes or stores what is needed).
        if _original_kept(target.raw_store, name, meta) and _same_as_indexed(
            fetched,
            meta,
            chunking_fingerprint(target.settings, name),
            queue.ingest_service.counter_mode,
        ):
            self._keep_final_url(target, name, url, meta, fetched)
            return "unchanged"
        try:
            accepted = enqueue_refreshed(
                name,
                url,
                fetched,
                queue,
                target.raw_store,
                expected=meta,
                repository=self._repository,
            )
        except Exception as exc:  # noqa: BLE001 - a full backlog, a closing workspace
            logger.warning("Scheduled refresh of %s could not be queued: %s", name, exc)
            return "deferred"
        self._jobs.add(
            queue.job_store,
            accepted.job_id,
            (
                target.settings.qdrant_collection,
                name,
                meta,
                previous.failures if previous is not None else 0,
            ),
        )
        audit(
            "document.refresh",
            workspace=workspace_of(target.settings),
            filename=name,
            job_id=accepted.job_id,
            scheduled=True,
        )
        return "queued"

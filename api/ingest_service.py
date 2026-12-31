"""Ingestion orchestration: parse -> chunk -> embed -> index, behind one call.

Split out of ``api.pipeline``, which re-exports these names.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from api.chunking import HeuristicTokenCounter, TokenCounter
from api.corpus import bump_corpus_generation
from api.documents import (
    CHUNKER_VERSION,
    MAX_TAGS_PER_DOCUMENT,
    DocumentError,
    DocumentSource,
    chunk_sections,
    chunking_fingerprint,
    normalize_document_name,
    normalize_tags,
)
from api.embeddings import EmbeddingError
from api.ingestion import EmbeddingProvider as IngestEmbeddingProvider
from api.ingestion import IngestResult, filename_write_lock, ingest_chunks
from api.language_check import language_warning
from api.metrics import ingest_stage_seconds
from api.parse_isolation import parse_with_limit
from api.parsers.common import DocumentTooLongError, front_matter_tags
from api.repository import VectorRepository
from api.settings import AppSettings
from api.workspaces import document_key

# The name ingestion has always logged under ("Chunked x into n chunks ..."), kept so
# log filters and dashboards built on it still match.
logger = logging.getLogger("api.pipeline")


@dataclass(frozen=True)
class DocumentIngestOutcome:
    """Result of parsing, chunking, and indexing one uploaded document."""

    filename: str
    sections_parsed: int
    chunks_ingested: int
    collection_name: str
    # Already indexed from these exact bytes: nothing was parsed, embedded or written.
    unchanged: bool = False
    chunks_reused: int = 0
    chunks_removed: int = 0
    # Another indexed document with these exact bytes (information only: both stay).
    duplicate_of: str | None = None
    # What the parse left out or couldn't read (a cap reached, a page OCR failed on).
    warnings: tuple[str, ...] = ()


class IngestService:
    """Composes parsing, chunking, embedding, and indexing behind a single call."""

    def for_settings(self, settings: AppSettings) -> IngestService:
        """The same service, indexing into ``settings``' workspace."""

        return IngestService(
            self._repository,
            self._embedding_provider,
            settings,
            self._token_counter,
            watched_from=self._watched_from,
        )

    def __init__(
        self,
        repository: VectorRepository,
        embedding_provider: IngestEmbeddingProvider,
        settings: AppSettings,
        token_counter: TokenCounter | None = None,
        *,
        watched_from: str | None = None,
    ) -> None:
        self._repository = repository
        # The folder watcher's own service stamps what it indexes with its folder
        # (DocumentChunk.watched_from); every other ingest carries the stored one over.
        self._watched_from = watched_from
        self._embedding_provider = embedding_provider
        self._settings = settings
        # Default to the heuristic (no model fetch) so direct constructions in tests
        # stay hermetic; production DI passes the dense model's real tokenizer.
        self._token_counter = token_counter or HeuristicTokenCounter()

    @staticmethod
    def _front_matter_tags(filename: str, content: bytes) -> tuple[str, ...] | None:
        """FRONT_MATTER_TAGS: a new or changed Markdown file's ``tags:`` become its
        document's tags; None (carry the current ones over) when it names none or they
        can't be used."""

        if PurePosixPath(filename).suffix.lower() not in (".md", ".markdown"):
            return None
        found = front_matter_tags(content)
        if not found:
            return None
        try:
            return normalize_tags(found[:MAX_TAGS_PER_DOCUMENT])
        except DocumentError:
            logger.info("Front matter tags of %r left out: not valid tags.", filename)
            return None

    @property
    def repository(self) -> VectorRepository:
        return self._repository

    def unavailable(self) -> str | None:
        """What keeps every document from being indexed now (Qdrant, or the embedding
        model), or None when both answer."""

        if not self._repository.answers():
            return "Qdrant can't be reached"
        try:
            self._embedding_provider.embed_texts(["ready"])
        except EmbeddingError:
            return "the embedding model can't be used"
        return None

    @property
    def counter_mode(self) -> str:
        """How this service sizes chunks, as ``DocumentMetadata.is_stale`` takes it: a
        tokenizer not loaded yet may well load, so only a known fallback is "heuristic"."""

        mode = getattr(self._token_counter, "mode", None)
        return mode if mode == "heuristic" else "hf"

    @property
    def settings(self) -> AppSettings:
        """The settings it indexes with (the request's workspace, see api/workspaces.py)."""

        return self._settings

    def ingest(
        self,
        filename: str,
        content: bytes,
        on_progress: Callable[[int, int], None] | None = None,
        on_indexed: Callable[[], None] | None = None,
        uploaded_at: float | None = None,
        precondition: Callable[[], None] | None = None,
        *,
        before_first_write: Callable[[], None] | None = None,
        tags: tuple[str, ...] | None = None,
        source: DocumentSource | None = None,
        dedupe: bool = False,
        watched_from: str | None = None,
    ) -> DocumentIngestOutcome:
        """Parse, chunk, embed, and index an uploaded document. Blocking — run off-loop.

        ``on_indexed`` runs under the filename write lock once indexing succeeded (see
        ``ingest_chunks``). ``uploaded_at`` overrides the upload stamp — a re-index of a
        stored original keeps the document's original upload time rather than "now".
        ``precondition`` is checked under that lock before anything is written, and
        ``before_first_write`` right before the first batch lands (see ``ingest_chunks``).
        ``tags`` sets the document's tags (a restore) instead of carrying its current ones.
        ``source`` records where a URL-ingested document came from (a plain upload
        has none, and drops a previous one). With ``dedupe``, bytes identical to the
        indexed version leave it as it is (see ``_leave_unchanged``). ``watched_from``
        names the watched folder that owns it (a restore), over this service's own.
        """

        # Before parsing: an index built for another embedding setup refuses the
        # upload here unless it is empty, in which case it is rebuilt for this one.
        self._repository.ensure_writable(self._settings)
        digest = hashlib.sha256(content).hexdigest()
        if dedupe:
            unchanged = self._leave_unchanged(
                filename, digest, uploaded_at, precondition, on_indexed, tags, source
            )
            if unchanged is not None:
                return unchanged
        elif precondition is not None:
            # Once now, before the parse (up to PARSE_TIMEOUT_SECONDS, OCR included): a
            # job already refused (cancelled, superseded, its original deleted while it
            # waited) fails here instead of after it. The check under the filename lock
            # still decides; this only saves the work.
            precondition()
        if tags is None and self._settings.front_matter_tags:
            # New or changed files only: the same bytes again (a re-index) keep the
            # document's tags, which may have been edited since.
            name = normalize_document_name(filename)
            if self._repository.content_sha256_of(self._settings, name) != digest:
                tags = self._front_matter_tags(filename, content)
        parse_start = time.monotonic()
        sections = parse_with_limit(filename, content, self._settings)
        chunk_start = time.monotonic()
        ingest_stage_seconds.labels(stage="parse").observe(chunk_start - parse_start)
        chunks = chunk_sections(sections, self._settings, self._token_counter)
        ingest_stage_seconds.labels(stage="chunk").observe(time.monotonic() - chunk_start)
        # Stamped here (not in chunk_sections) because this is the first point in the
        # pipeline that has both the raw upload's byte count and the upload instant —
        # chunking itself works purely from parsed text.
        upload_stamp = uploaded_at if uploaded_at is not None else time.time()
        upload_size = len(content)
        fingerprint = chunking_fingerprint(self._settings, sections[0].filename)
        # Read after chunking: the tokenizer loads (or fails to) on first use.
        counter_mode = getattr(self._token_counter, "mode", None)
        chunk_total = len(chunks)
        limit = int(self._settings.max_chunks_per_document)
        if limit and chunk_total > limit:
            raise DocumentTooLongError(
                f"'{sections[0].filename}' makes {chunk_total} passages, more than the "
                f"{limit} one document may have (MAX_CHUNKS_PER_DOCUMENT). Split it, or "
                "raise the limit."
            )
        chunks = [
            replace(
                chunk,
                byte_size=upload_size,
                uploaded_at=upload_stamp,
                chunker_version=CHUNKER_VERSION,
                chunking_fingerprint=fingerprint,
                token_counter=counter_mode if counter_mode in ("hf", "heuristic") else None,
                content_sha256=digest,
                document_chunks=chunk_total,
                source_url=source.url if source else None,
                source_etag=source.etag if source else None,
                source_last_modified=source.last_modified if source else None,
                source_refresh_minutes=source.refresh_minutes if source else None,
                source_final_url=source.final_url if source else None,
            )
            for chunk in chunks
        ]
        logger.info(
            "Chunked %s into %d chunks (chunker v%d).",
            sections[0].filename,
            len(chunks),
            CHUNKER_VERSION,
        )
        writing = False

        def start_writing() -> None:
            nonlocal writing
            if before_first_write is not None:
                before_first_write()  # may refuse: a cancel that arrived in time
            writing = True

        try:
            result: IngestResult = ingest_chunks(
                self._repository,
                self._settings,
                chunks,
                self._embedding_provider,
                on_progress,
                on_indexed,
                precondition,
                # A re-upload or re-index replaces the document's points; its tags are
                # a property of the document, not of one upload, so they carry over.
                carry_tags=True,
                before_first_write=start_writing,
                tags=tags,
                watched_from=watched_from or self._watched_from,
                carry_refresh=source is not None and source.carry_refresh,
            )
        finally:
            # Even a failed ingest may have written points; cached answers could
            # describe a corpus that no longer exists either way. One that stopped
            # before its first write (cancelled, refused, an embedding error) changed
            # nothing, and used to empty the answer cache all the same.
            if writing:
                bump_corpus_generation(
                    {chunk.filename for chunk in chunks},
                    collection=self._settings.qdrant_collection,
                )
        return DocumentIngestOutcome(
            filename=sections[0].filename,
            sections_parsed=len(sections),
            chunks_ingested=result.points_count,
            collection_name=result.collection_name,
            chunks_reused=result.chunks_reused,
            chunks_removed=result.chunks_removed,
            duplicate_of=self._same_bytes_as(sections[0].filename, digest),
            warnings=tuple(getattr(sections, "warnings", ()))
            + tuple(
                warning
                for warning in (language_warning(sections, self._settings.dense_embedding_model),)
                if warning
            ),
        )

    def _same_bytes_as(self, filename: str, digest: str) -> str | None:
        """Another indexed document whose bytes are these, or None. One point read, not
        the listing (which it would fill, and a listing read here is one more per
        upload). Best effort: a lookup that fails only means nothing is said."""

        try:
            return self._repository.other_with_content(self._settings, digest, filename)
        except Exception:  # noqa: BLE001 - informational; the ingest has succeeded
            logger.debug("Could not look for a duplicate of %s.", filename, exc_info=True)
            return None

    def _leave_unchanged(
        self,
        filename: str,
        digest: str,
        uploaded_at: float | None,
        precondition: Callable[[], None] | None,
        on_indexed: Callable[[], None] | None,
        tags: tuple[str, ...] | None,
        source: DocumentSource | None,
    ) -> DocumentIngestOutcome | None:
        """The outcome of leaving an identical document alone, or None to index it.

        Skipped only when re-indexing could change nothing: the indexed points are one
        complete ingest of these exact bytes (as many as it wrote, all agreeing), under
        today's chunking (not stale), with no tags to set and the same source URL (new
        validators are stored in place). Decided under the filename lock, after the same
        sequencing check a write makes, so an older upload still queued can't be left
        "unchanged" over a newer one.
        ``on_indexed`` still runs (it records the upload as applied and stores the
        original, which may have been missing). A watched file that was only touched
        gets its new modification time, which is how the watcher knows the document is
        current.
        """

        name = normalize_document_name(filename)
        settings = self._settings
        with filename_write_lock(document_key(settings, name)):
            if precondition is not None:
                precondition()
            # One point first: a changed file (the usual case) shows it at once, where
            # the full scan read every point under the lock (~0.6 s at 50k points).
            if self._repository.content_sha256_of(settings, name) != digest:
                return None
            meta = self._repository.document_metadata(settings, name)
            if meta is None or meta.content_sha256 != digest or tags is not None:
                return None
            # Every point of one complete ingest: a failed one leaves fewer than it meant
            # to write (all with this hash), and a retry of the same bytes must finish it.
            if meta.document_chunks != meta.chunk_count:
                return None
            if meta.is_stale(chunking_fingerprint(settings, name), self.counter_mode):
                return None
            if meta.source_url != (source.url if source else None):
                return None
            changed = False
            # The same bytes under new validators (a dynamic page, a CDN that re-stamps)
            # or another refresh interval: only those change, or every refresh would
            # re-embed the document. No answer reads them, so the listing is patched
            # and the answer cache kept (a re-stamping CDN used to empty it each time).
            # A carried interval is the one stored now (read under this lock), not the
            # one read before the fetch: a PATCH meanwhile stays.
            minutes = (
                meta.source_refresh_minutes
                if source is not None and source.carry_refresh
                else source.refresh_minutes
                if source is not None
                else None
            )
            if source is not None and (
                meta.source_etag,
                meta.source_last_modified,
                meta.source_refresh_minutes,
            ) != (source.etag, source.last_modified, minutes):
                self._repository.set_source_details(
                    settings, name, source.etag, source.last_modified, minutes
                )
                self._repository.refresh_listed(settings, [name])
            final = source.final_url if source is not None else None
            if final is not None and final != meta.source_final_url:
                self._repository.set_source_final_url(settings, name, final)
                self._repository.refresh_listed(settings, [name])
            # The upload time is read by answers (RECENCY_BOOST_WEIGHT, uploaded_after).
            if uploaded_at is not None and meta.uploaded_at != uploaded_at:
                self._repository.set_uploaded_at(settings, name, uploaded_at)
                changed = True
            # A document uploaded first, then found in the watched folder unchanged:
            # the watcher owns it from now on (and may delete it when the file goes).
            if self._watched_from is not None and meta.watched_from != self._watched_from:
                self._repository.set_watched_from(settings, name, self._watched_from)
                # Listed as the watcher's now, not when the listing's cache expires.
                self._repository.refresh_listed(settings, [name])
            if changed:
                bump_corpus_generation([name], collection=settings.qdrant_collection)
            if on_indexed is not None:
                on_indexed()
        logger.info("%s is unchanged (identical bytes); not re-indexed.", name)
        return DocumentIngestOutcome(
            filename=name,
            sections_parsed=0,
            chunks_ingested=meta.chunk_count,
            collection_name=settings.qdrant_collection,
            unchanged=True,
            duplicate_of=self._same_bytes_as(name, digest),
        )

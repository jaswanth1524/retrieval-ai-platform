"""Documents: indexing jobs, listings, versions, passages, tags and previews."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.limits import MISSING_DOCUMENTS_MAX, RequestFilename


class DocumentIngestResponse(BaseModel):
    """Completed document ingestion result (also embedded in a finished job status)."""

    filename: str
    sections_parsed: int
    chunks_ingested: int
    collection_name: str
    # The document was already indexed from these exact bytes, with current chunking
    # settings: nothing was parsed, embedded or written.
    unchanged: bool = False
    # Of chunks_ingested, how many kept their stored vectors (same text, same
    # chunking: not embedded again), and how many chunks of the previous version were
    # removed. 0 for a first upload.
    chunks_reused: int = 0
    chunks_removed: int = 0
    # Another indexed document in this workspace with exactly these bytes. Information
    # only: both are kept (and both are searched).
    duplicate_of: str | None = None
    # What indexing left out or couldn't read: a cap reached (MAX_OCR_PAGES, a
    # mailbox's message limit), a page OCR failed on. Empty when the whole was read.
    warnings: list[str] = []


class DocumentJobAcceptedResponse(BaseModel):
    """Response returned immediately when an upload is accepted for background ingestion."""

    job_id: str
    filename: str
    state: Literal["queued"]


class DocumentJobStatusResponse(BaseModel):
    """Current status of a background ingestion job."""

    job_id: str
    filename: str
    state: Literal["queued", "parsing", "embedding", "done", "failed"]
    chunks_total: int
    chunks_done: int
    error: str | None = None
    result: DocumentIngestResponse | None = None
    # True for a job stopped by DELETE /documents/jobs/{job_id} (state "failed").
    cancelled: bool = False
    # When the job was accepted (Unix time).
    created_at: float | None = None
    # True for a job that found the document already indexed from identical bytes and
    # left it as it was (state "done", nothing re-embedded).
    unchanged: bool = False
    # What started it: upload, url, reindex, restore, import or watch (extensible).
    kind: str = "upload"
    # A failed job POST /documents/jobs/{id}/retry can run again (a URL fetch, a
    # re-index); the others need the file sent again.
    retryable: bool = False


class DocumentJobListResponse(BaseModel):
    """A workspace's queued and running ingest jobs, oldest first: uploads from any
    client, the watched folder, a bulk re-index or a restore."""

    jobs: list[DocumentJobStatusResponse]


class DocumentListResponse(BaseModel):
    """Filenames currently indexed, for per-document query filtering."""

    filenames: list[str]
    chunk_counts: dict[str, int] = {}
    page_counts: dict[str, int] = {}
    # A filename ingested before byte_size/uploaded_at were stamped at ingest time
    # (api.documents.DocumentChunk) is simply absent from these two — not present with
    # a null value — since neither field exists in any of its points' payloads.
    byte_sizes: dict[str, int] = {}
    uploaded_ats: dict[str, float] = {}
    # Indexed by an older chunker (or before the version was recorded) — re-indexing
    # them applies the current chunking.
    stale_filenames: list[str] = []
    # With a page asked for: how many documents of the whole listing are stale.
    stale_total: int | None = None
    # Points left from more than one ingest, or fewer than the ingest meant to write (a
    # write cut off part way): re-indexing from the original repairs them.
    incomplete_filenames: list[str] = []
    # Have a stored original (RAW_DOCUMENT_DIR), so POST /documents/{f}/reindex works.
    reindexable_filenames: list[str] = []
    # Tagged documents only (PATCH /documents/{f}/tags); an untagged one is absent.
    tags: dict[str, list[str]] = {}
    # Documents fetched by URL (POST /documents/from-url): where from, without its query
    # string (POST /documents/{f}/refresh uses the full one). Uploads are absent.
    source_urls: dict[str, str] = {}
    # The scheduled refresh of each document fetched by URL.
    url_refresh: dict[str, UrlRefreshStatusResponse] = {}
    # The SHA-256 of each document's original bytes (absent for one indexed before it
    # was recorded): what `docrag sync` compares a local file with before sending it.
    content_sha256s: dict[str, str] = {}
    # Documents holding exactly the same bytes under different names (each group in
    # name order). Both copies are searched, and citations split between them.
    duplicate_groups: list[list[str]] = []
    # Only with limit/cursor/prefix/tag: how many documents matched the filters, and the
    # cursor of the next page (null on the last). Without them the whole listing is
    # returned, as it always was, and both are null.
    total: int | None = None
    next_cursor: str | None = None


class DuplicateGroupResponse(BaseModel):
    # Names in order; the first is the one `docrag dedupe --delete` keeps.
    filenames: list[str]
    byte_size: int | None = None
    chunk_count: int = 0


class DuplicateReportResponse(BaseModel):
    """GET /documents/duplicates: documents holding identical bytes under other names."""

    groups: list[DuplicateGroupResponse]
    # Documents beyond the first of each group: what deleting the copies removes.
    copies: int


class LocalDocument(BaseModel):
    name: RequestFilename
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class MissingDocumentsRequest(BaseModel):
    """Files a client holds (POST /documents/missing): which of them aren't indexed
    with exactly these bytes?"""

    documents: Annotated[list[LocalDocument], Field(max_length=MISSING_DOCUMENTS_MAX)]


class MissingDocumentsResponse(BaseModel):
    # Not indexed under that name, or indexed with other bytes (or from before hashes
    # were recorded): worth sending.
    missing: list[str]


class UrlRefreshStatusResponse(BaseModel):
    """A fetched document's scheduled refresh (URL_REFRESH_INTERVAL_MINUTES)."""

    # Its own interval in minutes (0 = never); null = the server's.
    refresh_minutes: int | None = None
    # The last scheduled check, when there was one since the state was kept.
    last_checked: float | None = None
    # unchanged, queued, failed or redirected (its URL now leads to another page, which
    # didn't replace it: refresh it and accept the new address). Extensible.
    last_outcome: str | None = None
    # Failed checks in a row (each one doubles the wait, up to a day).
    failures: int = 0
    # When it is next checked; null when it never is (the refresh is off, or its own
    # interval is 0).
    next_due: float | None = None


class DocumentVersionResponse(BaseModel):
    version: str
    # When it was replaced (Unix time).
    saved_at: float
    size: int


class DocumentVersionsResponse(BaseModel):
    """Earlier versions of a document's original (RAW_DOCUMENT_VERSIONS), newest first."""

    filename: str
    versions: list[DocumentVersionResponse]


class VersionTextSectionResponse(BaseModel):
    section: str
    page: int
    text: str


class DocumentVersionTextResponse(BaseModel):
    """GET /documents/{f}/versions/{v}/text: a stored version's text as it parses now
    (``current``: the original indexed now), section by section, for a diff."""

    filename: str
    version: str
    sections: list[VersionTextSectionResponse]
    # Past VERSION_TEXT_MAX_CHARS the rest is left out.
    truncated: bool = False


class DocumentRenameRequest(BaseModel):
    """POST /documents/{f}/rename."""

    # The whole new name, folders and file type included (the type can't change).
    new_name: str = Field(min_length=1, max_length=1024)


class DocumentRefreshRequest(BaseModel):
    """POST /documents/{f}/refresh (the body may be left out)."""

    # The document's URL now leads to another page than before (a 409 says where): take
    # what is there as its new version, and that address as the one it is fetched from.
    accept_redirect: bool = False


class DocumentRefreshResponse(BaseModel):
    """POST /documents/{f}/refresh when the source said nothing changed (304)."""

    filename: str
    unchanged: bool = True


class DocumentTagsRequest(BaseModel):
    """Replace a document's tags. An empty list removes them all."""

    tags: list[str] = Field(max_length=MAX_TAGS_PER_DOCUMENT)


class DocumentTagsResponse(BaseModel):
    filename: str
    tags: list[str]


class DocumentReindexAllResponse(BaseModel):
    """Result of re-indexing every stale document that has a stored original."""

    jobs: list[DocumentJobAcceptedResponse]
    # Stale and re-indexable, but the ingest backlog was full; retry later.
    deferred: list[str] = []
    # Already being indexed (an earlier re-index, or an upload): not queued twice.
    in_progress: list[str] = []
    # Could not be queued (logged on the server); the others were.
    failed: list[str] = []
    # Stale, but no stored original to re-index from (re-upload them).
    no_original: list[str] = []
    # Stale, but the stored original is older than what is indexed: re-indexing it would
    # bring the old text back (re-upload the current files).
    originals_outdated: list[str] = []


class DocumentDeleteResponse(BaseModel):
    """Result of removing an indexed document's chunks."""

    filename: str
    points_deleted: int


class DocumentChunkResponse(BaseModel):
    """One stored chunk of a document, for the source viewer."""

    chunk_id: str
    page: int
    section: str
    text: str
    chunk_ordinal: int | None = None
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None


class OutlineEntryResponse(BaseModel):
    """Where a section (or a page) starts: open the viewer around ``chunk_id``."""

    section: str
    page: int
    chunk_id: str


class DocumentOutlineResponse(BaseModel):
    """GET /documents/{filename}/outline: the document's sections and pages, in order,
    each with its first passage — for a table of contents and "go to page"."""

    filename: str
    total_chunks: int
    sections: list[OutlineEntryResponse]
    # Each page's first passage (the pages that hold one).
    pages: list[OutlineEntryResponse]
    # More sections than OUTLINE_MAX_SECTIONS: the list stops there.
    truncated: bool = False


class DocumentContentResponse(BaseModel):
    """A document reconstructed from its stored chunks, in ordinal order."""

    filename: str
    chunks: list[DocumentChunkResponse]
    # Every chunk the document has; with `around` or `start`/`end`, `chunks` is a page.
    total_chunks: int | None = None
    # With `around`: whether that chunk still exists (a re-index changes chunk ids).
    target_found: bool | None = None


class PreviewChunkResponse(BaseModel):
    """One passage a file would be indexed as."""

    ordinal: int
    page: int
    page_end: int | None = None
    section: str
    text: str


class DocumentPreviewResponse(BaseModel):
    """How a file would be indexed (POST /documents/preview), without indexing it."""

    filename: str
    section_count: int
    chunk_count: int
    # The highest page number (1 for formats without pages).
    page_count: int
    # The distinct section labels, in order (at most 100).
    section_labels: list[str]
    # The first passages, in order (at most 20).
    first_chunks: list[PreviewChunkResponse]
    # About how long indexing it would take here, from the embedding speed this server
    # has measured; None before it has indexed anything since it started.
    estimated_seconds: float | None = None
    # More passages than MAX_CHUNKS_PER_DOCUMENT allows: indexing it would fail.
    over_chunk_limit: bool = False

"""Documents from elsewhere: a URL, a sitemap, an archive, a watched folder."""

from __future__ import annotations

from pydantic import BaseModel, Field

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.documents import DocumentJobAcceptedResponse
from api.schemas.limits import MAX_REFRESH_MINUTES, RequestFilename, RequestTag


class UrlIngestRequest(BaseModel):
    """Index a document fetched from a URL (POST /documents/from-url)."""

    url: str = Field(min_length=1, max_length=2048)
    # The stored name; else the server's Content-Disposition, else the URL's last path
    # segment (with an extension from the content type when it names no supported one).
    filename: RequestFilename | None = None
    # Tags to give the document (replacing any it has).
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    # How often the scheduled refresh checks it (URL_REFRESH_INTERVAL_MINUTES must be on),
    # in minutes: omitted = the server's interval, 0 = never.
    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)
    # A document of that name from another source (an upload, another URL) is
    # replaced only with this set (or with `filename` given); otherwise the request is
    # a 409. The same URL always updates its own document.
    replace: bool = False
    # Kept under this folder ("handbook/2024"): the document is named
    # "<folder>/<its name>", as folder paths are named elsewhere.
    folder: RequestFilename | None = None
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class ArchiveUrlIngestRequest(BaseModel):
    """Index the documents of a zip fetched from a URL, in the background
    (POST /documents/archive-from-url)."""

    url: str = Field(min_length=1, max_length=2048)
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    # Name each document by its path in the zip, not its base name.
    keep_paths: bool = False
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class SitemapIngestRequest(BaseModel):
    """Add a site's pages from its sitemap, sitemap index, RSS or Atom feed
    (POST /documents/from-sitemap)."""

    url: str = Field(min_length=1, max_length=2048)
    # At most this many pages (and never more than SITEMAP_MAX_PAGES).
    max_pages: int | None = Field(default=None, ge=1, le=10_000)
    # Only pages on the sitemap's own host (a feed often links elsewhere).
    same_host: bool = True
    tags: list[RequestTag] | None = Field(default=None, max_length=MAX_TAGS_PER_DOCUMENT)
    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)
    # Every page kept under this folder ("docs-site"): named "<folder>/<page name>".
    folder: RequestFilename | None = None
    # Only read the sitemap and say what each page would be (``pages``): nothing is
    # fetched or indexed, and no import starts.
    dry_run: bool = False
    # Redirects may only go to the URL's own host (or a subdomain of it, or the host it
    # is a subdomain of): an open redirect on an allowed host can't send the fetch away.
    same_host_redirects: bool = False


class SitemapPageResponse(BaseModel):
    url: str
    # "new" (no document from it yet), "unchanged" (indexed, and the sitemap dates it no
    # later than that: skipped), "check" (indexed: fetched again only if it changed).
    # Extensible.
    state: str = Field(json_schema_extra={"x-extensible-enum": ["new", "unchanged", "check"]})


class SitemapIngestResponse(BaseModel):
    """The pages that are being fetched and queued, one after another, in the background
    (each a ``url`` job in GET /documents/jobs?state=active as it goes)."""

    urls: list[str]
    # Listed but not added: another host, a duplicate, no usable address, or past the cap.
    left_out: int
    # Sitemaps of a sitemap index that were read for pages.
    child_sitemaps: int
    # Follow it at GET /documents/sitemap-imports/{import_id}; cancel with DELETE.
    import_id: str | None = None
    # dry_run: what each page would be (no import_id then).
    pages: list[SitemapPageResponse] | None = None
    # What wasn't read ("url: why"): sitemaps of an index that failed, or that a limit
    # left out.
    notes: list[str] = []


class BackgroundImportResponse(BaseModel):
    """A zip or backup being imported in the background (GET /documents/imports/{id})."""

    id: str
    # "archive" (a zip of documents) or "restore" (a backup); extensible.
    kind: str
    name: str
    # waiting (behind another import: one runs at a time) / running / cancelling /
    # done / cancelled / failed (it ended on an error: see problems); extensible.
    state: str
    started_at: float
    finished_at: float | None = None
    # Documents queued for indexing so far, how many of those are indexed (the import ends
    # when all their jobs have), and those skipped or failed (with why, in problems; also
    # what it is waiting for, while Qdrant or the embedding model is away).
    queued: int = 0
    indexed: int = 0
    skipped: int = 0
    failed: int = 0
    problems: list[str] = []
    # Started again at startup after a restart cut it off (IMPORT_SPOOL_DIR).
    resumed: bool = False


class BackgroundImportListResponse(BaseModel):
    imports: list[BackgroundImportResponse]


class SitemapImportResponse(BaseModel):
    """A sitemap import as it goes (GET /documents/sitemap-imports/{id})."""

    id: str
    url: str
    # running, cancelling, done, cancelled
    state: str
    total: int
    done: int
    queued: int
    failed: int
    skipped: int
    # Already indexed and unchanged since (the listing's date, or the server said so).
    unchanged: int
    cancelled_pages: int
    started_at: float
    finished_at: float | None = None
    # The first problems met, each "url: why".
    problems: list[str] = []


class SitemapImportListResponse(BaseModel):
    imports: list[SitemapImportResponse]


class DocumentRefreshSettingsRequest(BaseModel):
    """A fetched document's own refresh interval (PATCH /documents/{f}/refresh-settings):
    minutes between scheduled checks, 0 = never, null = the server's interval."""

    refresh_minutes: int | None = Field(default=None, ge=0, le=MAX_REFRESH_MINUTES)


class DocumentRefreshSettingsResponse(BaseModel):
    filename: str
    refresh_minutes: int | None


class ArchiveSkipResponse(BaseModel):
    name: str
    reason: str


class ArchiveUploadResponse(BaseModel):
    """POST /documents/archive: a zip's documents, each queued as its own upload."""

    jobs: list[DocumentJobAcceptedResponse]
    # Members not indexed, and why (an unsupported type, a duplicate name, too large).
    skipped: list[ArchiveSkipResponse]
    # Not queued: the indexing queue was full. Upload the zip again later; the ones
    # already indexed are left as they are.
    deferred: list[str]
    # background=true: the import's id (GET /documents/imports/{id}); the lists above
    # are empty, and the documents are queued as room frees.
    import_id: str | None = None


class ImportResponse(BaseModel):
    """What POST /import did with each document in the backup."""

    # Indexing jobs started, one per restored document (poll like an upload's).
    jobs: list[DocumentJobAcceptedResponse]
    # Not started because the indexing queue was full; import the same file again later.
    deferred: list[str]
    # Already indexed here, so left as they are.
    skipped: list[str]
    # Listed in the manifest without a stored original (RAW_DOCUMENT_DIR was off).
    missing_originals: list[str]
    # Unusable entries: an invalid name, or an original over MAX_UPLOAD_BYTES.
    rejected: list[str]
    feedback_imported: int
    feedback_skipped: int
    # Earlier versions of the restored documents put back (a backup exported with
    # include_versions, restored where RAW_DOCUMENT_VERSIONS keeps versions).
    versions_restored: int = 0
    # Of `skipped`: how many had no original kept here and got the backup's (the same file
    # as the one indexed).
    originals_added: int = 0
    # The workspace's own settings and the terms of its word list put back, where it had
    # none here.
    settings_restored: bool = False
    glossary_restored: int = 0
    # Registers put back with their rows; one that is here already is left as it is.
    registers_restored: int = 0
    # background=true: the restore's id (GET /documents/imports/{id}); the lists above
    # are empty, and the documents are queued as room frees.
    import_id: str | None = None
    # dry_run=true: the documents it would restore (nothing was queued or changed).
    would_restore: list[str] = []
    dry_run: bool = False


class WatchRetry(BaseModel):
    """A watched file waiting to be tried again after a failure."""

    filename: str
    attempts: int
    next_attempt_at: float
    error: str


class WatchScanRequest(BaseModel):
    """POST /watch/scan: what the pass it starts may do."""

    # Let that one pass delete the documents in ``held_deletions`` now.
    allow_deletions: bool = False
    # Only the folder that indexes into this workspace ("default" for the default one);
    # needed with ``allow_deletions`` when several folders hold deletions.
    workspace: str | None = None
    # With ``allow_deletions``: only these of the held documents (null: every one), so
    # one held since they were listed to someone is not deleted unseen.
    names: list[str] | None = None


class WatchFolderStatusResponse(BaseModel):
    """One watched folder as of its last pass."""

    folder: str
    workspace: str
    last_scan_at: float | None = None
    files: int = 0
    problems: list[str] = []
    deferred: list[str] = []
    retrying: list[WatchRetry] = []
    gave_up: list[str] = []
    held_deletions: list[str] = []
    held_reason: str | None = None


class WatchStatusResponse(BaseModel):
    """The watched folder (WATCH_DIR) as of the watcher's last pass."""

    folder: str
    # Unix time of the last pass; None before the first.
    last_scan_at: float | None = None
    files: int = 0
    problems: list[str] = []
    deferred: list[str] = []
    retrying: list[WatchRetry] = []
    # Refused for good, or out of retries: tried again when the file changes.
    gave_up: list[str] = []
    # Documents whose files are gone but which are kept, since the files may not have been
    # deleted (``held_reason``): POST /watch/scan with ``allow_deletions`` deletes them.
    held_deletions: list[str] = []
    held_reason: str | None = None
    # Every watched folder (WATCH_DIR, then WATCH_DIRS), each as above, with the
    # workspace it indexes into; the fields above are the first one's.
    folders: list[WatchFolderStatusResponse] = []

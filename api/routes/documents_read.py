"""Document read routes: the listing, a document's passages, its original and its versions."""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
from collections.abc import Iterator
from dataclasses import asdict
from functools import partial
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

from api.audit import audit
from api.dependencies import (
    get_url_refresh_state_store,
    require_api_key,
)
from api.document_names import indexing_now, stored_filename
from api.document_ops import (
    original_is_outdated,
    require_raw_store,
    staleness,
)
from api.documents import (
    DocumentNotFoundError,
)
from api.metrics import corpus_documents
from api.original_details import record_missing_details
from api.parse_isolation import parse_with_limit
from api.raw_documents import RawDocumentStore
from api.repository import DocumentMetadata, VectorRepository
from api.routes.deps import (
    RawDocumentStoreDep,
    SettingsDep,
    TokenCounterDep,
    VectorRepositoryDep,
)
from api.routes.documents_common import _preview_slots
from api.routes.responses import content_chunk, table_query
from api.schemas import (
    DOCUMENT_PAGE_MAX,
    REQUEST_FILENAME_MAX_CHARS,
    REQUEST_TAG_MAX_CHARS,
    CalculationQuery,
    CalculationResponse,
    DocumentContentResponse,
    DocumentListResponse,
    DocumentOutlineResponse,
    DocumentVersionResponse,
    DocumentVersionsResponse,
    DocumentVersionTextResponse,
    DuplicateGroupResponse,
    DuplicateReportResponse,
    MissingDocumentsRequest,
    MissingDocumentsResponse,
    OutlineEntryResponse,
    UrlRefreshStatusResponse,
    VersionTextSectionResponse,
)
from api.settings import AppSettings
from api.streaming import ClosingStreamingResponse
from api.table_query import calculate_over, describe_result
from api.tables_kept import over_tables
from api.url_fetch import (
    loggable_url,
)
from api.url_refresh import refresh_due
from api.workspaces import workspace_of

logger = logging.getLogger("api.routes.documents")

router = APIRouter()


# A page of /content is at most 2 * this + 1 chunks.
CONTENT_MAX_RADIUS = 100


# Far past any real document; a 400-digit `start` used to reach Qdrant's filter and 500.
CONTENT_MAX_ORDINAL = 1_000_000


# /content with no paging parameters returns at most this many chunks.
CONTENT_UNPAGED_MAX_CHUNKS = 2000


_ORIGINAL_CHUNK_BYTES = 64 * 1024


# The documents holding exactly the same bytes under different names (the listing's
# duplicate_groups on their own, with each group's size), for a cleanup pass that
# needn't read the whole listing. Registered before /documents/{filename}.
@router.get(
    "/documents/duplicates",
    response_model=DuplicateReportResponse,
    dependencies=[Depends(require_api_key)],
)
def list_duplicates(
    repository: VectorRepositoryDep, settings: SettingsDep
) -> DuplicateReportResponse:
    metadata = repository.filename_metadata(settings)
    groups = duplicate_groups(metadata)
    return DuplicateReportResponse(
        groups=[
            DuplicateGroupResponse(
                filenames=group,
                byte_size=metadata[group[0]].byte_size,
                chunk_count=metadata[group[0]].chunk_count,
            )
            for group in groups
        ],
        copies=sum(len(group) - 1 for group in groups),
    )


@router.get(
    "/documents",
    response_model=DocumentListResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        304: {
            "description": "The listing is the one the client holds (If-None-Match names "
            "its ETag): nothing is sent again."
        }
    },
)
def list_documents(
    http_request: Request,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    raw_store: RawDocumentStoreDep,
    token_counter: TokenCounterDep,
    limit: Annotated[int | None, Query(ge=1, le=DOCUMENT_PAGE_MAX)] = None,
    cursor: Annotated[str | None, Query(max_length=REQUEST_FILENAME_MAX_CHARS)] = None,
    prefix: Annotated[str | None, Query(max_length=REQUEST_FILENAME_MAX_CHARS)] = None,
    tag: Annotated[str | None, Query(max_length=REQUEST_TAG_MAX_CHARS)] = None,
    q: Annotated[
        str | None,
        Query(
            max_length=REQUEST_FILENAME_MAX_CHARS,
            description="Only documents whose name contains this, ignoring case "
            "(a search by name, without reading the whole listing).",
        ),
    ] = None,
) -> DocumentListResponse:
    metadata = repository.filename_metadata(settings)
    corpus_documents.labels(workspace=workspace_of(settings) or "default").set(len(metadata))
    is_stale = staleness(settings, token_counter)
    stored_originals = raw_store.stored_names() if raw_store is not None else set()
    if raw_store is not None:
        record_missing_details(metadata, raw_store, settings)
    total: int | None = None
    next_cursor: str | None = None
    stale_total: int | None = None
    if any(value is not None for value in (limit, cursor, prefix, tag, q)):
        # Over every document, not this page: a client asking for one page (a status
        # line) read len(stale_filenames) and never saw more than the page held.
        stale_total = sum(1 for name, meta in metadata.items() if is_stale(name, meta))
        metadata, total, next_cursor = _page(metadata, limit, cursor, prefix, tag, q)
    listing = DocumentListResponse(
        total=total,
        stale_total=stale_total,
        next_cursor=next_cursor,
        url_refresh=_url_refresh_statuses(metadata, settings),
        filenames=sorted(metadata),
        chunk_counts={name: meta.chunk_count for name, meta in metadata.items()},
        page_counts={name: meta.page_count for name, meta in metadata.items()},
        byte_sizes={
            name: meta.byte_size for name, meta in metadata.items() if meta.byte_size is not None
        },
        uploaded_ats={
            name: meta.uploaded_at
            for name, meta in metadata.items()
            if meta.uploaded_at is not None
        },
        stale_filenames=sorted(name for name, meta in metadata.items() if is_stale(name, meta)),
        incomplete_filenames=sorted(name for name, meta in metadata.items() if meta.incomplete),
        duplicate_groups=duplicate_groups(metadata),
        reindexable_filenames=sorted(set(metadata) & stored_originals),
        tags={name: list(meta.tags) for name, meta in metadata.items() if meta.tags},
        # Without the query string or fragment, which can carry a signed token: the
        # listing is readable with the read key. Refresh uses the stored full URL.
        source_urls={
            name: loggable_url(meta.source_url)
            for name, meta in metadata.items()
            if meta.source_url
        },
        content_sha256s={
            name: meta.content_sha256 for name, meta in metadata.items() if meta.content_sha256
        },
    )
    # The UI lists the corpus every minute (and on every tab focus): a listing it already
    # holds is answered with a 304 instead of every document's details again. The tag is
    # the body's own hash, so any change (a URL refresh's status too) gives a new one.
    # Serialized once: the body hashed for the tag is the body sent (with 50k documents
    # FastAPI's second serialization of the model cost as much as the first).
    body = listing.model_dump_json().encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Vary": "X-Workspace, X-API-Key", "Cache-Control": "no-cache"}
    # A proxy that compresses the body marks the tag weak (W/"…"): still this listing.
    held = http_request.headers.get("if-none-match", "").split(",")
    if etag in [tag.strip().removeprefix("W/") for tag in held]:
        return Response(status_code=304, headers=headers)  # type: ignore[return-value]
    return Response(  # type: ignore[return-value]
        content=body, media_type="application/json", headers=headers
    )


def _page(
    metadata: dict[str, DocumentMetadata],
    limit: int | None,
    cursor: str | None,
    prefix: str | None,
    tag: str | None,
    q: str | None = None,
) -> tuple[dict[str, DocumentMetadata], int, str | None]:
    """One page of the listing, in name order: the documents whose name starts with
    ``prefix`` and that carry ``tag`` (compared without case), after ``cursor`` (the
    last name of the page before). With the count of all that matched and the next
    page's cursor."""

    wanted = tag.casefold() if tag else None
    needle = q.strip().casefold() if q else ""
    names = sorted(
        name
        for name, meta in metadata.items()
        if (not prefix or name.startswith(prefix))
        and (wanted is None or any(held.casefold() == wanted for held in meta.tags))
        and (not needle or needle in name.casefold())
    )
    after = [name for name in names if cursor is None or name > cursor]
    page = after if limit is None else after[:limit]
    more = len(after) > len(page)
    return {name: metadata[name] for name in page}, len(names), page[-1] if more else None


# Which of a client's files aren't indexed with exactly those bytes: what a folder sync
# asks before sending anything, instead of reading the whole listing.
@router.post(
    "/documents/missing",
    response_model=MissingDocumentsResponse,
    dependencies=[Depends(require_api_key)],
)
def missing_documents(
    request: MissingDocumentsRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
) -> MissingDocumentsResponse:
    metadata = repository.filename_metadata(settings)
    missing = []
    for document in request.documents:
        meta = metadata.get(document.name)
        # Incomplete: a write cut off part way leaves points that all carry the new hash
        # but fewer than the document has, and a sync that trusted the hash never sent it
        # again (without kept originals nothing else would re-index it).
        if meta is None or meta.content_sha256 != document.sha256 or meta.incomplete:
            missing.append(document.name)
    return MissingDocumentsResponse(missing=missing)


def duplicate_groups(metadata: dict[str, DocumentMetadata]) -> list[list[str]]:
    """Names sharing one content hash, two or more to a group, groups in order of their
    first name. A document with mixed or no hashes (indexed before hashes were stored),
    or whose points are incomplete (a write cut off part way still has one hash), is in
    none. Within a group the copy to keep comes first: the one with the most tags, then
    one with a source URL (it can be refreshed), then by name."""

    by_hash: dict[str, list[str]] = {}
    for name, meta in sorted(metadata.items()):
        if meta.content_sha256 and not meta.incomplete:
            by_hash.setdefault(meta.content_sha256, []).append(name)

    def keep_first(name: str) -> tuple[int, int, str]:
        meta = metadata[name]
        return (-len(meta.tags), 0 if meta.source_url else 1, name)

    return sorted(sorted(names, key=keep_first) for names in by_hash.values() if len(names) > 1)


def _url_refresh_statuses(
    metadata: dict[str, DocumentMetadata], settings: AppSettings
) -> dict[str, UrlRefreshStatusResponse]:
    """Each fetched document's scheduled refresh: its interval, last check and when
    it is next due (never, with the refresh off)."""

    fetched = {name: meta for name, meta in metadata.items() if meta.source_url}
    if not fetched:
        return {}
    running = bool(settings.url_refresh_interval_minutes and settings.url_ingest_enabled)
    default_seconds = float(settings.url_refresh_interval_minutes) * 60.0
    states = get_url_refresh_state_store().get_all(settings.qdrant_collection)
    statuses = {}
    for name, meta in fetched.items():
        state = states.get(name)
        statuses[name] = UrlRefreshStatusResponse(
            refresh_minutes=meta.source_refresh_minutes,
            last_checked=state.last_checked if state is not None else None,
            last_outcome=state.last_outcome if state is not None else None,
            failures=state.failures if state is not None else 0,
            next_due=refresh_due(meta, state, default_seconds) if running else None,
        )
    return statuses


# Earlier versions of a document's original, kept by re-uploads when
# RAW_DOCUMENT_VERSIONS is set; 409 without stored originals, like /reindex.
@router.get(
    "/documents/{filename:path}/versions",
    response_model=DocumentVersionsResponse,
    dependencies=[Depends(require_api_key)],
)
def list_document_versions(
    filename: str, raw_store: RawDocumentStoreDep
) -> DocumentVersionsResponse:
    store = require_raw_store(raw_store)
    name = stored_filename(filename)
    return DocumentVersionsResponse(
        filename=name,
        versions=[
            DocumentVersionResponse(version=v.version, saved_at=v.saved_at, size=v.size)
            for v in store.versions(name)
        ],
    )


# A version's text, for "compare with current": its stored bytes parsed now, as an
# upload's are (a child process, PARSE_TIMEOUT_SECONDS), sharing the preview's two
# parse slots. Registered before /documents/{filename}/... routes that end the same way
# are tried. ``current`` is the original indexed now. Read key (the bytes behind it are
# the original GET .../original serves); audited as a read.
VERSION_TEXT_MAX_CHARS = 2_000_000


@router.get(
    "/documents/{filename:path}/versions/{version}/text",
    response_model=DocumentVersionTextResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        404: {"description": "No such document, or no such version of it."},
        409: {"description": "Originals aren't kept (RAW_DOCUMENT_DIR)."},
        429: {"description": "Too many previews are parsing; try again in a moment."},
    },
)
async def document_version_text(
    filename: str, version: str, raw_store: RawDocumentStoreDep, settings: SettingsDep
) -> DocumentVersionTextResponse:
    store = require_raw_store(raw_store)
    name = stored_filename(filename)
    content = (
        await run_in_threadpool(store.read, name)
        if version == "current"
        else await run_in_threadpool(store.read_version, name, version)
    )
    if content is None:
        what = "stored original" if version == "current" else f"version {version}"
        raise DocumentNotFoundError(f"No {what} of '{name}'.")
    if not _preview_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Too many previews are running. Try again in a moment.",
            headers={"Retry-After": "5"},
        )
    try:
        parsed = await run_in_threadpool(parse_with_limit, name, content, settings)
    finally:
        _preview_slots.release()
    audit("document.download", workspace=workspace_of(settings), filename=name)
    sections: list[VersionTextSectionResponse] = []
    room = VERSION_TEXT_MAX_CHARS
    for section in parsed:
        if room <= 0:
            break
        text = section.text[:room]
        room -= len(text)
        sections.append(
            VersionTextSectionResponse(section=section.section, page=section.page, text=text)
        )
    return DocumentVersionTextResponse(
        filename=name,
        version=version,
        sections=sections,
        truncated=room <= 0 and sum(len(s.text) for s in parsed) > VERSION_TEXT_MAX_CHARS,
    )


# A figure over a whole sheet (api/table_query.py): no model, no search. A POST only for
# its body; it changes nothing, so the read key may ask (it can read the original).
@router.post(
    "/documents/{filename:path}/calculate",
    response_model=CalculationResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        400: {"description": "It can't be worked out as asked; the message says why."},
        404: {"description": "No such document."},
        409: {
            "description": "Originals aren't kept (RAW_DOCUMENT_DIR), or the stored one "
            "isn't the version indexed now."
        },
        429: {"description": "Too many documents are being read; try again in a moment."},
    },
)
async def calculate_over_document(
    filename: str,
    request: CalculationQuery,
    raw_store: RawDocumentStoreDep,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
) -> CalculationResponse:
    store = require_raw_store(raw_store, "A calculation")
    name = stored_filename(filename)
    content = await run_in_threadpool(store.read, name)
    if content is None:
        raise DocumentNotFoundError(f"No stored original of '{name}'.")
    indexed = await run_in_threadpool(repository.content_sha256_of, settings, name)
    if indexed is not None and indexed != hashlib.sha256(content).hexdigest():
        raise HTTPException(
            status_code=409,
            detail=f"The stored original of '{name}' isn't the version indexed now: "
            "re-index it, or upload it again.",
        )
    if not _preview_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Too many documents are being read. Try again in a moment.",
            headers={"Retry-After": "5"},
        )
    try:
        result = await run_in_threadpool(
            over_tables, partial(calculate_over, table_query(request)), name, content, settings
        )
    finally:
        _preview_slots.release()
    return CalculationResponse(
        **{**asdict(result), "query": asdict(result.query), "rows_used": result.rows_used},
        text=describe_result(result),
    )


# Guarded alongside GET /documents: this returns every chunk's raw text, so leaving
# it open would let an unauthenticated caller list the corpus and then dump it in
# full — the key would protect Q&A while the documents themselves stayed readable.
# A table of contents and page starts, from the stored passages (no text): the viewer
# shows a document 30 passages at a time, so its own sections and pages were only the
# ones loaded.
OUTLINE_MAX_SECTIONS = 1000


@router.get(
    "/documents/{filename:path}/outline",
    response_model=DocumentOutlineResponse,
    dependencies=[Depends(require_api_key)],
)
def document_outline(
    filename: str, repository: VectorRepositoryDep, settings: SettingsDep
) -> DocumentOutlineResponse:
    filename = stored_filename(filename)
    rows = repository.passage_index(settings, filename)
    if not rows:
        raise DocumentNotFoundError(f"No indexed document named '{filename}'.")
    sections: list[OutlineEntryResponse] = []
    pages: list[OutlineEntryResponse] = []
    truncated = False
    last_section: str | None = None
    last_page: int | None = None
    for row in rows:
        section = str(row.get("section") or "")
        page_value = row.get("page")
        page = page_value if isinstance(page_value, int) else 1
        entry = OutlineEntryResponse(section=section, page=page, chunk_id=str(row.get("chunk_id")))
        if section != last_section:
            if len(sections) < OUTLINE_MAX_SECTIONS:
                sections.append(entry)
            else:
                truncated = True
            last_section = section
        if page != last_page:
            # Capped as the sections are: a 50,000-page PDF listed every page.
            if len(pages) < OUTLINE_MAX_SECTIONS:
                pages.append(entry)
            else:
                truncated = True
            last_page = page
    return DocumentOutlineResponse(
        filename=filename,
        total_chunks=len(rows),
        sections=sections,
        pages=pages,
        truncated=truncated,
    )


@router.get(
    "/documents/{filename:path}/content",
    response_model=DocumentContentResponse,
    dependencies=[Depends(require_api_key)],
)
def document_content(
    filename: str,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    around: Annotated[str | None, Query(max_length=200)] = None,
    radius: Annotated[int, Query(ge=0, le=CONTENT_MAX_RADIUS)] = 30,
    start: Annotated[int | None, Query(ge=1, le=CONTENT_MAX_ORDINAL)] = None,
    end: Annotated[int | None, Query(ge=1, le=CONTENT_MAX_ORDINAL)] = None,
) -> DocumentContentResponse:
    # No parameters: the whole document, as before. `around` (a chunk id) returns
    # `radius` chunks either side of it; `start`/`end` a range of ordinals. A 50 MB
    # CSV used to ship every chunk so the viewer could show the few around a citation.
    filename = stored_filename(filename)
    total = repository.chunk_count_for_filename(settings, filename)
    if total == 0:
        raise DocumentNotFoundError(f"No indexed document named '{filename}'.")
    if around is None and start is None and end is None:
        # The whole document, up to CONTENT_UNPAGED_MAX_CHUNKS: unbounded, one
        # request could pull a 100k-chunk document into memory. total_chunks still
        # reports the real size, so a client can tell the list was cut short.
        if total <= CONTENT_UNPAGED_MAX_CHUNKS:
            payloads = repository.chunks_for_filename(settings, filename)
        else:
            payloads = (
                repository.chunks_in_ordinal_range(
                    settings, filename, 1, CONTENT_UNPAGED_MAX_CHUNKS
                )
                # A legacy document with no ordinals to range over: only the first
                # slice is read (reading it all scrolled every payload of a document
                # already known to be too big).
                or repository.chunks_for_filename(
                    settings, filename, limit=CONTENT_UNPAGED_MAX_CHUNKS
                )
            )
        return DocumentContentResponse(
            filename=filename,
            chunks=[content_chunk(payload) for payload in payloads],
            total_chunks=total,
        )
    target_found: bool | None = None
    if around is not None:
        ordinal = repository.chunk_ordinal_of(settings, filename, around)
        target_found = ordinal is not None
        # A chunk a re-index replaced: show the start of the document instead.
        center = ordinal if ordinal is not None else 1
        first, last = max(1, center - radius), center + radius
    else:
        first = start if start is not None else 1
        last = end if end is not None else first + 2 * CONTENT_MAX_RADIUS
        if last < first:
            raise HTTPException(status_code=422, detail="`end` must not be before `start`.")
        last = min(last, first + 2 * CONTENT_MAX_RADIUS)
    payloads = repository.chunks_in_ordinal_range(settings, filename, first, last)
    return DocumentContentResponse(
        filename=filename,
        chunks=[content_chunk(payload) for payload in payloads],
        total_chunks=total,
        target_found=target_found,
    )


def _original_is_older(
    repository: VectorRepository, settings: AppSettings, store: RawDocumentStore, name: str
) -> bool:
    """``original_is_outdated`` for a download: one point read, and the document's
    metadata only when that disagrees. A download works without the index, so one that
    can't be asked is no reason to refuse it."""

    try:
        indexed = repository.content_sha256_of(settings, name)
        if indexed is None or store.content_sha256(name) in (None, indexed):
            return False
        if name in indexing_now(settings):
            return False  # between its new passages and its new original
        meta = repository.document_metadata(settings, name)
        return meta is not None and original_is_outdated(repository, settings, store, name, meta)
    except Exception:  # noqa: BLE001 - see above
        logger.warning("Could not check the original of %r against the index.", name)
        return False


# Guarded at least as strictly as GET /documents/{filename}/content above: raw
# original bytes are strictly more sensitive than derived chunk text. Returns 404
# both when raw_document_dir is unset (feature off) and when it's set but this
# particular filename predates the feature or was never stored — the client sees
# the same "not found" either way, not a distinct "feature unavailable" state.
@router.get("/documents/{filename:path}/original", dependencies=[Depends(require_api_key)])
def document_original(
    filename: str,
    raw_store: RawDocumentStoreDep,
    settings: SettingsDep,
    repository: VectorRepositoryDep,
) -> Response:
    filename = stored_filename(filename)
    path = raw_store.path(filename) if raw_store is not None else None
    if raw_store is None or path is None:
        raise DocumentNotFoundError(f"No stored original for '{filename}'.")
    if _original_is_older(repository, settings, raw_store, filename):
        raise DocumentNotFoundError(
            f"The stored original of '{filename}' is an older version than the one "
            "indexed. Upload the file again to have it kept."
        )
    # Open before building the response. FileResponse re-stats and opens the path
    # only when the response is sent, so a DELETE landing in between turned this
    # 404 into a 500; an already-open handle keeps streaming the bytes it opened
    # even if the file is unlinked meanwhile.
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        raise DocumentNotFoundError(f"No stored original for '{filename}'.") from None
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    # Headers from FileResponse (given the stat, it does no I/O of its own): it
    # RFC 5987-encodes the name — a hand-built latin-1 header 500'd on any
    # non-Latin-1 filename and broke on one containing a quote.
    template = FileResponse(
        path,
        media_type=media_type,
        # A name with folders is downloaded under its last part.
        filename=PurePosixPath(filename).name,
        stat_result=os.fstat(handle.fileno()),
        headers={"X-Content-Type-Options": "nosniff"},
    )
    headers = {
        name: value
        for name, value in template.headers.items()
        # Ranges need seeking the streamed body can't do; its own type is set below.
        if name not in ("accept-ranges", "content-type")
    }

    def chunks() -> Iterator[bytes]:
        with handle:
            while block := handle.read(_ORIGINAL_CHUNK_BYTES):
                yield block

    audit("document.download", workspace=workspace_of(settings), filename=filename)

    # Closing: a client that leaves mid-download lets go of the file at once.
    return ClosingStreamingResponse(chunks(), media_type=media_type, headers=headers)

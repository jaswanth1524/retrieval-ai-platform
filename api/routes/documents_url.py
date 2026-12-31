"""Document routes that fetch from the web (URL_INGEST_ENABLED): a page, a sitemap or feed
of pages, a zip at a URL, and refreshing a document from where it came from. Moved out
of ``documents_write`` (pass 34); registered right after it."""

from __future__ import annotations

import dataclasses
import functools
import io
import logging
import tempfile
import threading
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from api.audit import audit
from api.dependencies import (
    get_url_refresh_state_store,
    require_full_key,
)
from api.document_names import (
    FilenameConflictError,
    indexing_now,
    known_filenames,
    refuse_near_duplicate_name,
    stored_filename,
)
from api.document_ops import (
    PageRedirectedError,
    enqueue_refreshed,
    free_or_from,
    held_by_another_source,
    record_final_url,
    refresh_validators,
    refuse_redirected,
)
from api.documents import (
    DocumentError,
    DocumentNotFoundError,
    DocumentSource,
    normalize_document_name,
    normalize_tags,
)
from api.imports import spool_directory
from api.jobs import JobStore
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.routes.deps import (
    IngestQueueDep,
    RawDocumentStoreDep,
    SettingsDep,
    VectorRepositoryDep,
)
from api.routes.documents_common import (
    _fetch_for_ingest,
    _url_fetch_slots,
)
from api.routes.documents_write import _ENTRIES_PER_DOCUMENT, spool_and_start
from api.schemas import (
    ArchiveUploadResponse,
    ArchiveUrlIngestRequest,
    DocumentJobAcceptedResponse,
    DocumentRefreshRequest,
    DocumentRefreshResponse,
    SitemapIngestRequest,
    SitemapIngestResponse,
    SitemapPageResponse,
    UrlIngestRequest,
)
from api.settings import AppSettings
from api.sitemap import (
    KnownPage,
    PageImport,
    read_sitemap,
    start_page_import,
    tried_pages,
    without_fragment,
)
from api.storage import require_free_space, require_import_room
from api.url_fetch import (
    FetchedDocument,
    fetch_document,
    final_address,
    loggable_url,
)
from api.url_refresh import record_check
from api.url_refresh_state import RefreshStateStore
from api.workspaces import workspace_of
from api.zip_safety import too_many_entries

logger = logging.getLogger("api.routes.documents")

router = APIRouter()

# A sitemap read (its listing, robots.txt and child sitemaps) gets this many fetches'
# worth of URL_INGEST_TIMEOUT_SECONDS in all: one index of slow children held a fetch
# slot for twelve timeouts in a row.
SITEMAP_READ_BUDGET_FETCHES = 3


def _names_and_sources(
    repository: VectorRepository,
    settings: AppSettings,
    counter_mode: str = "hf",
    raw_store: RawDocumentStore | None = None,
    jobs: JobStore | None = None,
) -> tuple[dict[str, str | None], dict[str, KnownPage]]:
    """Every name in use, with the URL its document came from (None for an upload, also
    one in flight); and each fetched document by its URL."""

    validators = refresh_validators(settings, counter_mode, raw_store)
    names: dict[str, str | None] = dict.fromkeys(indexing_now(settings))
    pages: dict[str, KnownPage] = {}
    # A page still being indexed (an import just before this one, a URL just added) is
    # that page: without its source here it was stored again under a longer name.
    if names and jobs is not None:
        coming: dict[str, set[str | None]] = {}
        for job in jobs.list_active(workspace_of(settings)):
            url = without_fragment(job.source_url) if job.source_url else None
            coming.setdefault(job.filename, set()).add(url)
        for name in names:
            # One name with an upload in flight too could end as either.
            if len(sources := coming.get(name, {None})) == 1:
                (names[name],) = sources
                if names[name] is not None:
                    pages[str(names[name])] = KnownPage(None, name=name)
    for name, meta in repository.filename_metadata(settings).items():
        source = without_fragment(meta.source_url) if meta.source_url else None
        names[name] = source
        if source:
            # One cut off part way, out of date here or without its original is fetched
            # again, whatever the sitemap's lastmod.
            sent = None if meta.incomplete else validators(name, meta)
            page = KnownPage(None) if sent is None else KnownPage(meta.uploaded_at, *sent)
            pages[source] = dataclasses.replace(page, name=name, final_url=meta.source_final_url)
    return names, pages


def page_state(before: KnownPage | None, listed: float | None) -> str:
    """What a sitemap import would do with a page (its dry run): ``new``, ``unchanged``
    (skipped, as ``run_page_import`` skips it) or ``check`` (fetched conditionally)."""

    if before is None:
        return "new"
    if before.uploaded_at is not None and listed is not None and listed <= before.uploaded_at:
        return "unchanged"
    return "check"


def checked_folder(folder: str | None) -> str | None:
    """A ``folder`` to keep fetched documents under, checked as a document name's
    folders are (400 otherwise); None for none."""

    if folder is None or not folder.strip("/ "):
        return None
    cleaned = folder.strip().strip("/")
    try:
        normalize_document_name(f"{cleaned}/x.txt")
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=f"Not a usable folder: {exc}") from exc
    return cleaned


def in_folder(fetched: FetchedDocument, folder: str | None) -> FetchedDocument:
    """``fetched`` named under ``folder`` (unchanged without one, or for a page that is
    as it was: a 304 brings no name)."""

    if folder is None or fetched.not_modified:
        return fetched
    return dataclasses.replace(
        fetched, filename=normalize_document_name(f"{folder}/{fetched.filename}")
    )


# A site's pages from its sitemap (or sitemap index, RSS or Atom feed): read now, its
# pages fetched and queued one by one in the background (api/sitemap.py). The full key
# and URL_INGEST_ENABLED, as /documents/from-url.
@router.post(
    "/documents/from-sitemap",
    response_model=SitemapIngestResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        400: {"description": "Not a sitemap or feed, or it could not be fetched."},
        404: {"description": "URL ingest is not enabled (URL_INGEST_ENABLED)."},
        429: {"description": "Too many URL fetches are running."},
    },
)
async def add_from_sitemap(
    request: SitemapIngestRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
) -> SitemapIngestResponse:
    if not settings.url_ingest_enabled:
        raise HTTPException(status_code=404, detail="URL ingest is not enabled.")
    folder = checked_folder(request.folder)
    given_tags = normalize_tags(request.tags) if request.tags else None
    await run_in_threadpool(repository.ensure_writable, settings)
    require_free_space(settings, settings.raw_document_dir)
    if not request.dry_run:
        require_import_room(settings, sitemap=True)
    limit = min(
        request.max_pages or int(settings.sitemap_max_pages), int(settings.sitemap_max_pages)
    )

    def fetch_listing(url: str) -> FetchedDocument:
        # A name only so the fetch takes any content type (XML isn't one DocRAG indexes);
        # the listing is read here, never indexed.
        return fetch_document(
            url,
            settings,
            filename="sitemap.txt",
            same_host_redirects=request.same_host_redirects,
        )

    read_index = functools.partial(
        _names_and_sources,
        repository,
        settings,
        queue.ingest_service.counter_mode,
        raw_store,
        queue.job_store,
    )
    # Which pages the limit goes to; read again below, as the listing can take a minute.
    _, indexed = await run_in_threadpool(read_index)
    if not _url_fetch_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Too many URL fetches are running. Try again in a moment.",
            headers={"Retry-After": "5"},
        )
    try:
        found = await run_in_threadpool(
            read_sitemap,
            request.url,
            fetch_listing,
            same_host=request.same_host,
            limit=limit,
            budget_seconds=SITEMAP_READ_BUDGET_FETCHES * float(settings.url_ingest_timeout_seconds),
            indexed=indexed,
            tried=tried_pages(workspace_of(settings)),
        )
    finally:
        _url_fetch_slots.release()
    notes = [f"{loggable_url(where)}: {why}" for where, why in found.problems]
    known, indexed = await run_in_threadpool(read_index)
    if request.dry_run:
        return SitemapIngestResponse(
            urls=found.urls,
            left_out=found.left_out,
            child_sitemaps=len(found.child_sitemaps),
            pages=[
                SitemapPageResponse(
                    url=url, state=page_state(indexed.get(url), found.lastmods.get(url))
                )
                for url in found.urls
            ],
            notes=notes,
        )

    def fetch_page(
        url: str, has_room: Callable[[int], bool], etag: str | None, modified: str | None
    ) -> FetchedDocument:
        return in_folder(
            fetch_document(
                url,
                settings,
                has_room=has_room,
                etag=etag,
                last_modified=modified,
                same_host_redirects=request.same_host_redirects,
            ),
            folder,
        )

    status = start_page_import(
        found.urls,
        PageImport(
            queue=queue,
            raw_store=raw_store,
            fetch=fetch_page,
            tags=given_tags,
            refresh_minutes=request.refresh_minutes,
            known=known,
            indexed=indexed,
            lastmods=found.lastmods,
            still_ours=functools.partial(free_or_from, repository, settings),
            reread=read_index,
            keep_final_url=functools.partial(record_final_url, repository, settings, raw_store),
        ),
        url=request.url,
        problems=found.problems,
    )
    logger.info(
        "Adding %d page(s) from the sitemap %s.", len(found.urls), loggable_url(request.url)
    )
    return SitemapIngestResponse(
        urls=found.urls,
        left_out=found.left_out,
        child_sitemaps=len(found.child_sitemaps),
        import_id=status.id,
        notes=notes,
    )


# A zip of documents at a URL: fetched within the URL-ingest guards (public addresses,
# MAX_IMPORT_BYTES, the deadline), then imported in the background as an uploaded one
# sent with background=true is. Follow it with GET /documents/imports/{import_id}.
_archive_fetches = threading.BoundedSemaphore(1)


@router.post(
    "/documents/archive-from-url",
    response_model=ArchiveUploadResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        400: {"description": "The URL couldn't be fetched, or isn't a zip."},
        404: {"description": "URL ingest is off (URL_INGEST_ENABLED)."},
    },
)
async def upload_archive_from_url(
    request: ArchiveUrlIngestRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
) -> ArchiveUploadResponse:
    if not settings.url_ingest_enabled:
        raise HTTPException(status_code=404, detail="URL ingest is not enabled.")
    given_tags = normalize_tags(request.tags) if request.tags else None
    await run_in_threadpool(repository.ensure_writable, settings)
    directory = spool_directory(settings.import_spool_dir)
    require_import_room(settings)
    require_free_space(settings, directory or tempfile.gettempdir())
    # One archive download at a time: each is held whole in memory (up to
    # MAX_IMPORT_BYTES, twice while it is copied out), and four at once came near the
    # container's memory limit.
    if not _archive_fetches.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="Another archive is being downloaded; try again when it has finished.",
            headers={"Retry-After": "30"},
        )
    try:
        fetched = await _fetch_for_ingest(
            queue,
            functools.partial(
                fetch_document,
                request.url,
                settings,
                has_room=lambda size: True,
                archive=True,
                same_host_redirects=request.same_host_redirects,
            ),
            # Spooled and imported in the background, waiting for room as it goes: a
            # full indexing queue is no reason to refuse the download.
            needs_room=False,
        )
    finally:
        _archive_fetches.release()
    if too_many_entries(
        io.BytesIO(fetched.content), int(settings.max_archive_members) * _ENTRIES_PER_DOCUMENT
    ):
        raise HTTPException(
            status_code=400,
            detail=f"The zip lists far more entries than {settings.max_archive_members} "
            "documents could need (MAX_ARCHIVE_MEMBERS); split it.",
        )
    return await run_in_threadpool(
        spool_and_start,
        io.BytesIO(fetched.content),
        fetched.filename,
        directory,
        repository,
        settings,
        queue,
        raw_store,
        given_tags,
        request.keep_paths,
    )


# The server downloads the document (URL_INGEST_ENABLED, off by default) and it
# takes the upload's path from there: same name checks, backlog, job and polling.
# api/url_fetch.py guards against fetching private addresses (SSRF).
@router.post(
    "/documents/from-url",
    response_model=DocumentJobAcceptedResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        404: {"description": "URL ingest is off (URL_INGEST_ENABLED)."},
        409: {
            "description": "The remote server named the document after one already "
            "indexed (pass `filename` to replace it); or, with stored originals, the "
            "name differs from an existing document's only by letter case or accents."
        },
    },
)
async def upload_document_from_url(
    request: UrlIngestRequest,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
) -> DocumentJobAcceptedResponse:
    if not settings.url_ingest_enabled:
        raise HTTPException(status_code=404, detail="URL ingest is not enabled.")
    folder = checked_folder(request.folder)
    given_tags = normalize_tags(request.tags) if request.tags else None
    await run_in_threadpool(repository.ensure_writable, settings)
    require_free_space(settings, settings.raw_document_dir)
    fetched = await _fetch_for_ingest(
        queue,
        functools.partial(
            fetch_document,
            request.url,
            settings,
            filename=request.filename,
            has_room=queue.backlog.has_room,
            same_host_redirects=request.same_host_redirects,
        ),
    )
    fetched = in_folder(fetched, folder)
    url = request.url.strip()
    # Naming the document (`filename`) says which one to replace, as it always has;
    # a name taken from the URL alone doesn't.
    replacing = request.replace or bool((request.filename or "").strip())
    if not replacing and await run_in_threadpool(
        held_by_another_source, repository, settings, fetched.filename, url
    ):
        raise HTTPException(
            status_code=409,
            detail=f"A document named '{fetched.filename}' is already indexed from "
            "another source; it was not replaced. Give this one a name (`filename` in "
            "the API, --name on the CLI), or replace it (`replace`, --replace).",
        )
    if raw_store is not None or fetched.remote_named:
        known = await run_in_threadpool(known_filenames, repository, settings)
        # A name the remote server picked (Content-Disposition, a redirect) must not
        # replace a document already here. One indexed from another source was refused
        # above; what is left is a name being indexed right now, whose source isn't
        # known yet. The same URL added again keeps its name and is replaced as an
        # upload would be, and `replace` says to go ahead either way.
        indexed = await run_in_threadpool(repository.content_identity, settings, fetched.filename)
        if (
            fetched.remote_named
            and not request.replace
            and indexed is None
            and fetched.filename in known
        ):
            raise HTTPException(
                status_code=409,
                detail=f"The server at that URL names the document "
                f"'{fetched.filename}', and a document with that name is being "
                "indexed; it was not replaced. Wait for it, give this one a name "
                "(`filename` in the API, --name on the CLI), or replace it (`replace`, "
                "--replace).",
            )
        if raw_store is not None:
            try:
                refuse_near_duplicate_name(fetched.filename, known)
            except FilenameConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    logger.info(
        "Fetched %s (%d bytes) for indexing.",
        loggable_url(fetched.final_url),
        len(fetched.content),
    )
    accepted = await run_in_threadpool(
        queue.enqueue,
        filename=fetched.filename,
        content=fetched.content,
        raw_store=raw_store,
        # The URL asked for (not where a redirect went): what a refresh fetches again.
        source=DocumentSource(
            request.url.strip(),
            fetched.etag,
            fetched.last_modified,
            request.refresh_minutes,
            final_url=final_address(fetched.final_url),
        ),
        tags=given_tags,
        dedupe=True,
        kind="url",
        precondition=(
            None if replacing else free_or_from(repository, settings, fetched.filename, url)
        ),
    )
    await run_in_threadpool(
        audit,
        "document.upload_from_url",
        workspace=workspace_of(settings),
        filename=fetched.filename,
        url=loggable_url(request.url.strip()),
        size=len(fetched.content),
        job_id=accepted.job_id,
        **({"tags": list(given_tags)} if given_tags else {}),
    )
    return accepted


# Fetches a URL-ingested document again from where it came from, conditionally: a
# server that says nothing changed (304) costs no download and no job.
@router.post(
    "/documents/{filename:path}/refresh",
    response_model=DocumentJobAcceptedResponse | DocumentRefreshResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
    responses={
        200: {
            "model": DocumentRefreshResponse,
            "description": "Unchanged at the source (304); nothing was fetched.",
        },
        404: {"description": "No such document, it wasn't fetched by URL, or URL ingest is off."},
        409: {
            "description": "The document is being indexed; or its URL now leads to another "
            "page (`redirected_to`), which replaces it only with `accept_redirect`."
        },
    },
)
async def refresh_document_from_url(
    filename: str,
    repository: VectorRepositoryDep,
    settings: SettingsDep,
    queue: IngestQueueDep,
    raw_store: RawDocumentStoreDep,
    refresh_state: Annotated[RefreshStateStore, Depends(get_url_refresh_state_store)],
    request: DocumentRefreshRequest | None = None,
) -> DocumentJobAcceptedResponse | Response:
    if not settings.url_ingest_enabled:
        raise HTTPException(status_code=404, detail="URL ingest is not enabled.")
    name = stored_filename(filename)
    meta = await run_in_threadpool(repository.document_metadata, settings, name)
    if meta is None:
        raise DocumentNotFoundError(f"No indexed document named '{name}'.")
    if not meta.source_url:
        raise HTTPException(
            status_code=404, detail=f"'{name}' was uploaded, not fetched from a URL."
        )
    # As a first fetch: the new original is saved after indexing, and a disk too full
    # for it left the document with no original at all.
    require_free_space(settings, settings.raw_document_dir)
    if name in await run_in_threadpool(indexing_now, settings):
        # A second click would fetch again and queue a job that can only fail as
        # "changed while it was being fetched" once the first one lands.
        raise HTTPException(
            status_code=409, detail=f"'{name}' is being indexed; refresh it once that finishes."
        )
    await run_in_threadpool(repository.ensure_writable, settings)
    validators = refresh_validators(settings, queue.ingest_service.counter_mode, raw_store)
    sent = await run_in_threadpool(lambda: validators(name, meta))
    accept_redirect = request is not None and request.accept_redirect
    # Accepting another address: its own answer, not a "not modified" to this one's ETag.
    etag, last_modified = (None if accept_redirect else sent) or (None, None)
    fetched = await _fetch_for_ingest(
        queue,
        functools.partial(
            fetch_document,
            meta.source_url,
            settings,
            # Its own name, whatever the server calls it now; without its folders, which
            # a fetched name can't carry (a long one was refused).
            filename=name.rpartition("/")[2],
            has_room=queue.backlog.has_room,
            etag=etag,
            last_modified=last_modified,
        ),
    )
    if not accept_redirect:
        try:
            refuse_redirected(name, meta, fetched)
        except PageRedirectedError:
            await run_in_threadpool(record_check, refresh_state, settings, name, meta, "redirected")
            raise
    if fetched.not_modified:
        if meta.source_final_url is None:
            await run_in_threadpool(
                record_final_url,
                repository,
                settings,
                raw_store,
                name,
                meta.source_url,
                fetched.final_url,
            )
        # A check like the scheduled one's: its next pass waits from here.
        await run_in_threadpool(record_check, refresh_state, settings, name, meta, "unchanged")
        return Response(
            content=DocumentRefreshResponse(filename=name).model_dump_json(),
            status_code=200,
            media_type="application/json",
        )
    accepted = await run_in_threadpool(
        functools.partial(
            enqueue_refreshed,
            name,
            meta.source_url,
            fetched,
            queue,
            raw_store,
            expected=meta,
            repository=repository,
        )
    )
    await run_in_threadpool(record_check, refresh_state, settings, name, meta, "queued")
    await run_in_threadpool(
        audit,
        "document.refresh",
        workspace=workspace_of(settings),
        filename=name,
        job_id=accepted.job_id,
    )
    return accepted

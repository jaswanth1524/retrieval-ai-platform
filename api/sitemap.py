"""Adding a site's pages from its sitemap or feed (``POST /documents/from-sitemap``).

The sitemap (or sitemap index, RSS or Atom feed) is read when the request arrives; the
pages it lists are then fetched one by one in the background, each through the same
guarded fetch as ``/documents/from-url`` (public addresses only, size and time caps,
the shared fetch slots) and queued as a ``url`` job, so they show in the job list as
they go. Only pages on the sitemap's own host by default, at most SITEMAP_MAX_PAGES.
"""

from __future__ import annotations

import dataclasses
import email.utils
import hashlib
import io
import logging
import re
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath
from urllib.parse import SplitResult, unquote, urldefrag, urljoin, urlsplit
from xml.etree import ElementTree

from fastapi import HTTPException

from api.audit import audit
from api.documents import DocumentError, DocumentSource
from api.ingest_jobs import IngestQueue
from api.parsers.common import declares_dtd
from api.raw_documents import RawDocumentStore
from api.url_fetch import (
    BacklogFullError,
    FetchedDocument,
    UrlBusyError,
    can_be_fetched,
    fetch_slots,
    final_address,
    loggable_url,
    redirected_elsewhere,
)
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)

# Child sitemaps of a sitemap index read, at most.
MAX_CHILD_SITEMAPS = 10
# Entries read from one listing, at most: the sitemap protocol's own limit. Past it a
# listing is out of spec, and 2 million short entries held as tuples cost ~400 MB.
MAX_LISTED_ENTRIES = 50_000
# A full indexing queue is waited out this many times, this long each, per page.
_BACKLOG_RETRIES = 30
_BACKLOG_WAIT_SECONDS = 10.0
# A page answered 429 or 503 is asked for again after what Retry-After says, at most this
# long, or else after these pauses; one import waits at most this long in all (others
# wait behind it), and stops asking a site that refused two pages in a row to the end.
MAX_BUSY_WAIT_SECONDS = 120.0
MAX_BUSY_TOTAL_SECONDS = 900.0
_BUSY_PAUSES = (2.0, 5.0, 10.0)
_BUSY_PAGES_IN_A_ROW = 2
# An import that waited longer than this for the worker reads the index again first.
_REREAD_AFTER_SECONDS = 5.0

_pending_lock = threading.Lock()
# One import at a time, its pages one after another: a sitemap of a hundred pages must
# not take every fetch slot from the users adding single URLs.
_pool: ThreadPoolExecutor | None = None


# Set by ``shutdown_imports``: a sitemap started while the lifespan exits is refused,
# not run on a new pool nothing would shut down.
_closed = False


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pending_lock:
        if _closed:
            raise RuntimeError("sitemap imports are shut down")
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docrag-sitemap")
        return _pool


class SitemapError(DocumentError):
    """Not a sitemap or feed this reads (a 400)."""


@dataclass(frozen=True)
class SitemapPages:
    urls: list[str]
    # Listed but left out: another host, no usable address, a duplicate, or past the cap.
    left_out: int
    # The listing was a sitemap index; these are its sitemaps, read for pages.
    child_sitemaps: list[str]
    # Each page's last change as the listing gives it (pages without one are absent).
    lastmods: dict[str, float] = field(default_factory=dict)
    # What wasn't read, as (url, why) for the answer and the import's status: child
    # sitemaps that failed, or that a limit left out.
    problems: list[tuple[str, str]] = field(default_factory=list)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _joined(base_url: str, url: str) -> str:
    """``url`` made absolute; as it is when it can't be read as one ("http://[x")."""

    try:
        return urljoin(base_url, url)
    except ValueError:
        return url


def without_fragment(url: str) -> str:
    """``url`` without its "#part", which no server is sent."""

    try:
        return urldefrag(url).url
    except ValueError:
        return url


def _split(url: str) -> SplitResult | None:
    """``url``'s parts, None when it can't be read: one such entry failed the whole
    sitemap (it is left out, like another site's)."""

    try:
        return urlsplit(url)
    except ValueError:
        return None


def listed_urls(xml: bytes, base_url: str) -> tuple[list[str], list[str]]:
    """The page URLs a sitemap, RSS or Atom feed lists, and (for a sitemap index) its
    child sitemaps, in document order."""

    entries, children = listed_entries(xml, base_url)
    return [url for url, _ in entries], children


_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _parse_lastmod(text: str | None) -> float | None:
    """A sitemap ``<lastmod>`` / Atom ``<updated>`` (W3C datetime or a date) or an RSS
    ``<pubDate>`` (RFC 822) as epoch seconds; None when absent or unreadable."""

    value = (text or "").strip()
    if not value:
        return None
    # A date with no time ("2026-11-07", common in sitemaps) could be any time that day:
    # read as its end, so a page changed the afternoon after it was indexed that morning
    # isn't skipped as unchanged.
    if _DATE_ONLY_RE.fullmatch(value):
        value += "T23:59:59+00:00"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        try:
            moment = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def listed_entries(xml: bytes, base_url: str) -> tuple[list[tuple[str, float | None]], list[str]]:
    """``listed_urls`` with each page's last change as the listing gives it (sitemap
    ``<lastmod>``, RSS ``<pubDate>``, Atom ``<updated>``; None without one).

    Read as a stream, each entry let go once it is read: a whole tree of a 50 MB
    sitemap of short entries peaked near 1 GB."""

    if declares_dtd(xml):
        raise SitemapError("The sitemap declares a DTD or entities; it was not read.")
    pages: list[str] = []
    changed: list[float | None] = []
    children: list[str] = []
    kind: str | None = None
    open_elements: list[ElementTree.Element] = []

    def text_of(entry: ElementTree.Element, name: str) -> str | None:
        found = next((child for child in entry if _local(child.tag) == name), None)
        return found.text if found is not None else None

    def read(entry: ElementTree.Element) -> bool:
        """Take what ``entry`` lists; True when it was an entry (and can go)."""

        name = _local(entry.tag)
        if len(pages) + len(children) >= MAX_LISTED_ENTRIES:
            return name in ("url", "sitemap", "item", "entry")
        if kind == "urlset" and name == "url" and len(open_elements) == 1:
            pages.append((text_of(entry, "loc") or "").strip())
            changed.append(_parse_lastmod(text_of(entry, "lastmod")))
        elif kind == "sitemapindex" and name == "sitemap" and len(open_elements) == 1:
            children.extend((loc.text or "").strip() for loc in entry if _local(loc.tag) == "loc")
        elif kind == "rss" and name == "item":
            addresses = [(link.text or "").strip() for link in entry if _local(link.tag) == "link"]
            if not any(addresses):
                # RSS 2.0: a guid is the item's address unless it says it isn't.
                addresses = [
                    address
                    for guid in entry
                    if _local(guid.tag) == "guid"
                    and guid.get("isPermaLink", "true").strip().lower() != "false"
                    and (address := (guid.text or "").strip()).startswith(("http://", "https://"))
                ]
            for address in addresses:
                pages.append(address)
                changed.append(_parse_lastmod(text_of(entry, "pubDate")))
        elif kind == "feed" and name == "entry" and len(open_elements) == 1:
            links = [link for link in entry if _local(link.tag) == "link"]
            chosen = next((link for link in links if link.get("rel") in (None, "alternate")), None)
            if chosen is not None and chosen.get("href"):
                pages.append(chosen.get("href", "").strip())
                changed.append(_parse_lastmod(text_of(entry, "updated")))
        else:
            return False
        return True

    try:
        for event, element in ElementTree.iterparse(io.BytesIO(xml), events=("start", "end")):  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
            if event == "start":
                if kind is None:
                    kind = _local(element.tag)
                    if kind not in ("urlset", "sitemapindex", "rss", "feed"):
                        raise SitemapError(
                            "That URL is not a sitemap, sitemap index, RSS or Atom feed."
                        )
                open_elements.append(element)
                continue
            open_elements.pop()
            if read(element) and open_elements:
                # The entry and the ones before it are read: let them go.
                open_elements[-1].clear()
    except ElementTree.ParseError as exc:
        raise SitemapError("That URL is not a sitemap or feed (not XML).") from exc
    if kind is None:
        raise SitemapError("That URL is not a sitemap or feed (not XML).")
    return (
        [(_joined(base_url, url), when) for url, when in zip(pages, changed, strict=True) if url],
        [_joined(base_url, url) for url in children if url],
    )


def select_pages(
    urls: list[str],
    base_url: str,
    *,
    same_host: bool,
    limit: int,
    rank: Callable[[str], tuple[int, float]] | None = None,
) -> tuple[list[str], int]:
    """The pages to fetch: http(s), on the sitemap's host when ``same_host``, each once,
    at most ``limit`` (the lowest by ``rank``, else the first), in the listing's order;
    and how many were left out."""

    host = _host_of(base_url)
    kept = [url for url in dict.fromkeys(urls) if _usable(url, host if same_host else None)]
    if rank is not None and len(kept) > limit:
        chosen = set(sorted(kept, key=rank)[:limit])
        kept = [url for url in kept if url in chosen]
    return kept[:limit], len(urls) - len(kept[:limit])


def _host_of(url: str) -> str | None:
    parts = _split(url)
    return None if parts is None else (parts.hostname or "").lower()


def _usable(url: str, host: str | None) -> bool:
    """A page the fetcher would try, on ``host`` (any when None)."""

    return (host is None or _host_of(url) == host) and can_be_fetched(url)


def _ranked(
    indexed: Mapping[str, KnownPage],
    tried: Mapping[str, float],
    changed: Mapping[str, float | None],
) -> Callable[[str], tuple[int, float]]:
    """Which pages the limit goes to first: those not indexed yet; then the ones to look
    at again, the longest unread first (a page that can't be read is one of them, not
    first at every run); last, those the listing itself says haven't changed."""

    def rank(url: str) -> tuple[int, float]:
        page, last = indexed.get(url), tried.get(url)
        if page is None:
            return (0, 0.0) if last is None else (1, last)
        at = page.uploaded_at
        listed = changed.get(url)
        if at is not None and listed is not None and listed <= at:
            return 2, 0.0
        return 1, max(at or 0.0, last or 0.0)

    return rank


def read_sitemap(
    url: str,
    fetch: Callable[[str], FetchedDocument],
    *,
    same_host: bool,
    limit: int,
    budget_seconds: float | None = None,
    indexed: Mapping[str, KnownPage] | None = None,
    tried: Mapping[str, float] | None = None,
) -> SitemapPages:
    """The pages ``url`` lists (one level of a sitemap index followed). A gzipped
    sitemap (``.xml.gz``) is read; a site's ``robots.txt`` — named, or found at the
    root when the root itself isn't a sitemap — gives its ``Sitemap:`` lines.

    ``budget_seconds`` bounds the whole read: each fetch has its own timeout, and an
    index of slow child sitemaps held a URL fetch slot for minutes. Children not
    started in time are skipped (the pages already listed are kept).

    ``indexed`` and ``tried`` (``tried_pages``) say which pages the limit is spent on
    first (``_ranked``): a site larger than the limit is complete after a few runs."""

    indexed, tried = indexed or {}, tried or {}
    deadline = None if budget_seconds is None else time.monotonic() + budget_seconds
    listing = fetch(url)
    if _is_robots(listing.final_url):
        entries: list[tuple[str, float | None]] = []
        children = _robots_sitemaps(_gunzipped(listing.content), listing.final_url)
        if not children:
            raise SitemapError("That robots.txt names no sitemap.")
    else:
        try:
            entries, children = listed_entries(_gunzipped(listing.content), listing.final_url)
        except SitemapError:
            if urlsplit(listing.final_url).path not in ("", "/"):
                raise
            # A site's address: its robots.txt says where the sitemaps are.
            robots = fetch(urljoin(listing.final_url, "/robots.txt"))
            entries = []
            children = _robots_sitemaps(_gunzipped(robots.content), robots.final_url)
            if not children:
                raise
    problems: list[tuple[str, str]] = []

    def not_read(count: int, why: str) -> None:
        logger.warning(
            "Sitemap %s: %d child sitemap(s) not read: %s.",
            loggable_url(listing.final_url),
            count,
            why,
        )
        problems.append((listing.final_url, f"{count} of its sitemaps not read: {why}"))

    host = _host_of(listing.final_url)
    if same_host:
        # As for pages: a sitemap index (or robots.txt) on one site naming sitemaps on
        # others would have this server fetch whatever hosts it lists.
        own = [child for child in children if _host_of(child) == host]
        if len(own) < len(children):
            not_read(len(children) - len(own), "on another site")
        children = own
    # Usable pages nobody has asked for yet: enough of them end the reading. Counting
    # every entry instead, a first sitemap of known pages hid the new ones in the next.
    unseen: set[str] = set()

    def count_unseen(listed: list[tuple[str, float | None]]) -> None:
        for address, _ in listed:
            page = without_fragment(address)
            if page not in indexed and page not in tried:
                if page not in unseen and _usable(page, host if same_host else None):
                    unseen.add(page)

    count_unseen(entries)
    for position, child in enumerate(children[:MAX_CHILD_SITEMAPS]):
        unread = len(children[:MAX_CHILD_SITEMAPS]) - position
        if len(unseen) >= limit:
            not_read(unread, f"the limit of {limit} pages was reached; add it again for the rest")
            break
        if len(entries) >= MAX_LISTED_ENTRIES:
            not_read(unread, "too many pages are listed; add them by their own address")
            break
        if deadline is not None and time.monotonic() >= deadline:
            not_read(unread, "out of time")
            break
        try:
            more, deeper = listed_entries(_gunzipped(fetch(child).content), child)
        except (DocumentError, OSError) as exc:
            logger.warning("Sitemap %s could not be read: %s", loggable_url(child), exc)
            # Not the error's text: the import status is shown to read-only keys.
            problems.append((child, "this sitemap could not be read"))
            continue
        if deeper:
            problems.append((child, "it lists sitemaps of its own, which were not read"))
        more = more[: MAX_LISTED_ENTRIES - len(entries)]
        entries.extend(more)
        count_unseen(more)
    if len(children) > MAX_CHILD_SITEMAPS:
        not_read(
            len(children) - MAX_CHILD_SITEMAPS,
            f"at most {MAX_CHILD_SITEMAPS} are; add them by their own address",
        )
    # "/changelog#v2" and "/changelog#v1" are one page, changed when the later of them was.
    changed: dict[str, float | None] = {}
    for listed, when in entries:
        page = without_fragment(listed)
        changed[page] = max(filter(None, (when, changed.get(page))), default=None)
    # A page listed again counts as left out.
    pages = [without_fragment(listed) for listed, _ in entries]
    selected, left_out = select_pages(
        pages,
        listing.final_url,
        same_host=same_host,
        limit=limit,
        rank=_ranked(indexed, tried, changed),
    )
    chosen = set(selected)
    lastmods = {page: at for page, at in changed.items() if page in chosen and at is not None}
    return SitemapPages(selected, left_out, children[:MAX_CHILD_SITEMAPS], lastmods, problems)


# A sitemap decompresses to at most this much (the protocol's own limit is 50 MB).
MAX_SITEMAP_BYTES = 50 * 1024 * 1024


def _gunzipped(content: bytes) -> bytes:
    """A gzipped sitemap's XML (``sitemap.xml.gz``, served as a file, not as
    Content-Encoding), within ``MAX_SITEMAP_BYTES``; anything else as it is."""

    if not content.startswith(b"\x1f\x8b"):
        return content
    decoder = zlib.decompressobj(wbits=31)
    try:
        data = decoder.decompress(content, MAX_SITEMAP_BYTES + 1)
    except zlib.error as exc:
        raise SitemapError("The gzipped sitemap is damaged.") from exc
    if len(data) > MAX_SITEMAP_BYTES or decoder.unconsumed_tail:
        raise SitemapError("The gzipped sitemap expands past 50 MB.")
    return data


def _is_robots(url: str) -> bool:
    return urlsplit(url).path.lower().endswith("/robots.txt")


def _robots_sitemaps(content: bytes, base_url: str) -> list[str]:
    """The ``Sitemap:`` lines of a robots.txt, in order."""

    text = content.decode("utf-8", errors="replace")
    found: list[str] = []
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "sitemap" and value.strip():
            found.append(_joined(base_url, value.strip()))
    return list(dict.fromkeys(found))


# A stored name's limit (``validate_upload_filename``), in UTF-8 bytes.
_MAX_NAME_BYTES = 255


def page_name(url: str, name: str, known: Mapping[str, str | None]) -> str:
    """The name a sitemap page is stored under: that of the document (of the same type)
    this URL already has, else ``name`` (what from-url would pick) unless a document from
    another source already holds it; then one made from the URL's host and path
    ("example.com_docs_intro.html"), in ``name``'s folder, with a short hash of the URL
    when even that is taken."""

    if name in known and known[name] == url:
        return name
    extension = PurePosixPath(name).suffix
    # Under the longer name it was given while another page held ``name``, say: with that
    # one gone, the page was stored a second time beside its old version.
    for held, source in known.items():
        if source == url and PurePosixPath(held).suffix.lower() == extension.lower():
            return held
    if name not in known:
        return name
    folder = name[: name.rfind("/") + 1]
    parts = urlsplit(url)
    segments = [segment for segment in unquote(parts.path).split("/") if segment]
    if segments and segments[-1].lower().endswith(extension.lower()) and extension:
        segments[-1] = segments[-1][: -len(extension)]
    stem = "_".join([parts.hostname or "page", *segments])
    if parts.query:
        stem += "_" + parts.query
    stem = re.sub(r"[^\w.\-]+", "_", stem).strip("._") or "page"
    candidate = folder + _within_limit(stem, extension)
    if candidate in known and known[candidate] != url:
        digest = hashlib.sha256(url.encode()).hexdigest()[:8]
        candidate = folder + _within_limit(stem, f"_{digest}{extension}")
    return candidate


def _within_limit(stem: str, suffix: str) -> str:
    room = _MAX_NAME_BYTES - len(suffix.encode())
    return stem.encode()[:room].decode(errors="ignore") + suffix


@dataclass(frozen=True)
class KnownPage:
    """A page already indexed from this URL: when, and the validators its last fetch
    left (for a conditional fetch)."""

    uploaded_at: float | None
    etag: str | None = None
    last_modified: str | None = None
    # Its document, and where its last fetch ended after redirects.
    name: str | None = None
    final_url: str | None = None


# (url, has_room, etag, last_modified) -> the fetched page (``not_modified`` on a 304).
PageFetch = Callable[[str, Callable[[int], bool], str | None, str | None], FetchedDocument]


@dataclass(frozen=True)
class PageImport:
    """What fetching one sitemap's pages needs: where to queue them, how to fetch."""

    queue: IngestQueue
    raw_store: RawDocumentStore | None
    fetch: PageFetch
    tags: tuple[str, ...] | None
    refresh_minutes: int | None
    # Every name in use, with the URL its document came from (None: an upload, or one
    # in flight): a page whose plain name holds another source's document is renamed.
    known: dict[str, str | None]
    # Pages indexed from these URLs before: skipped when the listing's last change is
    # no newer than that, else fetched conditionally (304: unchanged, not downloaded).
    indexed: Mapping[str, KnownPage] = field(default_factory=dict)
    lastmods: Mapping[str, float] = field(default_factory=dict)
    # (name, url) -> the check run under the filename lock before a page is written:
    # ``known`` was read when the import began, and an upload (or another import) that
    # took the name since must not be replaced by a page queued minutes later.
    still_ours: Callable[[str, str], Callable[[], None]] | None = None
    # ``known`` and ``indexed`` read again, for an import that waited behind others:
    # what they held when it was queued may be minutes old.
    reread: Callable[[], tuple[dict[str, str | None], Mapping[str, KnownPage]]] | None = None
    # (name, url, final URL): keep where an unchanged page's fetch ended.
    keep_final_url: Callable[[str, str, str], None] | None = None


# Problems kept per import (each "url: why"), at most.
_MAX_PROBLEMS = 50
# Imports remembered (newest), finished or not.
MAX_IMPORTS_KEPT = 50


@dataclass
class ImportStatus:
    """One sitemap import as it goes: GET /documents/sitemap-imports/{id}."""

    id: str
    url: str
    workspace: str
    total: int
    started_at: float
    queued: int = 0
    failed: int = 0
    skipped: int = 0
    # Already indexed and not changed since (the listing's date, or a 304).
    unchanged: int = 0
    # Left when the import was cancelled.
    cancelled_pages: int = 0
    finished_at: float | None = None
    problems: list[str] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    # Its pages have begun to be fetched (it no longer waits behind other imports).
    begun: bool = False
    # The collection it imports into (counted in ``_pending`` until it finishes).
    collection: str = field(default="", repr=False)
    # The pages it was given, and when each was asked for (``tried_pages``).
    pages: Sequence[str] = field(default=(), repr=False)
    tried: dict[str, float] = field(default_factory=dict, repr=False)

    @property
    def done(self) -> int:
        return self.queued + self.failed + self.skipped + self.unchanged + self.cancelled_pages

    @property
    def state(self) -> str:
        if self.finished_at is None:
            return "cancelling" if self.cancel.is_set() else "running"
        return "cancelled" if self.cancelled_pages else "done"

    def note(self, url: str, why: str) -> None:
        if len(self.problems) < _MAX_PROBLEMS:
            self.problems.append(f"{loggable_url(url)}: {why}")


_imports: OrderedDict[str, ImportStatus] = OrderedDict()


def import_status(import_id: str, workspace: str) -> ImportStatus | None:
    """An import of ``workspace``'s (another workspace's reads as unknown)."""

    with _pending_lock:
        status = _imports.get(import_id)
    return status if status is not None and status.workspace == workspace else None


def imports_of(workspace: str) -> list[ImportStatus]:
    """``workspace``'s remembered imports, newest first."""

    with _pending_lock:
        return [status for status in reversed(_imports.values()) if status.workspace == workspace]


def tried_pages(workspace: str) -> dict[str, float]:
    """When ``workspace``'s remembered imports last asked for each page, indexed since or
    not; one still going counts for all of its pages, which it is about to ask for."""

    tried: dict[str, float] = {}
    for status in reversed(imports_of(workspace)):
        asked = dict(status.tried)
        if status.finished_at is None:
            asked = dict.fromkeys(status.pages, status.started_at) | asked
        for page, at in asked.items():
            tried[page] = max(at, tried.get(page, 0.0))
    return tried


def _remember(status: ImportStatus) -> None:
    with _pending_lock:
        _imports[status.id] = status
        while len(_imports) > MAX_IMPORTS_KEPT:
            oldest = next(
                (key for key, kept in _imports.items() if kept.finished_at is not None), None
            )
            if oldest is None:
                break
            del _imports[oldest]


# Imports queued or running, by collection: a workspace can't be deleted under one
# (its later pages would be queued into a workspace already gone).
_pending: dict[str, int] = {}


def waiting_page_imports() -> int:
    """Sitemap imports queued behind another that haven't begun."""

    with _pending_lock:
        return sum(
            1 for status in _imports.values() if not status.begun and status.finished_at is None
        )


def importing_into(collection: str) -> bool:
    """A sitemap import for ``collection`` is queued or still fetching pages."""

    with _pending_lock:
        return _pending.get(collection, 0) > 0


def _release(collection: str) -> None:
    """One import into ``collection`` is over (called under ``_pending_lock``)."""

    left = _pending.get(collection, 1) - 1
    if left > 0:
        _pending[collection] = left
    else:
        _pending.pop(collection, None)


def cancel_import(status: ImportStatus) -> None:
    """Stop ``status``'s import before its next page. One still queued behind another
    import ends now, rather than when the worker reaches it."""

    with _pending_lock:
        status.cancel.set()
        if status.begun or status.finished_at is not None:
            return
        status.cancelled_pages = status.total
        status.finished_at = time.time()
        _release(status.collection)


def _collection_of(job: PageImport) -> str:
    return str(job.queue.ingest_service.settings.qdrant_collection)


def start_page_import(
    pages: list[str],
    job: PageImport,
    url: str = "",
    problems: Sequence[tuple[str, str]] = (),
) -> ImportStatus:
    """Fetch and queue ``pages`` in the background, one after another; the import's
    status, which it updates as it goes. ``problems``: what reading the listing left
    out (``SitemapPages.problems``), shown with the pages' own."""

    collection = _collection_of(job)
    status = ImportStatus(
        id=str(uuid.uuid4()),
        url=url,
        workspace=workspace_of(job.queue.ingest_service.settings),
        total=len(pages),
        started_at=time.time(),
        collection=collection,
        pages=tuple(pages),
    )
    for where, why in problems:
        status.note(where, why)
    _remember(status)
    with _pending_lock:
        _pending[collection] = _pending.get(collection, 0) + 1

    def run() -> None:
        with _pending_lock:
            # Cancelled while it waited: ``cancel_import`` finished it already.
            if status.finished_at is not None:
                return
            status.begun = True
        waited = time.time() - status.started_at > _REREAD_AFTER_SECONDS
        current = job
        try:
            if waited and job.reread is not None and not status.cancel.is_set():
                try:
                    known, indexed = job.reread()
                    current = dataclasses.replace(job, known=known, indexed=indexed)
                except Exception:  # noqa: BLE001 - what was read when queued still serves
                    logger.warning("Could not read the index again for a sitemap import.")
            _import_pages(pages, current, status=status)
        finally:
            with _pending_lock:
                status.finished_at = time.time()
                _release(collection)

    try:
        _executor().submit(run)
    except RuntimeError:  # shutting down
        with _pending_lock:
            status.cancelled_pages = len(pages)
            status.finished_at = time.time()
            _release(collection)
    return status


def shutdown_imports() -> None:
    """Stop the import worker at shutdown: pages not yet fetched are dropped (the
    interpreter would otherwise wait for every one of them on exit). Imports are refused
    until ``reopen_imports`` (another app started in the same process)."""

    global _pool, _closed
    with _pending_lock:
        _closed = True
        pool, _pool = _pool, None
        running = list(_imports.values())
        for status in running:
            status.cancel.set()
            # One still queued never runs (its future is cancelled below), so its
            # finally never releases it: it showed "cancelling" and held its
            # collection's count for good after another app started in this process.
            if not status.begun and status.finished_at is None:
                status.cancelled_pages = status.total
                status.finished_at = time.time()
                _release(status.collection)
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


def reopen_imports() -> None:
    """Take sitemap imports again (the lifespan's start)."""

    global _closed
    with _pending_lock:
        _closed = False


_CANCEL_CHECK_SECONDS = 0.5


def _room_waiter(job: PageImport, status: ImportStatus) -> Callable[[float], None]:
    """A pause for a full backlog that ends when a job leaves it (small pages free room
    within a second; the fixed 10 s wait left the ingest workers idle) or the import is
    cancelled, at most ``seconds``."""

    backlog = job.queue.backlog
    if not hasattr(backlog, "wait_for_release"):
        return status.cancel.wait  # type: ignore[return-value]

    def pause(seconds: float) -> None:
        since = backlog.releases
        deadline = time.monotonic() + seconds
        while not status.cancel.is_set():
            left = deadline - time.monotonic()
            if left <= 0 or backlog.wait_for_release(since, min(left, _CANCEL_CHECK_SECONDS)):
                return

    return pause


class _BusySites:
    """How long one import has waited for sites that answer "not now", and which of them
    it no longer asks."""

    def __init__(self, wait: Callable[[float], object]) -> None:
        self._wait = wait
        self._left = MAX_BUSY_TOTAL_SECONDS
        self._refused: dict[str | None, int] = {}

    def wait(self, url: str, attempt: int, asked: float | None) -> bool:
        """Wait before asking for ``url`` again; False when it isn't worth it any more."""

        seconds = 0.0
        if attempt < len(_BUSY_PAUSES):
            seconds = _BUSY_PAUSES[attempt]
            if asked is not None:
                seconds = min(max(asked, 1.0), MAX_BUSY_WAIT_SECONDS)
        if not 0 < seconds <= self._left:
            host = _host_of(url)
            self._refused[host] = self._refused.get(host, 0) + 1
            return False
        self._left -= seconds
        self._wait(seconds)
        return True

    def answered(self, url: str) -> None:
        self._refused.pop(_host_of(url), None)

    def given_up(self, url: str) -> bool:
        return self._refused.get(_host_of(url), 0) >= _BUSY_PAGES_IN_A_ROW


def _fetch_page(
    url: str,
    job: PageImport,
    before: KnownPage | None,
    status: ImportStatus,
    pause: Callable[[float], None],
    busy: _BusySites,
) -> FetchedDocument | None:
    """The page, waiting for a full indexing queue and for a busy site (never with a
    fetch slot held); None, with why in the status, when it couldn't be had. A page not
    really tried isn't marked as such: it comes first when the sitemap is added again."""

    full = refused = 0
    while not status.cancel.is_set():
        try:
            with fetch_slots:
                fetched = job.fetch(
                    url,
                    job.queue.backlog.has_room,
                    before.etag if before is not None else None,
                    before.last_modified if before is not None else None,
                )
        except BacklogFullError:
            full += 1
            if full > _BACKLOG_RETRIES:
                status.note(url, "The indexing queue stayed full.")
                return None
            pause(_BACKLOG_WAIT_SECONDS)
        except UrlBusyError as exc:
            if not busy.wait(url, refused, exc.retry_after):
                logger.warning("Sitemap page %s was not fetched: %s", loggable_url(url), exc)
                status.note(url, f"{exc} The site stayed busy; add the sitemap again later.")
                return None
            refused += 1
        except Exception as exc:  # noqa: BLE001 - one page's failure is its own
            busy.answered(url)
            logger.warning("Sitemap page %s was not fetched: %s", loggable_url(url), exc)
            status.note(url, str(exc)[:200] or type(exc).__name__)
            status.tried[url] = time.time()
            return None
        else:
            busy.answered(url)
            status.tried[url] = time.time()
            return fetched
    return None


def _import_pages(
    pages: list[str],
    job: PageImport,
    sleep: Callable[[float], None] | None = None,
    status: ImportStatus | None = None,
) -> dict[str, int]:
    from api.document_names import refuse_near_duplicate_name

    status = status or ImportStatus("", "", "", len(pages), time.time())
    # Waiting for room ends the moment the import is cancelled (or the server stops):
    # a plain sleep held shutdown for up to 10 s.
    pause = sleep if sleep is not None else _room_waiter(job, status)
    busy = _BusySites(sleep if sleep is not None else status.cancel.wait)
    settings = job.queue.ingest_service.settings
    for index, url in enumerate(pages):
        if status.cancel.is_set():
            status.cancelled_pages = len(pages) - index
            break
        before = job.indexed.get(url)
        listed = job.lastmods.get(url)
        if (
            before is not None
            and before.uploaded_at is not None
            and listed is not None
            and listed <= before.uploaded_at
        ):
            status.unchanged += 1
            continue
        if busy.given_up(url):
            status.note(url, "not fetched: the site stayed busy. Add the sitemap again later.")
            status.failed += 1
            continue
        fetched = _fetch_page(url, job, before, status, pause, busy)
        if fetched is None:
            if status.cancel.is_set():
                status.cancelled_pages = len(pages) - index
                break
            status.failed += 1
            continue
        if before is not None and redirected_elsewhere(url, before.final_url, fetched.final_url):
            status.note(
                url,
                f"now leads to another page ({loggable_url(fetched.final_url)}); its document "
                "was not replaced. Refresh that document to accept the new address.",
            )
            status.skipped += 1
            continue
        if fetched.not_modified:
            if before is not None and before.name and before.final_url is None:
                if job.keep_final_url is not None:
                    job.keep_final_url(before.name, url, fetched.final_url)
            status.unchanged += 1
            continue
        try:
            # /docs/intro/ and /blog/intro/ are both "intro.html": a page never replaces a
            # document from another source (another page, an upload) — it is named by
            # its URL instead. The same URL updates its own document.
            filename = page_name(url, fetched.filename, job.known)
            if job.raw_store is not None and filename not in job.known:
                refuse_near_duplicate_name(filename, job.known)
            for attempt in range(_BACKLOG_RETRIES):
                try:
                    accepted = job.queue.enqueue(
                        filename=filename,
                        content=fetched.content,
                        raw_store=job.raw_store,
                        source=DocumentSource(
                            url,
                            fetched.etag,
                            fetched.last_modified,
                            job.refresh_minutes,
                            final_url=final_address(fetched.final_url),
                        ),
                        tags=job.tags,
                        dedupe=True,
                        kind="url",
                        precondition=job.still_ours(filename, url) if job.still_ours else None,
                    )
                    break
                except HTTPException as exc:
                    # Room went to an upload after the page was fetched: wait for it
                    # rather than throw the downloaded page away.
                    if (
                        exc.status_code != 503
                        or attempt == _BACKLOG_RETRIES - 1
                        or status.cancel.is_set()
                    ):
                        raise
                    pause(_BACKLOG_WAIT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - a conflict, a full queue, a closing workspace
            logger.warning("Sitemap page %s was not queued: %s", loggable_url(url), exc)
            detail = getattr(exc, "detail", None) or str(exc)
            status.note(url, str(detail)[:200])
            status.skipped += 1
            continue
        job.known[filename] = url
        status.queued += 1
        audit(
            "document.upload",
            workspace=workspace_of(settings),
            filename=accepted.filename,
            job_id=accepted.job_id,
            source="sitemap",
        )
    logger.info(
        "Sitemap import: %d queued, %d unchanged, %d failed, %d skipped.",
        status.queued,
        status.unchanged,
        status.failed,
        status.skipped,
    )
    return {
        "queued": status.queued,
        "failed": status.failed,
        "skipped": status.skipped,
        "unchanged": status.unchanged,
    }

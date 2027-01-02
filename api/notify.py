"""A message to the operator when unattended work fails (``NOTIFY_URL``, off by default).

Scheduled backups, the folder watcher, the stale re-indexer and the URL refresher run
with nobody watching: a failure used to be a log line and, for those who scrape them, a
metric. ``notify(event, text)`` posts it to a webhook — Slack-compatible JSON
(``{"text": …}``, which Mattermost, Discord's ``/slack`` endpoint and most relays take),
or plain text with a ``Title`` header for ntfy (``NOTIFY_FORMAT=text``).

It never blocks or fails the work it reports: the post runs on its own thread, errors
are logged, and each event is sent at most once per ``NOTIFY_MIN_INTERVAL_SECONDS`` —
repeats in between are counted and mentioned by the next one.
"""

from __future__ import annotations

import functools
import ipaddress
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlsplit

import httpx

from api import otel
from api.settings import AppSettings
from api.url_fetch import UrlFetchError, is_public_address, resolve_host, resolve_within

logger = logging.getLogger(__name__)

# What can be reported. NOTIFY_EVENTS picks among them (empty: all).
EVENTS = (
    "backup_failed",
    "watch_gave_up",
    "reindex_failed",
    "url_refresh_failed",
    "config_warning",
    # A background import (zip, restore, rebuild, migrate) that ended: failed, or done
    # with documents it couldn't queue.
    "import_failed",
    "import_finished",
    # The index is empty while originals are kept (a wiped Qdrant volume).
    "index_lost",
    # One document's indexing job failed (an upload, URL fetch, restore or import; the
    # watcher and scheduled re-index have their own events above).
    "ingest_failed",
    # Files are gone from a watched folder, and their documents are kept until allowed.
    "watch_deletions_held",
    # A document was indexed, but its original couldn't be kept (a full disk).
    "original_not_kept",
    # A background batch of questions ended (done, cancelled or failed), with how many
    # questions it couldn't answer.
    "batch_finished",
    # A scheduled question got another answer (api/scheduled_questions.py): how many, and
    # in which workspace.
    "answer_changed",
    # A damaged trace or query-log file was set aside and a new one started.
    "store_damaged",
)
TEST_EVENT = "test"
_TIMEOUT_SECONDS = 10.0
_MAX_TEXT_CHARS = 1000

Post = Callable[..., httpx.Response]


class NotifyError(Exception):
    """The notification couldn't be sent; the message says why."""


def chosen_events(raw: str) -> frozenset[str]:
    """NOTIFY_EVENTS as a set; empty means every event. An unknown name is an error."""

    names = {name.strip() for name in raw.split(",") if name.strip()}
    unknown = sorted(names - set(EVENTS))
    if unknown:
        raise ValueError(
            f"NOTIFY_EVENTS names unknown events: {', '.join(unknown)} "
            f"(known: {', '.join(EVENTS)})."
        )
    return frozenset(names or EVENTS)


def _refuse_private(url: str) -> list[str]:
    """Raise unless every address ``url``'s host resolves to is public: a webhook URL
    is posted to from inside the deployment, like a fetched document's. The addresses
    checked, which the post then goes to (looked up again, a name could answer with a
    private one the second time)."""

    host, port = _host_and_port(url)
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        # Given up after the post's own timeout: a hung resolver held the one sender.
        try:
            addresses = resolve_within(resolve_host, host, port, _TIMEOUT_SECONDS)
        except UrlFetchError as exc:
            raise NotifyError(f"cannot resolve {host!r}") from exc
        if not addresses:
            raise NotifyError(f"cannot resolve {host!r}") from None
    private = [address for address in addresses if not is_public_address(address)]
    if private:
        raise NotifyError(
            f"{host} is a private address ({private[0]}); set NOTIFY_ALLOW_PRIVATE=true "
            "to post to a service on your own network."
        )
    # IPv4 first, as a fetched document's: an AAAA record on a server without IPv6
    # routing dropped every notice.
    return sorted(addresses, key=lambda address: ":" in address)


def _host_and_port(url: str) -> tuple[str, int]:
    """``url``'s host and port, or NotifyError for one that has neither usable."""

    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise NotifyError(f"NOTIFY_URL is not a usable URL ({exc})") from exc
    if not parts.hostname:
        raise NotifyError("NOTIFY_URL has no host")
    return parts.hostname, port


def _pinned_post(url: str, address: str, **kwargs: Any) -> httpx.Response:
    """POST ``url`` to ``address`` (checked public), still presenting its host name (the
    Host header and TLS SNI, so the certificate is checked against it), with no proxy
    from the environment: the name isn't resolved a second time."""

    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    literal = f"[{address}]" if ":" in address else address
    target = parts._replace(netloc=f"{literal}:{port}").geturl()
    named = f"[{host}]" if ":" in host else host
    default_port = 443 if parts.scheme == "https" else 80
    headers = {
        **dict(kwargs.pop("headers", None) or {}),
        "Host": named if port == default_port else f"{named}:{port}",
    }
    timeout = kwargs.pop("timeout", _TIMEOUT_SECONDS)
    kwargs.pop("follow_redirects", None)
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        request = client.build_request(
            "POST", target, headers=headers, extensions={"sni_hostname": host}, **kwargs
        )
        return client.send(request, follow_redirects=False)


class Notifier:
    def __init__(
        self,
        settings: AppSettings,
        *,
        post: Post | None = None,
        clock: Callable[[], float] = time.monotonic,
        check_address: Callable[[str], object] = _refuse_private,
    ) -> None:
        self._url = settings.notify_url.strip()
        self._events = chosen_events(settings.notify_events)
        self._format = settings.notify_format
        self._allow_private = bool(settings.notify_allow_private)
        self._min_interval = float(settings.notify_min_interval_seconds)
        self._post = post
        self._clock = clock
        self._check_address = check_address
        self._lock = threading.Lock()
        self._last_sent: dict[str, float] = {}
        self._held_back: dict[str, int] = {}
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docrag-notify")

    def notify(self, event: str, text: str) -> bool:
        """Queue ``text`` for sending; False when ``event`` isn't chosen or one went
        out too recently (it is counted for the next)."""

        if event not in self._events:
            return False
        now = self._clock()
        with self._lock:
            last = self._last_sent.get(event)
            if last is not None and now - last < self._min_interval:
                self._held_back[event] = self._held_back.get(event, 0) + 1
                return False
            self._last_sent[event] = now
            more = self._held_back.pop(event, 0)
        if more:
            text = f"{text} ({more} more like it since the last notice.)"
        try:
            self._pool.submit(self._send_logged, event, text, now)
        except RuntimeError:  # shutting down
            return False
        return True

    def _not_sent(self, event: str, queued_at: float) -> None:
        """The notice queued then never went out: the next of its kind isn't held back
        for NOTIFY_MIN_INTERVAL_SECONDS because of it."""

        with self._lock:
            if self._last_sent.get(event) == queued_at:
                del self._last_sent[event]

    def _send_logged(self, event: str, text: str, queued_at: float) -> None:
        try:
            self.send(event, text)
        except NotifyError as exc:
            self._not_sent(event, queued_at)
            logger.warning("Could not send the %s notification: %s", event, exc)
        except Exception:  # noqa: BLE001 - lost in the executor's future otherwise
            self._not_sent(event, queued_at)
            logger.warning("Could not send the %s notification.", event, exc_info=True)

    def send(self, event: str, text: str) -> None:
        """Post now, on this thread; raises ``NotifyError`` with the reason."""

        text = text[:_MAX_TEXT_CHARS]
        title = f"DocRAG: {event.replace('_', ' ')}"
        _host_and_port(self._url)  # a bad NOTIFY_URL is a NotifyError, not a 500
        posts: list[Post] = [self._post or httpx.post]
        if not self._allow_private:
            checked = self._check_address(self._url)
            if self._post is None and isinstance(checked, list) and checked:
                # To the addresses just checked, in turn: a second lookup when posting
                # (and the environment's proxy) could have taken it somewhere private.
                posts = [
                    functools.partial(_pinned_post, address=str(address)) for address in checked
                ]
        if self._format == "text":
            body: dict[str, Any] = {
                "content": text.encode("utf-8"),
                "headers": {"Title": title, "Content-Type": "text/plain; charset=utf-8"},
            }
        else:
            body = {"json": {"text": f"{title}\n{text}", "event": event, "source": "docrag"}}
        for index, post in enumerate(posts):
            try:
                with otel.untraced():
                    response = post(
                        self._url, **body, timeout=_TIMEOUT_SECONDS, follow_redirects=False
                    )
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # An address that can't be reached (often the IPv6 one): the next.
                if index + 1 < len(posts):
                    continue
                raise NotifyError(
                    f"posting to {self._host()} failed ({type(exc).__name__})"
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                raise NotifyError(
                    f"posting to {self._host()} failed ({type(exc).__name__})"
                ) from exc
        if response.status_code >= 300:
            raise NotifyError(f"{self._host()} answered {response.status_code}")

    def _host(self) -> str:
        # Never the path: a webhook's path (or an ntfy topic) is its secret.
        return urlsplit(self._url).hostname or "the webhook"

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=False)


_notifier: Notifier | None = None


def set_notifier(notifier: Notifier | None) -> None:
    """The app's notifier for its lifetime (``main.lifespan``); None: notifications off."""

    global _notifier
    previous, _notifier = _notifier, notifier
    if previous is not None and previous is not notifier:
        previous.close()


def current_notifier() -> Notifier | None:
    return _notifier


def notify(event: str, text: str) -> None:
    """Tell the operator, when NOTIFY_URL is set and ``event`` is chosen. Never raises."""

    notifier = _notifier
    if notifier is None:
        return
    try:
        notifier.notify(event, text)
    except Exception:  # noqa: BLE001 - reporting a failure must not become one
        logger.warning("Could not queue the %s notification.", event, exc_info=True)

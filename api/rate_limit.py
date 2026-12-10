"""Per-client rate limiting of requests that change things (``RATE_LIMIT_PER_MINUTE``).

Questions were already bounded by concurrency (``api/admission.py``), but nothing else
was: a script could post feedback, run passage searches or guess API keys as fast as
the server answered. Off by default, since a self-hosted instance usually has one
trusted user; on, each client gets a token bucket of ``per_minute`` requests that
refills continuously, and the request guard answers 429 + ``Retry-After`` when it is
empty.

A client is its address as the ASGI server reports it. Behind a reverse proxy, set
``FORWARDED_ALLOW_IPS`` (uvicorn reads it from the environment, so it works in Docker
too) to the proxy's address so that is the real client and not the proxy itself
(otherwise every user shares one bucket).
"""

from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

# Clients remembered at once. Past it the least recently seen is forgotten, which only
# ever gives that client a full bucket back: memory stays bounded under a flood of
# addresses.
MAX_TRACKED_CLIENTS = 10_000
# How many of the oldest clients one admission looks past for one that isn't empty
# before forgetting the oldest anyway: an emptied bucket (a client locked out of wrong
# keys) isn't handed a full one back just because many other addresses came by.
EVICTION_SCAN = 64


class RateLimiter:
    """A token bucket per client: ``per_minute`` tokens, refilled evenly over a minute."""

    def __init__(
        self,
        per_minute: int,
        *,
        max_clients: int = MAX_TRACKED_CLIENTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._capacity = float(per_minute)
        self._refill_per_second = per_minute / 60.0
        self._max_clients = max_clients
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        # The guard takes from the event loop; a batch route's extra charge may come
        # from a worker thread.
        self._lock = threading.Lock()

    def take(self, client: str, cost: float = 1.0) -> float:
        """Spend ``cost`` tokens for ``client`` (a batch: one per question): 0.0 when
        allowed, else the seconds until they are available. A cost past the bucket's
        size takes the whole bucket, so a big batch waits a minute, not forever."""

        cost = min(float(cost), self._capacity)
        with self._lock:
            now = self._clock()
            tokens, last = self._buckets.pop(client, (self._capacity, now))
            tokens = min(self._capacity, tokens + (now - last) * self._refill_per_second)
            if tokens >= cost:
                self._buckets[client] = (tokens - cost, now)
                wait = 0.0
            else:
                self._buckets[client] = (tokens, now)
                wait = (cost - tokens) / self._refill_per_second
            self._evict(now)
            return wait

    def wait_for(self, client: str, cost: float = 1.0) -> float:
        """Seconds until ``client`` has ``cost`` tokens, spending nothing: 0.0 when it
        has them now (or isn't tracked: a full bucket)."""

        cost = min(float(cost), self._capacity)
        with self._lock:
            entry = self._buckets.get(client)
            if entry is None:
                return 0.0
            tokens, last = entry
            tokens = min(self._capacity, tokens + (self._clock() - last) * self._refill_per_second)
            return 0.0 if tokens >= cost else (cost - tokens) / self._refill_per_second

    def _evict(self, now: float) -> None:
        # Under the lock. The least recently seen client goes, unless it is still short
        # of a token: then the first among the EVICTION_SCAN oldest that isn't, and the
        # oldest anyway when all of those are empty, so memory stays bounded.
        while len(self._buckets) > self._max_clients:
            victim = next(iter(self._buckets))
            for index, (client, (tokens, last)) in enumerate(self._buckets.items()):
                if index >= EVICTION_SCAN:
                    break
                if tokens + (now - last) * self._refill_per_second >= 1.0:
                    victim = client
                    break
            del self._buckets[victim]


def client_bucket(address: str, ipv6_prefix: int = 64) -> str:
    """``address`` as a client is counted: an IPv6 one by its /64 (a single host holds
    that whole range, so per-address buckets limited nothing), an IPv4-mapped one as
    its IPv4 address. ``ipv6_prefix`` widens it (wrong-key guesses count by /48: one
    site's allocation, so cycling through its /64s gets no fresh guesses)."""

    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, ipv6_prefix), strict=False))
    return address


def retry_after_seconds(wait: float) -> int:
    """A ``Retry-After`` value: whole seconds, at least one."""

    return max(1, math.ceil(wait))

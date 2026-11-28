"""Per-IP throttle for the two trace routes.

The global live-trace ledger in routes.py bounds what the whole deployment
spends in a month. It says nothing about how fast one caller can spend it, so a
script could take the entire monthly allowance in a single burst. This is the
fairness half: it does not lower the ceiling, it stops one address reaching it
in one sitting.

In-process and per-worker. One Uvicorn worker runs today; a second would double
the effective allowance, which is the usual trade for not adding Redis to a
single-box demo. The ledger is still the thing that caps total spend.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import time
from collections import defaultdict, deque

logger = logging.getLogger(__name__)

TRACES_PER_HOUR = int(os.environ.get("TITLETRACE_TRACES_PER_IP_PER_HOUR", "5"))

# A per-address limit cannot bound a caller who has more than one address, and
# over IPv6 one customer is routinely handed 2**64 of them. Bucketing by /64
# raises the price of rotation; this ceiling is what actually bounds it, for v6
# and for a pool of v4 addresses alike. Set above anything the demo sees and
# below the monthly allowance, so draining the month takes hours rather than
# seconds no matter how many addresses the caller has.
TRACES_PER_HOUR_GLOBAL = int(os.environ.get("TITLETRACE_TRACES_PER_HOUR", "10"))

_WINDOW_SECONDS = 3600.0

# Rotation also grows the bucket dict, and a sweep only reclaims buckets that
# have gone stale, so fresh ones all survive it. Past this many the overflow
# bucket is shared, which keeps the memory bounded whatever arrives.
_MAX_BUCKETS = 4096

_hits: dict[str, deque[float]] = defaultdict(deque)
_global: deque[float] = deque()


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def bucket_for(ip: str) -> str:
    """The key an address is throttled under.

    IPv6 callers are grouped by /64 because that is the allocation a single
    customer gets, so keying on the address would hand one attacker an
    effectively unlimited supply of fresh buckets. IPv4 stays per-address: there
    the addresses are scarce enough to be a real constraint on the caller.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        return f"{ipaddress.ip_network(f'{ip}/64', strict=False).network_address}/64"
    return ip


def client_ip(headers) -> str:
    """The peer as the proxy saw it: the LAST X-Forwarded-For entry, not the first.

    Caddy appends the connecting address to whatever the client already sent, so
    a caller who sends `X-Forwarded-For: 1.2.3.4` produces `1.2.3.4, <real>`.
    Reading the first entry is the common version of this function and it would
    hand every caller a bucket of their own choosing, which is worse than having
    no throttle because it looks like one. The app's port is published on
    loopback only and Caddy is the single path in, so the appended entry is
    trustworthy; publish that port on 0.0.0.0 and this assumption is gone.
    """
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        candidate = forwarded.rsplit(",", 1)[-1].strip()
        if _is_ip(candidate):
            return candidate
    real = (headers.get("x-real-ip") or "").strip()
    if _is_ip(real):
        return real
    # Everything unattributable shares one bucket rather than bypassing the
    # throttle. It means a proxy misconfiguration throttles collectively, which
    # is the direction to fail in.
    return "unknown"


def check(ip: str) -> tuple[bool, int]:
    """Record a request and say whether it is allowed.

    Returns (allowed, retry_after_seconds). Only counts requests it allows, so a
    refused caller cannot push their own window further out by retrying.
    """
    now = time.monotonic()
    cutoff = now - _WINDOW_SECONDS

    while _global and _global[0] <= cutoff:
        _global.popleft()
    if len(_global) >= TRACES_PER_HOUR_GLOBAL:
        retry_after = max(1, int(_global[0] - cutoff) + 1)
        logger.info("throttled globally window=%d retry_after=%ds", len(_global), retry_after)
        return False, retry_after

    key = bucket_for(ip)
    if key not in _hits and len(_hits) >= _MAX_BUCKETS:
        _sweep(cutoff)
        if len(_hits) >= _MAX_BUCKETS:
            key = "overflow"

    window = _hits[key]
    while window and window[0] <= cutoff:
        window.popleft()

    if len(window) >= TRACES_PER_HOUR:
        retry_after = max(1, int(window[0] - cutoff) + 1)
        logger.info("throttled bucket=%s window=%d retry_after=%ds", key, len(window), retry_after)
        return False, retry_after

    window.append(now)
    _global.append(now)
    return True, 0


def _sweep(cutoff: float) -> None:
    for ip in [ip for ip, w in _hits.items() if not w or w[-1] <= cutoff]:
        del _hits[ip]


def reset_for_tests() -> None:
    _hits.clear()
    _global.clear()

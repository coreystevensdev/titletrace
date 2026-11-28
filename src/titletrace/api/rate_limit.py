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
_WINDOW_SECONDS = 3600.0

# Sweeping every call would be O(addresses seen) on a path that should be cheap,
# so stale buckets are collected only once the dict has grown enough to be worth
# walking.
_SWEEP_ABOVE = 2048

_hits: dict[str, deque[float]] = defaultdict(deque)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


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

    if len(_hits) > _SWEEP_ABOVE:
        _sweep(cutoff)

    window = _hits[ip]
    while window and window[0] <= cutoff:
        window.popleft()

    if len(window) >= TRACES_PER_HOUR:
        retry_after = max(1, int(window[0] - cutoff) + 1)
        logger.info("throttled ip=%s window=%d retry_after=%ds", ip, len(window), retry_after)
        return False, retry_after

    window.append(now)
    return True, 0


def _sweep(cutoff: float) -> None:
    for ip in [ip for ip, w in _hits.items() if not w or w[-1] <= cutoff]:
        del _hits[ip]


def reset_for_tests() -> None:
    _hits.clear()

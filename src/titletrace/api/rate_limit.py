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

# Three widening tiers, checked narrowest first. A per-address limit cannot
# bound a caller who has more than one address, and over IPv6 one customer is
# routinely handed 2**64 of them, so each tier raises the price of the rotation
# the one below it allows.
#
# The network tier is deliberately tighter than the global one. That difference
# is the reservation: one network can hold at most TRACES_PER_HOUR_NETWORK of
# the global window, so a caller flooding from a single /24 or /48 cannot starve
# everyone else of live mode, which a single shared counter would let them do.
TRACES_PER_HOUR_NETWORK = int(os.environ.get("TITLETRACE_TRACES_PER_NETWORK_PER_HOUR", "10"))
TRACES_PER_HOUR_GLOBAL = int(os.environ.get("TITLETRACE_TRACES_PER_HOUR", "20"))

_GLOBAL_KEY = "*"

_WINDOW_SECONDS = 3600.0

# Rotation also grows the bucket dict, and a sweep only reclaims buckets that
# have gone stale, so fresh ones all survive it. Past this many the overflow
# bucket is shared, which keeps the memory bounded whatever arrives.
_MAX_BUCKETS = 4096

_hits: dict[str, deque[float]] = defaultdict(deque)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _parsed(ip: str):
    """The address, with an IPv4-mapped form reduced to the IPv4 it carries.

    ::ffff:1.2.3.4 is an IPv6Address whose top 64 bits are zero, so prefix
    grouping would file every mapped address under ::/64 and throttle unrelated
    callers as one. Caddy sends plain IPv4 today, so this never fired, but the
    bug is a proxy change away and over-throttling everyone is a bad way to
    find out. ::ffff: is the form that matters, because a dual-stack system
    reports an IPv4 connection on an IPv6 socket exactly like that.

    The deprecated IPv4-compatible form, ::a.b.c.d with no ffff, still lands in
    ::/64 and is left that way deliberately: RFC 4291 deprecated it, nothing
    emits it, and ipaddress offers no predicate for it, so the fix would be
    hand-rolled bit tests for a case that cannot arrive. 6to4 needs nothing,
    since it carries the address in the bits the prefix already splits on.
    """
    addr = ipaddress.ip_address(ip)
    if addr.version == 6 and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def bucket_for(ip: str) -> str:
    """The key an address is throttled under.

    IPv6 callers are grouped by /64 because that is the allocation a single
    customer gets, so keying on the address would hand one attacker an
    effectively unlimited supply of fresh buckets. IPv4 stays per-address: there
    the addresses are scarce enough to be a real constraint on the caller.
    """
    try:
        addr = _parsed(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        return f"{ipaddress.ip_network(f'{addr}/64', strict=False).network_address}/64"
    return str(addr)


def network_for(ip: str) -> str:
    """The coarser tier: /24 for IPv4, /48 for IPv6.

    One /64 is cheap to rotate through and one /48 is not, so this is where a
    flood from a single network stops being free. It also stops the global
    window being the first thing an anonymous caller can fill.
    """
    try:
        addr = _parsed(ip)
    except ValueError:
        return f"net:{ip}"
    prefix = 48 if addr.version == 6 else 24
    net = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
    return f"net:{net.network_address}/{prefix}"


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

    # Every tier is capped, not just the narrowest. Networks rotate too, and
    # capping only the address tier left the dict free to grow one network key
    # at a time, which is the same unbounded growth one level up.
    bucket = _key_or_overflow(bucket_for(ip), cutoff, "overflow")
    network = _key_or_overflow(network_for(ip), cutoff, "net:overflow")

    # Narrowest first so the refusal names the limit that is actually theirs: a
    # caller over their own allowance should not be told the service is busy.
    # It is only the reported reason that depends on this order, not the
    # decision, since every tier is consulted and one refusal is enough. What
    # reserves capacity for other callers is the network limit being lower than
    # the global one, not the order they are read in.
    tiers = (
        (bucket, TRACES_PER_HOUR),
        (network, TRACES_PER_HOUR_NETWORK),
        (_GLOBAL_KEY, TRACES_PER_HOUR_GLOBAL),
    )

    for key, limit in tiers:
        window = _hits[key]
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= limit:
            retry_after = max(1, int(window[0] - cutoff) + 1)
            logger.info("throttled tier=%s window=%d limit=%d retry_after=%ds",
                        key, len(window), limit, retry_after)
            return False, retry_after

    # Appended only once every tier has agreed, so a refusal at any tier leaves
    # no trace in the others.
    for key, _ in tiers:
        _hits[key].append(now)
    return True, 0


def _key_or_overflow(key: str, cutoff: float, shared: str) -> str:
    """The key itself while there is room, a shared one once there is not.

    Bounds memory against a caller who mints keys. Sharing a bucket makes
    unrelated callers throttle together, which is the right way to be wrong when
    the alternative is unbounded growth.
    """
    if key in _hits or len(_hits) < _MAX_BUCKETS:
        return key
    _sweep(cutoff)
    return key if len(_hits) < _MAX_BUCKETS else shared


def _sweep(cutoff: float) -> None:
    stale = [k for k, w in _hits.items() if k != _GLOBAL_KEY and (not w or w[-1] <= cutoff)]
    for key in stale:
        del _hits[key]


def reset_for_tests() -> None:
    _hits.clear()

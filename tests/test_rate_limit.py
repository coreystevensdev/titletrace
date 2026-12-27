"""The per-IP throttle, and the header-trust decision it rests on."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from titletrace.api import rate_limit
from titletrace.demo import SAMPLE_ADDRESSES


class Headers(dict):
    """Starlette headers are case-insensitive; dict with lowercase keys is enough
    for client_ip, which only ever asks for lowercase names."""


def test_the_last_forwarded_entry_wins_not_the_first():
    """This is the whole security property. Caddy appends the connecting address
    to whatever the client sent, so a caller who sends their own
    X-Forwarded-For produces "<theirs>, <real>". Reading the first entry would
    let anyone pick a fresh bucket per request by varying a header, which is
    worse than no throttle because it still looks like one.
    """
    assert rate_limit.client_ip(Headers({"x-forwarded-for": "9.9.9.9, 5.6.7.8"})) == "5.6.7.8"


def test_a_single_forwarded_entry_is_used():
    assert rate_limit.client_ip(Headers({"x-forwarded-for": "5.6.7.8"})) == "5.6.7.8"


def test_a_junk_forwarded_value_falls_through_rather_than_becoming_a_bucket():
    assert rate_limit.client_ip(Headers({"x-forwarded-for": "not-an-ip"})) == "unknown"
    assert rate_limit.client_ip(Headers({"x-forwarded-for": ""})) == "unknown"


def test_x_real_ip_is_the_fallback():
    assert rate_limit.client_ip(Headers({"x-real-ip": "5.6.7.8"})) == "5.6.7.8"


def test_unattributable_requests_share_one_bucket_rather_than_skipping_the_throttle():
    """Failing open per request would make a proxy misconfiguration an unlimited
    allowance. Collective throttling is the direction to be wrong in."""
    assert rate_limit.client_ip(Headers({})) == "unknown"


def test_ipv6_is_recognised():
    assert rate_limit.client_ip(Headers({"x-forwarded-for": "2001:db8::1"})) == "2001:db8::1"


def test_allows_up_to_the_limit_then_refuses(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 3)
    rate_limit.reset_for_tests()

    verdicts = [rate_limit.check("5.6.7.8")[0] for _ in range(5)]

    assert verdicts == [True, True, True, False, False]


def test_a_refused_request_is_not_counted(monkeypatch):
    """Otherwise a caller hammering the endpoint would keep pushing their own
    window forward and never recover."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 2)
    monkeypatch.setattr(rate_limit, "_WINDOW_SECONDS", 10.0)
    clock = {"t": 1000.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["t"])
    rate_limit.reset_for_tests()

    assert rate_limit.check("5.6.7.8")[0] is True
    assert rate_limit.check("5.6.7.8")[0] is True
    clock["t"] += 1
    for _ in range(20):
        assert rate_limit.check("5.6.7.8")[0] is False

    # 1010.5, not 1011: the cutoff has to land between the allowed calls at
    # t=1000 and the refusals at t=1001, or it clears both and the assertion
    # holds whether or not refusals are counted. A mutation that appended them
    # survived the first version of this test for exactly that reason.
    clock["t"] = 1010.5
    assert rate_limit.check("5.6.7.8")[0] is True


def test_the_window_rolls(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "_WINDOW_SECONDS", 60.0)
    clock = {"t": 0.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["t"])
    rate_limit.reset_for_tests()

    assert rate_limit.check("5.6.7.8")[0] is True
    assert rate_limit.check("5.6.7.8")[0] is False
    clock["t"] = 61.0
    assert rate_limit.check("5.6.7.8")[0] is True


def test_addresses_do_not_share_a_bucket(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    rate_limit.reset_for_tests()

    assert rate_limit.check("5.6.7.8")[0] is True
    assert rate_limit.check("5.6.7.8")[0] is False
    assert rate_limit.check("9.9.9.9")[0] is True


def test_retry_after_is_positive_when_refused(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    rate_limit.reset_for_tests()

    rate_limit.check("5.6.7.8")
    allowed, retry_after = rate_limit.check("5.6.7.8")

    assert allowed is False
    assert retry_after >= 1


@pytest.fixture
def client(monkeypatch, tmp_path):
    from titletrace.api import routes
    from titletrace.demo import sample_transport

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "quota.json")
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")
    monkeypatch.setattr(routes, "_quota_unwritable", False)
    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 100)
    monkeypatch.setattr(routes, "get_http_client",
                        lambda: httpx.AsyncClient(transport=sample_transport()))

    async def no_synthesis(state):
        return {}

    monkeypatch.setattr(routes, "synthesize_report", no_synthesis)
    from titletrace.api.main import app

    with TestClient(app) as c:
        yield c


def test_the_real_route_returns_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 2)
    body = {"address": SAMPLE_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    codes = [client.post("/api/trace", json=body, headers=head).status_code for _ in range(3)]

    assert codes[:2] == [200, 200], codes
    assert codes[2] == 429
    refused = client.post("/api/trace", json=body, headers=head)
    assert int(refused.headers["Retry-After"]) >= 1


def test_a_spoofed_forwarded_header_does_not_buy_a_fresh_bucket(client, monkeypatch):
    """Both requests look different to a first-entry reader and identical to this
    one, because the entry the proxy appended is the same in both."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": SAMPLE_ADDRESSES[0]}

    first = client.post("/api/trace", json=body,
                        headers={"X-Forwarded-For": "1.1.1.1, 5.6.7.8"})
    second = client.post("/api/trace", json=body,
                         headers={"X-Forwarded-For": "2.2.2.2, 5.6.7.8"})

    assert first.status_code == 200
    assert second.status_code == 429


def test_a_throttled_request_does_not_spend_a_live_trace(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": SAMPLE_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    client.post("/api/trace", json=body, headers=head)
    used_after_one = routes._live_traces_used()
    assert client.post("/api/trace", json=body, headers=head).status_code == 429

    assert routes._live_traces_used() == used_after_one


def test_an_invalid_address_costs_no_slot(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    head = {"X-Forwarded-For": "5.6.7.8"}

    assert client.post("/api/trace", json={"address": "  "}, headers=head).status_code == 422

    assert client.post("/api/trace", json={"address": SAMPLE_ADDRESSES[0]},
                       headers=head).status_code == 200


def test_the_demo_route_falls_back_to_the_sample_rather_than_refusing(client, monkeypatch):
    """It already has sample data and a field for saying why, so a throttled
    visitor gets a working page instead of an error."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": SAMPLE_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    first = client.post("/api/demo/trace", json=body, headers=head).json()
    second = client.post("/api/demo/trace", json=body, headers=head).json()

    assert first["mode"] == "live", first["mode_reason"]
    assert second["mode"] == "sample"
    assert "hour" in second["mode_reason"]
    assert "made up" in second["mode_reason"]


def test_a_throttled_demo_request_spends_no_live_trace(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": SAMPLE_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    client.post("/api/demo/trace", json=body, headers=head)
    used = routes._live_traces_used()
    client.post("/api/demo/trace", json=body, headers=head)

    assert routes._live_traces_used() == used


# --- address rotation -------------------------------------------------------

def test_one_ipv6_customer_cannot_rotate_through_fresh_buckets(monkeypatch):
    """A single customer is routinely handed a whole /64, which is 2**64
    addresses. Keying on the address would make the throttle free to bypass."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 2)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 1000)
    rate_limit.reset_for_tests()

    verdicts = [rate_limit.check(f"2001:db8:1:1::{n}")[0] for n in range(1, 5)]

    assert verdicts == [True, True, False, False], verdicts


def test_different_ipv6_prefixes_are_different_customers(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 1000)
    rate_limit.reset_for_tests()

    assert rate_limit.check("2001:db8:1:1::5")[0] is True
    assert rate_limit.check("2001:db8:1:1::6")[0] is False
    assert rate_limit.check("2001:db8:1:2::5")[0] is True


def test_ipv4_stays_per_address(monkeypatch):
    """Grouping v4 into a prefix would throttle unrelated people together, and
    v4 addresses are scarce enough to be a real constraint on a caller."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 1000)
    rate_limit.reset_for_tests()

    assert rate_limit.check("5.6.7.8")[0] is True
    assert rate_limit.check("5.6.7.9")[0] is True


def test_bucket_for_groups_ipv6_and_leaves_ipv4_alone():
    assert rate_limit.bucket_for("2001:db8:1:1::5") == "2001:db8:1:1::/64"
    assert rate_limit.bucket_for("2001:db8:1:1::6") == "2001:db8:1:1::/64"
    assert rate_limit.bucket_for("5.6.7.8") == "5.6.7.8"
    assert rate_limit.bucket_for("unknown") == "unknown"


def test_the_global_ceiling_bounds_rotation_whatever_the_addresses(monkeypatch):
    """The per-address limit cannot bound a caller with many addresses, from any
    family. This is the limit that can, and it is why the monthly allowance
    cannot be drained in a burst."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 3)
    rate_limit.reset_for_tests()

    verdicts = [rate_limit.check(f"5.6.7.{n}")[0] for n in range(1, 7)]

    assert verdicts == [True, True, True, False, False, False], verdicts


def test_the_global_ceiling_does_not_count_refusals(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 2)
    monkeypatch.setattr(rate_limit, "_WINDOW_SECONDS", 10.0)
    clock = {"t": 500.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["t"])
    rate_limit.reset_for_tests()

    assert rate_limit.check("5.6.7.8")[0] is True
    assert rate_limit.check("5.6.7.9")[0] is True
    clock["t"] += 1
    for _ in range(20):
        assert rate_limit.check("5.6.7.10")[0] is False

    # Between the allowed calls at 500 and the refusals at 501, so a counted
    # refusal would still be inside the window and keep this refused.
    clock["t"] = 510.5
    assert rate_limit.check("5.6.7.11")[0] is True


def test_the_bucket_set_is_bounded(monkeypatch):
    """Rotation grows the dict as well as bypassing the limit, and a sweep only
    reclaims buckets that have gone stale, so fresh ones all survive it."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 10_000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 10_000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 10_000)
    monkeypatch.setattr(rate_limit, "_MAX_BUCKETS", 16)
    rate_limit.reset_for_tests()

    # Spread across many /24s, so the network tier mints keys too. Capping only
    # the address tier left this growing one network at a time.
    for n in range(600):
        rate_limit.check(f"10.{n // 256}.{n % 256}.7")

    # _MAX_BUCKETS, plus the two shared overflow keys and the global window.
    assert len(rate_limit._hits) <= rate_limit._MAX_BUCKETS + 3, len(rate_limit._hits)
    assert "overflow" in rate_limit._hits
    assert "net:overflow" in rate_limit._hits


# --- the network tier, and reserved global capacity -------------------------

def test_one_network_cannot_starve_everyone_else_of_live_mode(monkeypatch):
    """The point of the network tier being tighter than the global one. A single
    shared counter would let one flooding network hold all of it; here it holds
    at most its own share and the rest stays available."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 2)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 4)
    rate_limit.reset_for_tests()

    # One network floods as hard as it can.
    flood = [rate_limit.check(f"10.0.0.{n}")[0] for n in range(1, 6)]
    assert flood == [True, True, False, False, False], flood

    # Someone on a different network is still served.
    assert rate_limit.check("203.0.113.9")[0] is True


def test_the_network_tier_groups_a_24(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    rate_limit.reset_for_tests()

    assert rate_limit.check("10.0.0.1")[0] is True
    assert rate_limit.check("10.0.0.250")[0] is False
    assert rate_limit.check("10.0.1.1")[0] is True


def test_the_network_tier_groups_a_48_for_ipv6(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    rate_limit.reset_for_tests()

    # Different /64s, same /48: rotating prefixes does not buy a fresh network.
    assert rate_limit.check("2001:db8:1:1::5")[0] is True
    assert rate_limit.check("2001:db8:1:9999::5")[0] is False
    assert rate_limit.check("2001:db8:2:1::5")[0] is True


def test_network_for_prefixes():
    assert rate_limit.network_for("10.0.0.7") == "net:10.0.0.0/24"
    assert rate_limit.network_for("10.0.1.7") == "net:10.0.1.0/24"
    assert rate_limit.network_for("2001:db8:1:1::5") == "net:2001:db8:1::/48"
    assert rate_limit.network_for("unknown") == "net:unknown"


def test_the_narrowest_limit_is_the_one_reported(monkeypatch):
    """A caller over their own limit should not be told the service is busy."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    rate_limit.reset_for_tests()

    rate_limit.check("10.0.0.1")
    allowed, retry_after = rate_limit.check("10.0.0.1")

    assert allowed is False
    assert retry_after >= 1
    # The per-address window held it, so the wider tiers recorded nothing.
    assert len(rate_limit._hits[rate_limit._GLOBAL_KEY]) == 1


def test_the_reported_wait_comes_from_the_narrowest_breached_tier(monkeypatch):
    """Pins the tier order, which the simpler version of this test did not: the
    decision is order-independent because every tier is consulted and one
    refusal is enough, so only the reported Retry-After can tell them apart.
    Reversing the order left 177 tests green until this existed.

    Built so the two breached tiers have different oldest entries: a neighbour
    on the same /24 seeds the network window 100 seconds before this caller's
    own.
    """
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 2)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    monkeypatch.setattr(rate_limit, "_WINDOW_SECONDS", 1000.0)
    clock = {"t": 0.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["t"])
    rate_limit.reset_for_tests()

    assert rate_limit.check("10.0.0.9")[0] is True    # network window gets t=0
    clock["t"] = 100.0
    assert rate_limit.check("10.0.0.1")[0] is True    # this caller's own gets t=100

    clock["t"] = 500.0
    allowed, retry_after = rate_limit.check("10.0.0.1")

    assert allowed is False
    # cutoff is -500, so the address window's oldest (100) gives 601 and the
    # network window's oldest (0) gives 501. 601 means the address tier spoke.
    assert retry_after == 601, retry_after


def test_a_refusal_at_any_tier_leaves_the_others_untouched(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    rate_limit.reset_for_tests()

    rate_limit.check("10.0.0.1")
    before = len(rate_limit._hits[rate_limit._GLOBAL_KEY])
    assert rate_limit.check("10.0.0.2")[0] is False

    assert len(rate_limit._hits[rate_limit._GLOBAL_KEY]) == before


# --- defects a cold read of the merged PR found -----------------------------

def test_an_ipv4_mapped_address_is_the_same_caller_as_its_ipv4_form():
    """::ffff:1.2.3.4 is an IPv6Address whose top 64 bits are zero, so prefix
    grouping filed every mapped address under ::/64 and threw unrelated callers
    into one bucket. Caddy sends plain IPv4, so it never fired, but it was a
    proxy change away."""
    assert rate_limit.bucket_for("::ffff:1.2.3.4") == "1.2.3.4"
    assert rate_limit.bucket_for("::ffff:203.0.113.9") == "203.0.113.9"
    assert rate_limit.network_for("::ffff:1.2.3.4") == "net:1.2.3.0/24"


def test_mapped_addresses_do_not_share_a_bucket(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 100)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 100)
    rate_limit.reset_for_tests()

    assert rate_limit.check("::ffff:1.2.3.4")[0] is True
    assert rate_limit.check("::ffff:203.0.113.9")[0] is True
    # and the mapped form is the same caller as the plain one
    assert rate_limit.check("1.2.3.4")[0] is False


def test_6to4_is_already_distinguished_without_special_handling():
    """Pins the reason only ::ffff: needed a fix: 6to4 carries the IPv4 in the
    bits the prefix splits on, so two different v4s already get two buckets."""
    assert rate_limit.bucket_for("2002:0102:0304::1") != rate_limit.bucket_for("2002:cb00:7109::1")


def test_real_ipv6_is_still_grouped_by_64():
    """The normalisation must not reach addresses that are genuinely IPv6."""
    assert rate_limit.bucket_for("2001:db8:1:1::5") == "2001:db8:1:1::/64"
    assert rate_limit.network_for("2001:db8:1:1::5") == "net:2001:db8:1::/48"


def test_a_request_the_ledger_refuses_costs_no_throttle_slot(client, monkeypatch):
    """The 503 used to sit behind the throttle, so a caller spent slots on
    requests that reached no vendor and then got 429 "too many requests from
    you" for a condition that was true for everybody."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 0)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 2)
    rate_limit.reset_for_tests()
    head = {"X-Forwarded-For": "5.6.7.8"}
    body = {"address": SAMPLE_ADDRESSES[0]}

    codes = [client.post("/api/trace", json=body, headers=head).status_code for _ in range(3)]

    assert codes == [503, 503, 503], codes
    assert len(rate_limit._hits[rate_limit.bucket_for("5.6.7.8")]) == 0



def test_sweep_evicts_a_bucket_whose_last_hit_is_older_than_the_window():
    from titletrace.api.rate_limit import _GLOBAL_KEY, _hits, _sweep, reset_for_tests

    reset_for_tests()
    _hits["1.2.3.4"] = [100.0]
    _hits["5.6.7.8"] = [900.0]
    _hits[_GLOBAL_KEY] = [100.0]

    _sweep(cutoff=500.0)

    # Without the eviction the map grows for the life of the process, which is
    # what the bucket ceiling is there to bound. The global key is exempt by
    # design: it is the shared fallback, not a caller.
    assert sorted(_hits) == sorted([_GLOBAL_KEY, "5.6.7.8"])
    reset_for_tests()

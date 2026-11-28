"""The per-IP throttle, and the header-trust decision it rests on."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from titletrace.api import rate_limit
from titletrace.demo import RECORDED_ADDRESSES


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
    from titletrace.demo import recorded_transport

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "quota.json")
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")
    monkeypatch.setattr(routes, "_quota_unwritable", False)
    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 100)
    monkeypatch.setattr(routes, "get_http_client",
                        lambda: httpx.AsyncClient(transport=recorded_transport()))

    async def no_synthesis(state):
        return {}

    monkeypatch.setattr(routes, "synthesize_report", no_synthesis)
    from titletrace.api.main import app

    with TestClient(app) as c:
        yield c


def test_the_real_route_returns_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 2)
    body = {"address": RECORDED_ADDRESSES[0]}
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
    body = {"address": RECORDED_ADDRESSES[0]}

    first = client.post("/api/trace", json=body,
                        headers={"X-Forwarded-For": "1.1.1.1, 5.6.7.8"})
    second = client.post("/api/trace", json=body,
                         headers={"X-Forwarded-For": "2.2.2.2, 5.6.7.8"})

    assert first.status_code == 200
    assert second.status_code == 429


def test_a_throttled_request_does_not_spend_a_live_trace(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": RECORDED_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    client.post("/api/trace", json=body, headers=head)
    used_after_one = routes._live_traces_used()
    assert client.post("/api/trace", json=body, headers=head).status_code == 429

    assert routes._live_traces_used() == used_after_one


def test_an_invalid_address_costs_no_slot(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    head = {"X-Forwarded-For": "5.6.7.8"}

    assert client.post("/api/trace", json={"address": "  "}, headers=head).status_code == 422

    assert client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]},
                       headers=head).status_code == 200


def test_the_demo_route_falls_back_to_recorded_rather_than_refusing(client, monkeypatch):
    """It already has a recorded mode and a field for saying why, so a throttled
    visitor gets a working page instead of an error."""
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": RECORDED_ADDRESSES[0]}
    head = {"X-Forwarded-For": "5.6.7.8"}

    first = client.post("/api/demo/trace", json=body, headers=head).json()
    second = client.post("/api/demo/trace", json=body, headers=head).json()

    assert first["mode"] == "live", first["mode_reason"]
    assert second["mode"] == "recorded"
    assert "hour" in second["mode_reason"]


def test_a_throttled_demo_request_spends_no_live_trace(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1)
    body = {"address": RECORDED_ADDRESSES[0]}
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
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 10_000)
    monkeypatch.setattr(rate_limit, "_MAX_BUCKETS", 16)
    rate_limit.reset_for_tests()

    for n in range(200):
        rate_limit.check(f"10.0.{n // 256}.{n % 256}")

    assert len(rate_limit._hits) <= 17, len(rate_limit._hits)
    assert "overflow" in rate_limit._hits


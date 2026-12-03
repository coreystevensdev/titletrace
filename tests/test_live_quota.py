"""ATTOM's free tier is 200 calls a month and has no per-call price, so the
dollar cap cannot see it. A public live endpoint burns it in one afternoon.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from titletrace.demo import RECORDED_ADDRESSES


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Live mode here means "took the live branch", not "reached ATTOM". The
    branch is what the quota gates, so the transport underneath it is given
    the recordings and the model call is stubbed."""
    from titletrace.api import routes
    from titletrace.demo import recorded_transport

    import httpx

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "quota.json")
    # The in-process floor is process state, so a fresh one per test is what
    # "a fresh process" means here.
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")
    monkeypatch.setattr(routes, "_quota_unwritable", False)
    monkeypatch.setattr(routes, "get_http_client",
                        lambda: httpx.AsyncClient(transport=recorded_transport()))

    async def no_synthesis(state):
        return {}

    monkeypatch.setattr(routes, "synthesize_report", no_synthesis)
    from titletrace.api.main import app

    with TestClient(app) as c:
        yield c


def test_live_mode_stops_once_the_monthly_trace_share_is_used(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 2)

    modes = []
    for _ in range(4):
        body = client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]}).json()
        modes.append(body["mode"])

    assert modes[:2] == ["live", "live"], modes
    assert modes[2:] == ["recorded", "recorded"], modes


def test_the_reason_names_the_quota_rather_than_the_keys(client, monkeypatch):
    """'No ATTOM key configured' would be a lie once the key is there."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 0)

    body = client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]}).json()

    assert body["mode"] == "recorded"
    assert "quota" in body["mode_reason"].lower() or "share" in body["mode_reason"].lower()


def test_the_quota_survives_a_restart(client, monkeypatch, tmp_path):
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 5)
    client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]})

    assert routes._live_traces_used() == 1


def test_an_unwritable_ledger_stops_live_mode_rather_than_never_counting(client, monkeypatch, tmp_path):
    """The counter is read back from the file it failed to write, so a silent
    write failure leaves it at zero forever and live mode never stops. That is
    unlimited ATTOM calls on a read-only disk."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 50)

    def no_writes(*a, **kw):
        raise OSError("read-only file system")

    monkeypatch.setattr(routes.Path, "write_text", no_writes, raising=False)

    modes = [
        client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]}).json()["mode"]
        for _ in range(4)
    ]

    assert "recorded" in modes, f"live mode never stopped with an unwritable ledger: {modes}"


def test_the_in_process_count_is_a_floor_under_the_file(client, monkeypatch, tmp_path):
    """Two requests that both read N before either writes would both store N+1,
    losing one. The in-process counter cannot be lost that way."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 50)
    for _ in range(3):
        client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]})

    # the file is wiped behind the process, as a stale container restart might
    routes._QUOTA_PATH.unlink(missing_ok=True)

    assert routes._live_traces_used() >= 3, "a deleted ledger reset the count to zero"


@pytest.mark.asyncio
async def test_concurrent_traces_cannot_share_one_quota_slot(monkeypatch, tmp_path):
    """Twelve concurrent traces must count as twelve.

    It holds today because the increment is synchronous and the event loop runs
    it to completion. That is a property of the code rather than of a lock, so
    this is the test that notices if an await ever appears inside it."""
    import httpx

    from titletrace.api import rate_limit, routes
    from titletrace.demo import recorded_transport

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "quota.json")
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")
    monkeypatch.setattr(routes, "_quota_unwritable", False)
    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 100)
    # The subject here is the ledger's increment, not the throttle. Twelve
    # concurrent requests from one address would otherwise be refused after the
    # fifth and this would stop measuring what the docstring says.
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR", 1000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_GLOBAL", 1000)
    monkeypatch.setattr(rate_limit, "TRACES_PER_HOUR_NETWORK", 1000)
    monkeypatch.setattr(routes, "get_http_client",
                        lambda: httpx.AsyncClient(transport=recorded_transport()))

    async def no_synthesis(state):
        return {}

    monkeypatch.setattr(routes, "synthesize_report", no_synthesis)

    from titletrace.api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        await asyncio.gather(*(
            c.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]})
            for _ in range(12)
        ))

    assert routes._live_traces_used() == 12, (
        f"12 live traces counted as {routes._live_traces_used()}; updates were lost"
    )


def test_the_real_trace_route_consumes_the_same_ledger(client, monkeypatch):
    """/api/trace was spending ATTOM calls uncounted while /api/demo/trace
    metered them, so the guard protected one door and the other stood open.
    The quota belongs to the shared vendor key, not to a route."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 5)
    assert routes._live_traces_used() == 0

    client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]})

    assert routes._live_traces_used() == 1


def test_the_two_routes_draw_from_one_allowance(client, monkeypatch):
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 5)

    client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]})
    client.post("/api/demo/trace", json={"address": RECORDED_ADDRESSES[0]})

    assert routes._live_traces_used() == 2


def test_the_real_trace_route_refuses_once_the_share_is_used(client, monkeypatch):
    """This route has no recorded mode, so an exhausted allowance is a refusal
    rather than a quietly degraded answer."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 0)

    response = client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]})

    assert response.status_code == 503
    detail = response.json()["detail"].lower()
    assert "share" in detail or "quota" in detail


def test_a_refused_trace_is_not_counted_against_the_share(client, monkeypatch):
    """The ledger records calls that were made. A refusal makes none."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 1)
    client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]})
    assert routes._live_traces_used() == 1

    assert client.post("/api/trace", json={"address": RECORDED_ADDRESSES[0]}).status_code == 503

    assert routes._live_traces_used() == 1


def test_an_empty_address_is_rejected_before_the_ledger_is_touched(client, monkeypatch):
    """422 for a bad request must not cost a trace."""
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_LIVE_TRACES_PER_MONTH", 5)

    assert client.post("/api/trace", json={"address": "   "}).status_code == 422

    assert routes._live_traces_used() == 0



def test_the_readme_burst_figure_matches_the_cap():
    """The README says how many requests drain the month, so it has to be the cap.

    It said 34 for a while, which is ATTOM's 200 divided by the six calls a
    trace makes. That was the binding constraint before this app had a monthly
    cap of its own. Now _LIVE_TRACES_PER_MONTH refuses first, so the number a
    reader needs is 30, and the two sat two clauses apart in one sentence
    disagreeing with each other.
    """
    import re
    from pathlib import Path

    from titletrace.api.routes import _LIVE_TRACES_PER_MONTH

    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    bursts = re.findall(r"one burst of (\d+) requests", readme)

    assert bursts, "the sentence this pins has been reworded, so update this test with it"
    assert bursts == [str(_LIVE_TRACES_PER_MONTH)], bursts


def test_live_is_off_without_an_anthropic_key(monkeypatch):
    from titletrace.api import routes

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    live, reason = routes._live_is_available()

    # Vendor data with no model to write the report is a half-trace. The page
    # shows this sentence, so it has to name which key is missing.
    assert live is False
    assert "No Anthropic key" in reason


def test_live_is_off_once_the_model_budget_is_spent(monkeypatch, tmp_path):
    from titletrace.api import routes

    monkeypatch.setenv("ATTOM_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "quota.json")
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")
    monkeypatch.setattr(routes, "_quota_unwritable", False)

    class _Spent:
        def check(self, _estimate):
            return type(
                "V", (), {"allowed": False, "trip": "monthly", "observed": 0.0}
            )()

    monkeypatch.setattr(routes, "_CAP", _Spent())

    live, reason = routes._live_is_available()

    # The ATTOM quota and the model budget are separate ceilings and either one
    # closing is enough to serve from recordings.
    assert live is False
    assert "model budget" in reason


def test_demo_trace_rejects_an_empty_address(client):
    resp = client.post("/api/demo/trace", json={"address": "   "})

    # Whitespace is not an address. Reaching the graph with one spends a
    # live-trace from the month's share to parse nothing.
    assert resp.status_code == 422
    assert resp.json()["detail"] == "address is required"


def test_an_unreadable_quota_ledger_counts_as_fully_used(monkeypatch, tmp_path):
    from titletrace.api import routes

    bad = tmp_path / "quota.json"
    bad.write_text("{truncated")
    monkeypatch.setattr(routes, "_QUOTA_PATH", bad)
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")

    used = routes._live_traces_used()

    # Unreadable is not evidence of unused. Reading a half-written ledger as
    # zero hands out a fresh month's worth of ATTOM calls on every restart,
    # which is the one failure here that spends real quota.
    assert used == routes._LIVE_TRACES_PER_MONTH


def test_a_missing_quota_ledger_counts_as_unused(monkeypatch, tmp_path):
    from titletrace.api import routes

    monkeypatch.setattr(routes, "_QUOTA_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(routes, "_counted_this_process", 0)
    monkeypatch.setattr(routes, "_counted_month", "")

    # A first boot has no file, which is different from a corrupt one and must
    # not lock live mode off before a single trace has run.
    assert routes._live_traces_used() == 0

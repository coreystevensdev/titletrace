"""One slow vendor must not hold a visitor for minutes, or leave half a trace that
reads as a clean record."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from titletrace.demo import SAMPLE_ADDRESSES, demo_client


@pytest.fixture
def client(monkeypatch):
    from titletrace.api import routes
    from titletrace.api.main import app

    async def silent(*_):
        await asyncio.sleep(5)

    monkeypatch.setattr("titletrace.graph.search_liens_attom", silent)
    monkeypatch.setattr(routes, "_TRACE_SECONDS", 0.2)
    monkeypatch.setattr(routes, "_live_is_available", lambda: (True, "live"))
    monkeypatch.setattr(routes, "_record_live_trace", lambda: None)
    monkeypatch.setattr(routes, "get_http_client", demo_client)

    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("path", ["/api/trace", "/api/demo/trace"])
def test_a_trace_that_runs_too_long_stops_and_says_so(client, path):
    body = client.post(path, json={"address": SAMPLE_ADDRESSES[1]}).json()

    assert "stopped" in body["error"]
    assert "not a bad address" in body["error"]
    assert body["duration_ms"] < 3000
    assert body["report"] is None
    # an unfinished lien lookup is an empty list, which the page would show as no liens
    assert body.get("parcel") is None

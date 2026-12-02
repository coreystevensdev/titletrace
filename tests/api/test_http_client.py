"""The shared AsyncClient is process state, so closing it has to be safe twice."""

from __future__ import annotations

import pytest

from titletrace.api import http_client


@pytest.mark.asyncio
async def test_closing_with_nothing_open_is_a_no_op(monkeypatch):
    monkeypatch.setattr(http_client, "_http_client", None)

    # Runs from the shutdown hook, which fires whether or not startup got as
    # far as opening a client.
    await http_client.close_http_client()

    assert http_client._http_client is None


@pytest.mark.asyncio
async def test_closing_twice_is_a_no_op(monkeypatch):
    monkeypatch.setattr(http_client, "_http_client", None)
    http_client.open_http_client()
    assert http_client._http_client is not None

    await http_client.close_http_client()
    await http_client.close_http_client()

    assert http_client._http_client is None

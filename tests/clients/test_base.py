"""as_float / as_int: the converters that keep a vendor typo from ending a trace."""

from __future__ import annotations

import pytest

from titletrace.clients._base import as_float, as_int


@pytest.mark.parametrize("value", [None, ""])
def test_absent_reads_as_none(value):
    assert as_float(value) is None
    assert as_int(value) is None


@pytest.mark.parametrize(
    "value,expected",
    [("1500.00", 1500.0), ("0", 0.0), (1500, 1500.0), (1500.5, 1500.5), ("-12.5", -12.5),
     ("$4,500.75", 4500.75)],
)
def test_parses_the_numbers_vendors_actually_send(value, expected):
    assert as_float(value) == expected


@pytest.mark.parametrize("value", ["N/A", "n/a", "-", "unknown", [], {}])
def test_unreadable_reads_as_none_rather_than_raising(value):
    """A bare float() raises ValueError here, which is not an httpx error, so it
    escapes the per-node handlers and takes the whole trace down."""
    assert as_float(value) is None
    assert as_int(value) is None


def test_as_int_truncates_a_float_string():
    assert as_int("1997.0") == 1997
    assert as_int("1997.9") == 1997


def test_zero_is_preserved_not_swallowed():
    """0.0 is falsy, so a converter that returns None for it would lose a real
    reading of zero."""
    assert as_float("0") == 0.0
    assert as_float(0) == 0.0
    assert as_int("0") == 0


@pytest.fixture
def no_backoff(monkeypatch):
    """The real delays are 1s, 2s, 4s. Recorded rather than slept."""
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("titletrace.clients._base.asyncio.sleep", fake_sleep)
    return slept


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_a_retryable_status_is_retried_and_then_succeeds(no_backoff, status):
    import httpx
    import respx

    from titletrace.clients._base import get_json

    async with httpx.AsyncClient() as client:
        with respx.mock:
            route = respx.get("https://vendor.test/x").mock(
                side_effect=[
                    httpx.Response(status),
                    httpx.Response(status),
                    httpx.Response(200, json={"ok": True}),
                ]
            )
            assert await get_json(client, "https://vendor.test/x") == {"ok": True}

    # 429 is ATTOM throttling rather than refusing. Giving up on the first one
    # would drop a trace that was going to work on the next attempt.
    assert route.call_count == 3
    assert no_backoff == [1.0, 2.0]


@pytest.mark.asyncio
async def test_a_null_reads_as_missing_and_a_zero_does_not():
    import httpx
    import respx

    from titletrace.clients._base import get_json

    reply = {"owner": None, "sales": [{"saleAmt": 0, "transType": None}]}
    async with httpx.AsyncClient() as client:
        with respx.mock:
            respx.get("https://vendor.test/x").mock(return_value=httpx.Response(200, json=reply))
            assert await get_json(client, "https://vendor.test/x") == {"sales": [{"saleAmt": 0}]}


@pytest.mark.asyncio
async def test_retries_are_bounded_and_the_last_failure_is_raised(no_backoff):
    import httpx
    import respx

    from titletrace.clients._base import _MAX_RETRIES, get_json

    async with httpx.AsyncClient() as client:
        with respx.mock:
            route = respx.get("https://vendor.test/x").mock(
                return_value=httpx.Response(429)
            )
            with pytest.raises(httpx.HTTPStatusError):
                await get_json(client, "https://vendor.test/x")

    # A vendor that is throttling everything must not be hammered forever: the
    # last attempt stops retrying and lets raise_for_status through, so the
    # node above can log and degrade.
    assert route.call_count == _MAX_RETRIES + 1
    assert no_backoff == [1.0, 2.0, 4.0]


@pytest.mark.asyncio
async def test_a_timeout_on_every_attempt_raises_the_timeout_itself(no_backoff):
    import httpx
    import respx

    from titletrace.clients._base import _MAX_RETRIES, get_json

    async with httpx.AsyncClient() as client:
        with respx.mock:
            route = respx.get("https://vendor.test/x").mock(
                side_effect=httpx.TimeoutException("too slow")
            )
            with pytest.raises(httpx.TimeoutException):
                await get_json(client, "https://vendor.test/x")

    # The timeout branch keeps last_exc so the caller sees what actually
    # happened, rather than the generic exhausted-retries RequestError.
    assert route.call_count == _MAX_RETRIES + 1


@pytest.mark.asyncio
async def test_a_vendor_that_goes_silent_is_given_up_on_as_a_timeout(monkeypatch):
    """Four attempts of thirty seconds each held a whole trace for two minutes."""
    import asyncio

    import httpx

    from titletrace.clients import _base

    async def silent(request):
        await asyncio.sleep(5)

    monkeypatch.setattr(_base, "_LOOKUP_SECONDS", 0.02)
    async with httpx.AsyncClient(transport=httpx.MockTransport(silent)) as client:
        with pytest.raises(httpx.TimeoutException, match="vendor.test"):
            await _base.get_records(client, "https://vendor.test/x", "rows")

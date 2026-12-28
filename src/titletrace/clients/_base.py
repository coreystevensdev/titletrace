"""Shared HTTP client base with retry/timeout for all TitleTrace data sources.

All external API calls use a 30-second timeout and exponential backoff on
HTTP 429 and 503 only. Non-transient errors (4xx except 429, 5xx except 503)
are not retried -- they indicate a data or auth problem, not a transient one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {429, 503}
_MAX_RETRIES = 3
_TIMEOUT = httpx.Timeout(30.0)
# retries included, so one silent vendor becomes a failed lookup before the trace runs out of time
_LOOKUP_SECONDS = 40


def as_float(value: object) -> float | None:
    """Parse a vendor-supplied number, returning None when it is absent or unreadable.

    Vendors send numbers as strings and occasionally send something else: "N/A",
    a blank, a dash. A bare float() on those raises ValueError, which is not an
    httpx error, so it sails straight through the per-node handlers that exist to
    turn a vendor problem into a data gap and takes the whole trace with it.
    None is the honest answer for a field nobody could read. Callers that cannot
    represent "unknown" must not substitute zero: see fetch_tax_status_opa.
    """
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("$", "").replace(",", ""))
    except ValueError:
        logger.warning("unparseable_vendor_number value=%r", value)
        return None


def as_int(value: object) -> int | None:
    """as_float's integer twin. Truncates, so "1997.0" reads as 1997."""
    parsed = as_float(value)
    return None if parsed is None else int(parsed)


def _without_nulls(value):
    """Drop null fields, so one reads like a field that was never sent. The clients
    use .get(key, default), and that hands a null straight back. A null where a
    whole record should be is refused, since a dropped record reads as none on file."""
    if isinstance(value, dict):
        return {k: _without_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        if None in value:
            raise ValueError("a null in place of a record")
        return [_without_nulls(v) for v in value]
    return value


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """GET a JSON endpoint with retry/backoff. Raises httpx.HTTPStatusError on
    final failure after exhausting retries."""
    delay = 1.0
    last_exc: Exception | None = None
    for attempt in range(_MAX_RETRIES + 1):
        try:
            resp = await client.get(url, params=params, headers=headers, timeout=_TIMEOUT)
            if resp.status_code in _RETRYABLE_STATUS and attempt < _MAX_RETRIES:
                logger.warning(
                    "retryable_status url=%s status=%d attempt=%d delay=%.1f",
                    url,
                    resp.status_code,
                    attempt,
                    delay,
                )
                await asyncio.sleep(delay)
                delay *= 2
                continue
            resp.raise_for_status()
            try:
                return _without_nulls(resp.json())
            except ValueError as exc:
                raise httpx.DecodingError(f"unreadable reply from {url}: {exc}", request=resp.request) from exc
        except httpx.TimeoutException as exc:
            last_exc = exc
            if attempt < _MAX_RETRIES:
                logger.warning("timeout url=%s attempt=%d delay=%.1f", url, attempt, delay)
                await asyncio.sleep(delay)
                delay *= 2
            continue
    raise last_exc or httpx.RequestError(f"exhausted retries for {url}")


async def get_records(
    client: httpx.AsyncClient,
    url: str,
    key: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The list a vendor sends under `key`. An error can arrive with a 200 and no
    list, and that has to fail, because read as empty it passes for a clean record."""
    try:
        async with asyncio.timeout(_LOOKUP_SECONDS):
            data = await get_json(client, url, params=params, headers=headers)
    except TimeoutError as exc:
        raise httpx.ReadTimeout(f"no answer from {url} in {_LOOKUP_SECONDS} seconds") from exc
    records = data.get(key) if isinstance(data, dict) else None
    if not isinstance(records, list):
        raise httpx.DecodingError(f"no {key} list from {url}")
    return records

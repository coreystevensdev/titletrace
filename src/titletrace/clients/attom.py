"""ATTOM Data Solutions API client.

ATTOM is the primary data spine for non-Philadelphia PA counties and all NJ
properties. It provides parcel details, deed history, lien data, encumbrances,
and the property class. Requires an ATTOM_API_KEY from https://api.attomdata.com.

Free tier limits: 200 API calls/month. All calls include exponential backoff
on 429 to stay within rate limits.
"""

from __future__ import annotations

import asyncio
import os

import httpx

from titletrace.clients._base import as_float, as_int, get_records
from titletrace.state import (
    EncumbranceResult,
    LienResult,
    LienholderDetail,
    OwnerRecord,
    ParcelResult,
    TaxClaimDetail,
    ZoningResult,
)

_ATTOM_BASE = "https://api.gateway.attomdata.com/propertyapi/v1.0.0"


def _headers() -> dict[str, str]:
    key = os.environ.get("ATTOM_API_KEY", "")
    return {"apikey": key, "accept": "application/json"}


def _lower_keys(value):
    # a published ATTOM answer has yearbuilt beside countrySubd, so don't trust the capitals
    if isinstance(value, dict):
        return {k.lower(): _lower_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_lower_keys(v) for v in value]
    return value


async def _properties(client: httpx.AsyncClient, path: str, params: dict[str, str]) -> list[dict]:
    """The records in one ATTOM answer.

    "Nothing on record" arrives as a 400 whose body says SuccessWithoutResult,
    so that one is an empty list.
    """
    try:
        records = await get_records(
            client, f"{_ATTOM_BASE}{path}", "property", params=params, headers=_headers()
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 400 and "SuccessWithoutResult" in exc.response.text:
            return []
        raise
    return _lower_keys(records)


async def fetch_parcel_attom(
    client: httpx.AsyncClient,
    address1: str,
    address2: str,
) -> ParcelResult | None:
    """Fetch parcel details by street address. address1 = street, address2 = city+state+zip."""
    props = await _properties(client, "/property/detail", {"address1": address1, "address2": address2})
    if not props:
        return None
    p = props[0]
    identifier = p.get("identifier", {})
    address = p.get("address", {})
    lot = p.get("lot", {})
    summary = p.get("summary", {})
    location = p.get("location", {})
    return ParcelResult(
        parcel_id=identifier.get("apn", ""),
        address=address.get("line1", address1),
        city=address.get("locality") or address.get("city", ""),
        state=address.get("countrysubd", ""),
        zip_code=address.get("postal1", ""),
        owner_name=p.get("owner", {}).get("owner1", {}).get("fullname"),
        lot_size_sqft=as_float(lot.get("lotsize2")),  # lotsize1 is acres
        year_built=as_int(summary.get("yearbuilt")),
        land_use=summary.get("propsubtype"),
        latitude=as_float(location.get("latitude")),
        longitude=as_float(location.get("longitude")),
        source="ATTOM",
    )


async def fetch_ownership_attom(
    client: httpx.AsyncClient,
    address1: str,
    address2: str,
    limit: int = 10,
) -> list[OwnerRecord]:
    """Fetch deed/sale transfer history from ATTOM."""
    props = await _properties(client, "/saleshistory/basichistory", {"address1": address1, "address2": address2})
    records = []
    for sale in props[:limit]:
        s = sale.get("sale", {})
        records.append(
            OwnerRecord(
                owner_name=sale.get("owner", {}).get("owner1", {}).get("fullname", "Unknown"),
                sale_date=s.get("saletransdate"),
                sale_price=as_float(s.get("saleamt")),
                document_type=s.get("transtype"),
                source="ATTOM",
            )
        )
    return records


_ENCUMBRANCE_LIEN_TYPE = "encumbrance"

# search_liens_attom and search_encumbrances_attom both read /alllien/detail
# and only differ in which lienType they keep, so they share one in-flight
# fetch per (apn, state) instead of hitting ATTOM's 200-calls/month free tier
# twice for the same data. The two graph nodes calling these run concurrently
# in the same parallel fan-out step, so the second caller usually joins the
# first's request rather than starting its own.
_inflight_lien_fetches: dict[tuple[str, str], asyncio.Task] = {}


def _liens(prop: dict) -> list[dict]:
    """A property with nothing against it sends an empty list. No list at all is
    a broken answer, and read as empty it passes for a clean record."""
    liens = prop.get("liens")
    if not isinstance(liens, list):
        raise httpx.DecodingError("no lien list in ATTOM's answer")
    return liens


async def _get_lien_items(client: httpx.AsyncClient, apn: str, state: str) -> list[dict]:
    props = await _properties(client, "/alllien/detail", {"apn": apn, "state": state})
    items: list[dict] = []
    for prop in props:
        items.extend(_liens(prop))
    return items


async def _fetch_lien_items_attom(client: httpx.AsyncClient, apn: str, state: str) -> list[dict]:
    key = (apn, state)
    task = _inflight_lien_fetches.get(key)
    if task is None:
        task = asyncio.ensure_future(_get_lien_items(client, apn, state))
        _inflight_lien_fetches[key] = task
        task.add_done_callback(lambda _: _inflight_lien_fetches.pop(key, None))
    return await task


async def search_liens_attom(
    client: httpx.AsyncClient,
    apn: str,
    state: str,
) -> list[LienResult]:
    """Retrieve lien data for a parcel from ATTOM, excluding encumbrance-typed items."""
    items = await _fetch_lien_items_attom(client, apn, state)
    return [
        LienResult(
            lien_type=lien.get("lientype", "unknown"),
            amount=as_float(lien.get("lienamt")),
            recorded_date=lien.get("recordingdate"),
            lienholder=lien.get("lienholdername"),
            status=lien.get("lienstatus", "unknown"),
            source="ATTOM",
        )
        for lien in items
        if lien.get("lientype", "").lower() != _ENCUMBRANCE_LIEN_TYPE
    ]


async def search_encumbrances_attom(
    client: httpx.AsyncClient,
    apn: str,
    state: str,
) -> list[EncumbranceResult]:
    """Retrieve encumbrance data for a parcel from ATTOM, i.e. the encumbrance-typed items."""
    items = await _fetch_lien_items_attom(client, apn, state)
    return [
        EncumbranceResult(
            encumbrance_type=enc.get("lientype", "unknown"),
            description=enc.get("liencomment"),
            recorded_date=enc.get("recordingdate"),
            source="ATTOM",
        )
        for enc in items
        if enc.get("lientype", "").lower() == _ENCUMBRANCE_LIEN_TYPE
    ]


async def fetch_zoning_attom(
    client: httpx.AsyncClient,
    address1: str,
    address2: str,
) -> ZoningResult | None:
    """ATTOM's property class, which is not a zoning code."""
    props = await _properties(client, "/property/detail", {"address1": address1, "address2": address2})
    if not props:
        return None
    summary = props[0].get("summary", {})
    zoning_code = summary.get("propsubtype", "")
    return ZoningResult(
        zoning_code=zoning_code or "Unknown",
        zoning_description=summary.get("propclass"),
        permit_count=None,
        source="ATTOM",
    )


async def fetch_lienholder_details_attom(
    client: httpx.AsyncClient,
    apn: str,
    state: str,
) -> list[LienholderDetail]:
    """Fetch lienholder name, address, and UCC filing numbers from ATTOM."""
    # Same /alllien/detail endpoint as search_liens_attom; maps the richer
    # per-lienholder fields (address, UCC filing number) skipped in the initial pass.
    props = await _properties(client, "/alllien/detail", {"apn": apn, "state": state})
    details: list[LienholderDetail] = []
    for item in props:
        for lien in _liens(item):
            if lien.get("lientype", "").lower() == _ENCUMBRANCE_LIEN_TYPE:
                continue
            details.append(
                LienholderDetail(
                    lien_type=lien.get("lientype", "unknown"),
                    lienholder_name=lien.get("lienholdername"),
                    lienholder_address=lien.get("lienholderaddr"),
                    ucc_filing_number=lien.get("uccfilenum"),
                    source="ATTOM",
                )
            )
    return details


async def fetch_tax_claim_detail_attom(
    client: httpx.AsyncClient,
    apn: str,
    state: str,
) -> TaxClaimDetail | None:
    """Fetch tax lien claim detail from ATTOM; filters to taxlien type, returns first match."""
    # Called only after determine_tax_status confirmed delinquency. An empty response means
    # the lien is not yet recorded in ATTOM due to county recording lag.
    props = await _properties(client, "/alllien/detail", {"apn": apn, "state": state, "lienType": "taxlien"})
    for item in props:
        for lien in _liens(item):
            claim_year: int | None = None
            raw_year = lien.get("taxyear") or lien.get("recordingdate", "")
            if raw_year:
                claim_year = as_int(str(raw_year)[:4])
            return TaxClaimDetail(
                claim_year=claim_year,
                amount=as_float(lien.get("lienamt")),
                lienholder=lien.get("lienholdername"),
                status=lien.get("lienstatus"),
                source="ATTOM",
            )
    return None

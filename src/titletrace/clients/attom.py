"""ATTOM Data Solutions API client.

ATTOM is the primary data spine for non-Philadelphia PA counties and all NJ
properties. It provides parcel details, deed history, lien data, encumbrances,
and zoning. Requires an ATTOM_API_KEY from https://api.attomdata.com.

Free tier limits: 200 API calls/month. All calls include exponential backoff
on 429 to stay within rate limits.
"""

from __future__ import annotations

import asyncio
import os

import httpx

from titletrace.clients._base import as_float, as_int, get_json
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


async def _properties(client: httpx.AsyncClient, path: str, params: dict[str, str]) -> list[dict]:
    """The records in one ATTOM answer.

    "Nothing on record" arrives as a 400 whose body says SuccessWithoutResult,
    so that one is an empty list. An answer with no property list at all has to
    fail, because read as empty it would pass for a clean record.
    """
    url = f"{_ATTOM_BASE}{path}"
    try:
        data = await get_json(client, url, params=params, headers=_headers())
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 400 and "SuccessWithoutResult" in exc.response.text:
            return []
        raise
    if not isinstance(data, dict) or not isinstance(data.get("property"), list):
        raise httpx.DecodingError(f"no property list from {url}")
    return data["property"]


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
        city=address.get("city", ""),
        state=address.get("countrySubd", ""),
        zip_code=address.get("postal1", ""),
        owner_name=p.get("owner", {}).get("owner1", {}).get("fullName"),
        lot_size_sqft=as_float(lot.get("lotSize1")),
        year_built=as_int(summary.get("yearBuilt")),
        land_use=summary.get("propSubType"),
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
                owner_name=sale.get("owner", {}).get("owner1", {}).get("fullName", "Unknown"),
                sale_date=s.get("saleTransDate"),
                sale_price=as_float(s.get("saleAmt")),
                document_type=s.get("transType"),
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


async def _get_lien_items(client: httpx.AsyncClient, apn: str, state: str) -> list[dict]:
    props = await _properties(client, "/alllien/detail", {"apn": apn, "state": state})
    items: list[dict] = []
    for prop in props:
        items.extend(prop.get("liens", []))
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
            lien_type=lien.get("lienType", "unknown"),
            amount=as_float(lien.get("lienAmt")),
            recorded_date=lien.get("recordingDate"),
            lienholder=lien.get("lienHolderName"),
            status=lien.get("lienStatus", "unknown"),
            source="ATTOM",
        )
        for lien in items
        if lien.get("lienType", "").lower() != _ENCUMBRANCE_LIEN_TYPE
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
            encumbrance_type=enc.get("lienType", "unknown"),
            description=enc.get("lienComment"),
            recorded_date=enc.get("recordingDate"),
            source="ATTOM",
        )
        for enc in items
        if enc.get("lienType", "").lower() == _ENCUMBRANCE_LIEN_TYPE
    ]


async def fetch_zoning_attom(
    client: httpx.AsyncClient,
    address1: str,
    address2: str,
) -> ZoningResult | None:
    """Fetch zoning classification from ATTOM."""
    props = await _properties(client, "/property/detail", {"address1": address1, "address2": address2})
    if not props:
        return None
    summary = props[0].get("summary", {})
    zoning_code = summary.get("propSubType", "")
    return ZoningResult(
        zoning_code=zoning_code or "Unknown",
        zoning_description=summary.get("propClass"),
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
        for lien in item.get("liens", []):
            if lien.get("lienType", "").lower() == _ENCUMBRANCE_LIEN_TYPE:
                continue
            details.append(
                LienholderDetail(
                    lien_type=lien.get("lienType", "unknown"),
                    lienholder_name=lien.get("lienHolderName"),
                    lienholder_address=lien.get("lienHolderAddr"),
                    ucc_filing_number=lien.get("uccFileNum"),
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
        for lien in item.get("liens", []):
            claim_year: int | None = None
            raw_year = lien.get("taxYear") or lien.get("recordingDate", "")
            if raw_year:
                claim_year = as_int(str(raw_year)[:4])
            return TaxClaimDetail(
                claim_year=claim_year,
                amount=as_float(lien.get("lienAmt")),
                lienholder=lien.get("lienHolderName"),
                status=lien.get("lienStatus"),
                source="ATTOM",
            )
    return None

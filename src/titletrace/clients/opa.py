"""Philadelphia OPA (Office of Property Assessment) + OpenDataPhilly client.

Both APIs are free with no key required. OPA provides parcel details,
owner name, assessment, and tax status for Philadelphia properties.
OpenDataPhilly supplements with deed transfer history.

OPA API: https://data.phila.gov/resource/w7rb-qrpr.json (Socrata)
OPA tax: https://data.phila.gov/resource/3qem-6v3v.json (Real Estate Tax)
Transfers: https://data.phila.gov/resource/2upd-bkgb.json (Property Transfers)
"""

from __future__ import annotations

import logging

import httpx

from titletrace.clients._base import as_float, as_int, get_json
from titletrace.state import OwnerRecord, ParcelResult, TaxStatus

logger = logging.getLogger(__name__)

_OPA_BASE = "https://data.phila.gov/resource"
_PARCEL_ENDPOINT = f"{_OPA_BASE}/w7rb-qrpr.json"
_TAX_ENDPOINT = f"{_OPA_BASE}/3qem-6v3v.json"
_TRANSFER_ENDPOINT = f"{_OPA_BASE}/2upd-bkgb.json"


async def _rows(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> list[dict]:
    """The rows in one answer. An error can arrive as an object with a 200, and
    that has to fail like any other bad reply instead of being read as a row."""
    data = await get_json(client, url, params=params)
    if not isinstance(data, list):
        raise httpx.DecodingError(f"no row list from {url}")
    return data


async def fetch_parcel_opa(
    client: httpx.AsyncClient,
    address: str,
) -> ParcelResult | None:
    """Look up a Philadelphia parcel by street address via the OPA API."""
    rows = await _rows(client, _PARCEL_ENDPOINT, {"location": address, "$limit": "1"})
    if not rows:
        return None
    r = rows[0]
    return ParcelResult(
        parcel_id=r.get("parcel_number", ""),
        address=r.get("location", address),
        city="Philadelphia",
        state="PA",
        zip_code=r.get("zip_code", ""),
        owner_name=r.get("owner_1"),
        lot_size_sqft=as_float(r.get("total_area")),
        year_built=as_int(r.get("year_built")),
        land_use=r.get("category_code_description"),
        # Field names "lat"/"lng" are an educated guess for this dataset,
        # not live-verified -- see the ParcelResult docstring in state.py.
        latitude=as_float(r.get("lat")),
        longitude=as_float(r.get("lng")),
        source="Philadelphia OPA",
    )


async def fetch_tax_status_opa(
    client: httpx.AsyncClient,
    parcel_id: str,
) -> TaxStatus | None:
    """Retrieve tax delinquency status from the Philadelphia Real Estate Tax dataset."""
    rows = await _rows(client, _TAX_ENDPOINT, {"parcel_number": parcel_id, "$limit": "1"})
    if not rows:
        return None
    r = rows[0]
    raw_due = r.get("total_due")
    balance = as_float(raw_due)
    if balance is None and raw_due not in (None, ""):
        # A balance that is present but unreadable is not a balance of zero.
        # is_delinquent is a bool with no third state, so reporting False here
        # would tell a title search the taxes are clear on the strength of a
        # value nobody could parse. None makes it a data gap instead.
        logger.warning("opa_tax_status_unreadable_balance parcel=%s value=%r", parcel_id, raw_due)
        return None
    balance = balance or 0.0
    return TaxStatus(
        is_delinquent=balance > 0,
        balance_due=balance if balance > 0 else None,
        last_paid_year=as_int(r.get("last_year_paid")),
        source="Philadelphia OPA Real Estate Tax",
    )


async def fetch_ownership_history_opa(
    client: httpx.AsyncClient,
    parcel_id: str,
    limit: int = 10,
) -> list[OwnerRecord]:
    """Retrieve deed transfer history for a Philadelphia parcel."""
    rows = await _rows(
        client,
        _TRANSFER_ENDPOINT,
        {"opa_account_num": parcel_id, "$limit": str(limit), "$order": "display_date DESC"},
    )
    records = []
    for r in rows:
        records.append(
            OwnerRecord(
                owner_name=r.get("grantees", "Unknown"),
                sale_date=r.get("display_date"),
                sale_price=as_float(r.get("total_consideration")),
                document_type=r.get("document_type"),
                source="OpenDataPhilly Transfers",
            )
        )
    return records

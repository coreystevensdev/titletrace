"""Philadelphia parcels, deeds and property tax, from the city's open data.

Free, with no key. The city answers SQL at one address. It refuses the tax table
with a 403, because it now publishes who owes property tax only as totals by area.
"""

from __future__ import annotations

import logging

import httpx

from titletrace.clients._base import as_float, as_int, get_json
from titletrace.state import OwnerRecord, ParcelResult, TaxStatus

logger = logging.getLogger(__name__)

_SQL = "https://phl.carto.com/api/v2/sql"


def _quote(text: str) -> str:
    """The city takes a whole statement and no parameters, and a stranger typed the
    street that goes into it."""
    return "'" + text.replace("'", "''") + "'"


async def _rows(client: httpx.AsyncClient, sql: str) -> list[dict]:
    """The rows in one answer. An error can arrive with a 200, and that has to fail
    like any other bad reply instead of being read as no rows."""
    data = await get_json(client, _SQL, params={"q": sql})
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise httpx.DecodingError(f"no row list from {_SQL}")
    return rows


async def fetch_parcel_opa(
    client: httpx.AsyncClient,
    address: str,
) -> ParcelResult | None:
    """Look up a Philadelphia parcel by street address. The city stores them in capitals."""
    rows = await _rows(client, (
        "SELECT parcel_number, location, zip_code, owner_1, total_area, year_built, "
        "category_code_description, ST_Y(the_geom) AS lat, ST_X(the_geom) AS lng "
        f"FROM opa_properties_public WHERE location = {_quote(address.upper())} LIMIT 1"
    ))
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
        latitude=as_float(r.get("lat")),
        longitude=as_float(r.get("lng")),
        source="Philadelphia OPA",
    )


async def fetch_tax_status_opa(
    client: httpx.AsyncClient,
    parcel_id: str,
) -> TaxStatus | None:
    """Retrieve tax delinquency status from the city's delinquency table."""
    rows = await _rows(client, (
        "SELECT * FROM real_estate_tax_delinquencies "
        f"WHERE opa_number = {_quote(parcel_id)} LIMIT 1"
    ))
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
    # Mortgages share this table, and changes to one are filed as miscellaneous deeds.
    rows = await _rows(client, (
        "SELECT grantees, display_date, total_consideration, document_type FROM rtt_summary "
        f"WHERE opa_account_num = {_quote(parcel_id)} AND document_type LIKE '%DEED%' "
        "AND document_type NOT IN ('MISCELLANEOUS DEED', 'DEED MISCELLANEOUS') "
        f"ORDER BY display_date DESC NULLS LAST LIMIT {limit}"
    ))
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

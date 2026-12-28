"""LangGraph state schema and all shared Pydantic models for TitleTrace.

The state flows through a single LangGraph StateGraph. All node outputs are
typed fields on TraceState so the graph compiler can validate edges at build
time. Pydantic models represent API response shapes; TypedDict represents the
accumulated graph state.
"""

from __future__ import annotations

import operator
from typing import Annotated

from typing_extensions import TypedDict

from pydantic import BaseModel, ConfigDict, Field


class VendorRecord(BaseModel):
    # a vendor's 40213 where a name belongs raised, and that ended the whole trace
    model_config = ConfigDict(coerce_numbers_to_str=True)


class ParcelResult(VendorRecord):
    parcel_id: str
    address: str
    city: str
    state: str
    zip_code: str
    owner_name: str | None = None
    lot_size_sqft: float | None = None
    year_built: int | None = None
    land_use: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    source: str


class OwnerRecord(VendorRecord):
    owner_name: str
    sale_date: str | None = None
    sale_price: float | None = None
    document_type: str | None = None
    source: str


class LienResult(VendorRecord):
    lien_type: str
    amount: float | None = None
    recorded_date: str | None = None
    lienholder: str | None = None
    status: str
    source: str


class EncumbranceResult(VendorRecord):
    encumbrance_type: str
    description: str | None = None
    recorded_date: str | None = None
    source: str


class ZoningResult(VendorRecord):
    # ATTOM's property class. The zoning names stay because the API already returns them.
    zoning_code: str
    zoning_description: str | None = None
    permit_count: int | None = None
    source: str


class TaxStatus(VendorRecord):
    is_delinquent: bool
    balance_due: float | None = None
    last_paid_year: int | None = None
    source: str


class TaxClaimDetail(VendorRecord):
    claim_year: int | None = None
    amount: float | None = None
    lienholder: str | None = None
    status: str | None = None
    source: str


class FloodZoneResult(VendorRecord):
    zone_designation: str
    zone_description: str
    firm_panel: str | None = None
    effective_date: str | None = None
    source: str = "FEMA NFHL ArcGIS REST"


class LienholderDetail(VendorRecord):
    lien_type: str
    lienholder_name: str | None = None
    lienholder_address: str | None = None
    ucc_filing_number: str | None = None
    source: str


class TraceReport(BaseModel):
    """Synthesized output from the generate node. Always produced even when some
    data sources are unavailable: a missing field stays None and the reason goes
    in data_gaps, so an absent value is never confused with a known-zero one."""

    parcel_id: str | None = None
    address: str
    current_owner: str | None = None
    ownership_history_count: int | None = 0
    lien_count: int | None = 0
    lien_summary: str | None = None
    encumbrance_count: int | None = 0
    tax_delinquent: bool | None = None
    tax_balance_due: float | None = None
    zoning: str | None = None
    flood_zone: str | None = None
    estimated_title_premium_usd: float | None = None
    findings: list[str] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    confidence: str = "partial"


class TraceState(TypedDict):
    raw_address: str
    parcel_id: str | None
    state: str | None
    city: str | None
    parcel: ParcelResult | None
    ownership_history: list[OwnerRecord]
    liens: list[LienResult]
    encumbrances: list[EncumbranceResult]
    zoning: ZoningResult | None
    tax_status: TaxStatus | None
    flood_zone: FloodZoneResult | None
    lienholder_details: list[LienholderDetail]
    tax_claim_detail: TaxClaimDetail | None
    # lookups that errored, so an empty list is never read as a clean record
    failed_lookups: Annotated[list[str], operator.add]
    report: TraceReport | None
    error: str | None


def blank_state(address: str) -> TraceState:
    """A fresh state for one trace.

    The list fields start as lists rather than None on purpose: graph nodes do
    state.get("liens", []) and a key present with a None value defeats that
    default, so the iteration raises instead of skipping.
    """
    return {
        "raw_address": address,
        "parcel_id": None,
        "state": None,
        "city": None,
        "parcel": None,
        "ownership_history": [],
        "liens": [],
        "encumbrances": [],
        "zoning": None,
        "tax_status": None,
        "flood_zone": None,
        "lienholder_details": [],
        "tax_claim_detail": None,
        "failed_lookups": [],
        "report": None,
        "error": None,
    }

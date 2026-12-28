"""Direct tests for the internal fan-out node functions in graph.py.

These test the node functions themselves (not the compiled graph), since
they are plain async functions that take (state, client) and are simple to
exercise in isolation -- matching the existing per-node test style in
tests/nodes/.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from titletrace.clients.attom import _ATTOM_BASE
from titletrace.clients.fema import _FEMA_BASE
from titletrace.clients.opa import _SQL
from titletrace.graph import (
    _determine_tax_status,
    _fetch_flood_zone,
    _fetch_lienholder_detail,
    _fetch_ownership,
    _fetch_tax_claim_detail,
    _fetch_zoning,
    _search_encumbrances,
    _search_liens,
)
from titletrace.state import LienResult, ParcelResult


@pytest.fixture(autouse=True)
def set_attom_key(monkeypatch):
    monkeypatch.setenv("ATTOM_API_KEY", "test-key")


PARCEL_DETAIL_URL = f"{_ATTOM_BASE}/property/detail"
LIEN_URL = f"{_ATTOM_BASE}/alllien/detail"


def _parcel(latitude=None, longitude=None) -> ParcelResult:
    return ParcelResult(
        parcel_id="NJ-001-ABC", address="100 Broad St", city="Trenton", state="NJ",
        zip_code="08608", latitude=latitude, longitude=longitude, source="ATTOM",
    )


def _lien(lien_type: str, amount: float | None = None) -> LienResult:
    return LienResult(lien_type=lien_type, amount=amount, status="active", source="ATTOM")


@pytest.mark.asyncio
async def test_fetch_flood_zone_resolves_when_coordinates_present():
    fema_payload = {
        "features": [{"attributes": {
            "FLD_ZONE": "AE", "ZONE_SUBTY": "", "FIRM_PAN": "34021C0123D", "EFF_DATE": "2015-01-01",
        }}]
    }
    state = {"parcel": _parcel(latitude=40.2216, longitude=-74.7623)}
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=httpx.Response(200, json=fema_payload))
        async with httpx.AsyncClient() as client:
            result = await _fetch_flood_zone(state, client)

    assert result["flood_zone"] is not None
    assert result["flood_zone"].zone_designation == "AE"


@pytest.mark.asyncio
async def test_fetch_flood_zone_omitted_when_coordinates_missing():
    state = {"parcel": _parcel(latitude=None, longitude=None)}
    async with httpx.AsyncClient() as client:
        result = await _fetch_flood_zone(state, client)
    assert result["flood_zone"] is None


@pytest.mark.asyncio
async def test_fetch_flood_zone_omitted_when_no_parcel():
    state = {"parcel": None}
    async with httpx.AsyncClient() as client:
        result = await _fetch_flood_zone(state, client)
    assert result["flood_zone"] is None


@pytest.mark.asyncio
async def test_determine_tax_status_non_philly_delinquent_from_tax_lien():
    state = {
        "city": "Trenton", "state": "NJ",
        "parcel": _parcel(),
        "liens": [_lien("mortgage"), _lien("taxlien", amount=4200.0)],
    }
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)

    assert result["tax_status"] is not None
    assert result["tax_status"].is_delinquent is True
    assert result["tax_status"].balance_due == pytest.approx(4200.0)
    assert result["tax_status"].source == "ATTOM (derived from lien records)"


@pytest.mark.asyncio
async def test_determine_tax_status_non_philly_not_delinquent_with_no_tax_lien():
    state = {
        "city": "Trenton", "state": "NJ",
        "parcel": _parcel(),
        "liens": [_lien("mortgage")],
    }
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)

    assert result["tax_status"] is not None
    assert result["tax_status"].is_delinquent is False
    assert result["tax_status"].balance_due is None


@pytest.mark.asyncio
async def test_determine_tax_status_no_parcel_is_none():
    state = {"city": "Trenton", "state": "NJ", "parcel": None, "liens": []}
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)
    assert result["tax_status"] is None


@pytest.mark.asyncio
async def test_determine_tax_status_survives_an_unreadable_vendor_number():
    """The node catches httpx errors. A ValueError from float("N/A") is not one,
    so before as_float it escaped this handler and ended the whole trace instead
    of leaving a gap, and later it left one nobody was told about. The Philadelphia
    branch has to be the one under test: with city unset the predicate routes to
    ATTOM and OPA is never called, which is how a first pass at this test reported
    a clean pass against the wrong path.
    """
    opa_payload = [{"total_due": "N/A", "last_year_paid": "2022"}]
    state = {
        "city": "Philadelphia", "state": "PA",
        "parcel": ParcelResult(
            parcel_id="884000100", address="1234 Market St", city="Philadelphia",
            state="PA", zip_code="19107", source="Philadelphia OPA",
        ),
        "liens": [],
    }
    with respx.mock:
        respx.get(_SQL).mock(return_value=httpx.Response(200, json={"rows": opa_payload}))
        async with httpx.AsyncClient() as client:
            result = await _determine_tax_status(state, client)

    assert result == {"tax_status": None, "failed_lookups": ["tax status"]}


@pytest.mark.asyncio
async def test_determine_tax_status_philadelphia_uses_opa():
    opa_payload = [{"total_due": "1500.00", "last_year_paid": "2022"}]
    state = {
        "city": "Philadelphia", "state": "PA",
        "parcel": ParcelResult(
            parcel_id="884000100", address="1234 Market St", city="Philadelphia",
            state="PA", zip_code="19107", source="Philadelphia OPA",
        ),
        "liens": [],
    }
    with respx.mock:
        respx.get(_SQL).mock(return_value=httpx.Response(200, json={"rows": opa_payload}))
        async with httpx.AsyncClient() as client:
            result = await _determine_tax_status(state, client)

    assert result["tax_status"] is not None
    assert result["tax_status"].is_delinquent is True
    assert result["tax_status"].balance_due == pytest.approx(1500.00)
    assert result["tax_status"].source == "Philadelphia OPA Real Estate Tax"


@pytest.mark.asyncio
async def test_fetch_ownership_degrades_on_500():
    state = {"raw_address": "100 Broad St, Trenton, NJ 08608", "city": "Trenton", "state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(f"{_ATTOM_BASE}/saleshistory/basichistory").mock(return_value=httpx.Response(500, json={}))
        async with httpx.AsyncClient() as client:
            result = await _fetch_ownership(state, client)
    assert result == {"ownership_history": [], "failed_lookups": ["ownership history"]}


@pytest.mark.asyncio
async def test_fetch_ownership_degrades_on_network_error():
    state = {"raw_address": "100 Broad St, Trenton, NJ 08608", "city": "Trenton", "state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(f"{_ATTOM_BASE}/saleshistory/basichistory").mock(side_effect=httpx.ConnectError("boom"))
        async with httpx.AsyncClient() as client:
            result = await _fetch_ownership(state, client)
    assert result == {"ownership_history": [], "failed_lookups": ["ownership history"]}


@pytest.mark.asyncio
async def test_search_liens_degrades_on_500():
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(500, json={}))
        async with httpx.AsyncClient() as client:
            result = await _search_liens(state, client)
    assert result == {"liens": [], "failed_lookups": ["liens"]}


@pytest.mark.asyncio
async def test_search_liens_degrades_on_network_error():
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(side_effect=httpx.ConnectError("boom"))
        async with httpx.AsyncClient() as client:
            result = await _search_liens(state, client)
    assert result == {"liens": [], "failed_lookups": ["liens"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    {"property": [None]},
    {"property": [{"liens": [None]}]},
])
async def test_a_null_in_place_of_a_record_is_a_failed_lookup(reply):
    """It ended the trace. Dropping it instead would report a clean record."""
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=reply))
        async with httpx.AsyncClient() as client:
            result = await _search_liens(state, client)
    assert result == {"liens": [], "failed_lookups": ["liens"]}


@pytest.mark.asyncio
async def test_search_encumbrances_degrades_on_500():
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(500, json={}))
        async with httpx.AsyncClient() as client:
            result = await _search_encumbrances(state, client)
    assert result == {"encumbrances": [], "failed_lookups": ["encumbrances"]}


@pytest.mark.asyncio
async def test_fetch_zoning_degrades_on_500():
    state = {"raw_address": "100 Broad St, Trenton, NJ 08608"}
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(500, json={}))
        async with httpx.AsyncClient() as client:
            result = await _fetch_zoning(state, client)
    assert result == {"zoning": None, "failed_lookups": ["property class"]}


@pytest.mark.asyncio
async def test_fetch_zoning_degrades_on_network_error():
    state = {"raw_address": "100 Broad St, Trenton, NJ 08608"}
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(side_effect=httpx.ConnectError("boom"))
        async with httpx.AsyncClient() as client:
            result = await _fetch_zoning(state, client)
    assert result == {"zoning": None, "failed_lookups": ["property class"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [
    httpx.Response(500, json={}),
    # The city's own answer on 2026-12-27. It stopped publishing who owes tax.
    httpx.Response(403, json={"error": ["permission denied for table real_estate_tax_delinquencies"]}),
])
async def test_a_philadelphia_tax_lookup_that_fails_is_listed_as_failed(refusal):
    state = {
        "city": "Philadelphia", "state": "PA",
        "parcel": ParcelResult(
            parcel_id="884000100", address="1234 Market St", city="Philadelphia",
            state="PA", zip_code="19107", source="Philadelphia OPA",
        ),
        "liens": [],
    }
    with respx.mock:
        respx.get(_SQL).mock(return_value=refusal)
        async with httpx.AsyncClient() as client:
            result = await _determine_tax_status(state, client)
    assert result == {"tax_status": None, "failed_lookups": ["tax status"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    httpx.Response(500, json={}),
    # FEMA's own answer to a broken query on 2026-12-27, sent with a 200.
    httpx.Response(200, json={"error": {"code": 400, "message": "Failed to execute query.", "details": []}}),
    httpx.Response(200, content=b"null"),
])
async def test_a_flood_lookup_that_fails_is_listed_as_failed(answer):
    state = {"parcel": _parcel(latitude=40.2216, longitude=-74.7623)}
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=answer)
        async with httpx.AsyncClient() as client:
            result = await _fetch_flood_zone(state, client)
    assert result == {"flood_zone": None, "failed_lookups": ["flood zone"]}


@pytest.mark.asyncio
async def test_fetch_lienholder_detail_degrades_on_500():
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(500, json={}))
        async with httpx.AsyncClient() as client:
            result = await _fetch_lienholder_detail(state, client)
    assert result == {"lienholder_details": [], "failed_lookups": ["lienholder details"]}


@pytest.mark.asyncio
async def test_fetch_tax_claim_detail_degrades_on_network_error():
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        respx.get(LIEN_URL).mock(side_effect=httpx.ConnectError("boom"))
        async with httpx.AsyncClient() as client:
            result = await _fetch_tax_claim_detail(state, client)
    assert result == {"tax_claim_detail": None, "failed_lookups": ["tax claim detail"]}


@pytest.mark.asyncio
async def test_search_liens_and_encumbrances_nodes_share_one_attom_call():
    import asyncio

    payload = {
        "property": [
            {
                "liens": [
                    {"lienType": "mortgage", "lienAmt": "250000", "lienHolderName": "First Federal Bank", "lienStatus": "open"},
                    {"lienType": "encumbrance", "lienComment": "Utility easement"},
                ]
            }
        ]
    }
    state = {"state": "NJ", "parcel": _parcel()}
    with respx.mock:
        route = respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        async with httpx.AsyncClient() as client:
            liens_result, enc_result = await asyncio.gather(
                _search_liens(state, client),
                _search_encumbrances(state, client),
            )

    assert route.call_count == 1
    assert len(liens_result["liens"]) == 1
    assert len(enc_result["encumbrances"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "node,expected",
    [
        (_fetch_ownership, {"ownership_history": []}),
        (_search_liens, {"liens": []}),
        (_search_encumbrances, {"encumbrances": []}),
        (_fetch_lienholder_detail, {"lienholder_details": []}),
        (_fetch_tax_claim_detail, {"tax_claim_detail": None}),
    ],
    ids=["ownership", "liens", "encumbrances", "lienholder_detail", "tax_claim_detail"],
)
async def test_a_node_with_no_parcel_spends_no_vendor_call(node, expected):
    """Five nodes, one guard each, and the point is the request not sent.

    Every one of these keys off parcel.parcel_id, so without a parcel there is
    no APN to ask about. ATTOM's free tier is 200 calls a month and the fan-out
    is five wide, so a parcel lookup that came back empty would otherwise burn
    five of them to receive five empty answers.
    """
    async with httpx.AsyncClient() as client:
        with respx.mock:
            attom = respx.get(url__startswith=_ATTOM_BASE).mock(
                return_value=httpx.Response(200, json={"property": []})
            )
            result = await node({"parcel": None, "state": "NJ"}, client)

    assert result == expected
    assert attom.call_count == 0


@pytest.mark.asyncio
async def test_a_failed_lien_lookup_leaves_tax_status_unknown():
    """Outside Philadelphia the lien list is the only delinquency signal, so an
    empty one left by a failure can't be read as taxes paid."""
    state = {"raw_address": "100 Broad St, Trenton, NJ 08608", "city": "Trenton", "state": "NJ",
             "parcel": _parcel(), "liens": [], "failed_lookups": ["liens"]}
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)
    assert result == {"tax_status": None, "failed_lookups": ["tax status"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("lien, owed", [
    ({"status": "open", "amount": 10.0}, True),
    ({"status": "unknown", "amount": None}, True),
    ({"status": "Partially Released", "amount": 10.0}, True),
    ({"status": "unpaid", "amount": 10.0}, True),
    ({"status": "Released", "amount": 10.0}, False),
    ({"status": " satisfied ", "amount": None}, False),
    ({"status": "open", "amount": 0.0}, False),
])
async def test_only_a_tax_lien_still_owed_is_a_tax_debt(lien, owed):
    state = {"city": "Trenton", "state": "NJ", "parcel": _parcel(),
             "liens": [LienResult(lien_type="Tax", source="ATTOM", **lien)]}
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)

    assert result["tax_status"].is_delinquent is owed


@pytest.mark.asyncio
async def test_the_tax_balance_is_the_unpaid_liens_not_the_paid_ones():
    paid = LienResult(lien_type="Tax", amount=900.0, status="paid", source="ATTOM")
    state = {"city": "Trenton", "state": "NJ", "parcel": _parcel(),
             "liens": [paid, _lien("Tax", amount=4200.0)]}
    async with httpx.AsyncClient() as client:
        result = await _determine_tax_status(state, client)

    assert result["tax_status"].balance_due == 4200.0


@pytest.mark.asyncio
@pytest.mark.parametrize("latitude, longitude", [(None, None), (40.2216, None), (None, -74.7623)])
async def test_a_parcel_with_no_map_point_lists_the_flood_zone_as_failed(latitude, longitude):
    async with httpx.AsyncClient() as client:
        result = await _fetch_flood_zone({"parcel": _parcel(latitude, longitude)}, client)

    assert result == {"flood_zone": None, "failed_lookups": ["flood zone"]}


@pytest.mark.asyncio
async def test_a_philadelphia_parcel_from_attom_never_reaches_the_city():
    """The city's tables are keyed on its own parcel number. Asked with ATTOM's, they
    answer about nobody or about somebody else."""
    parcel = _parcel().model_copy(update={"city": "Philadelphia", "state": "PA"})
    state = {"raw_address": "1234 Market St, Philadelphia, PA 19107", "city": "Philadelphia",
             "state": "PA", "parcel": parcel, "liens": []}
    sales = {"property": [{"saleHistory": [{"saleTransDate": "2020-01-02", "buyerName": "A BUYER"}]}]}
    with respx.mock(assert_all_called=False) as vendors:
        city = vendors.get(_SQL).mock(return_value=httpx.Response(200, json={"rows": []}))
        vendors.get(f"{_ATTOM_BASE}/saleshistory/basichistory").mock(
            return_value=httpx.Response(200, json=sales))
        async with httpx.AsyncClient() as client:
            deeds = await _fetch_ownership(state, client)
            tax = await _determine_tax_status(state, client)

    assert [d.owner_name for d in deeds["ownership_history"]] == ["A BUYER"]
    assert tax == {"tax_status": None, "failed_lookups": ["tax status"]}
    assert not city.called


@pytest.mark.asyncio
async def test_the_unit_reaches_attom_with_the_street_on_every_lookup():
    state = {"raw_address": "500 Main St, Apt 2, Trenton, NJ 08608", "city": "Trenton", "state": "NJ",
             "parcel": _parcel()}
    with respx.mock:
        attom = respx.get(url__startswith=_ATTOM_BASE).mock(
            return_value=httpx.Response(200, json={"property": []}))
        async with httpx.AsyncClient() as client:
            await _fetch_ownership(state, client)
            await _fetch_zoning(state, client)

    asked = [(c.request.url.params["address1"], c.request.url.params["address2"]) for c in attom.calls]
    assert asked == [("500 Main St Apt 2", "Trenton, NJ 08608")] * 2

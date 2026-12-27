"""Sample traces for a deployment with no vendor API keys.

The point of answering at the transport layer rather than stubbing the clients
is that everything above the socket still runs: retry classification, response
parsing, the graph's fan-out, and the conditional drill-down routing. These
tests assert that, because a sample that bypassed the real code would prove
nothing about the real code.
"""

from __future__ import annotations

import pytest

from titletrace.demo import SAMPLE_ADDRESSES, demo_client, sample_transport
from titletrace.clients import attom
from titletrace.clients.fema import fetch_flood_zone
from titletrace.graph import build_graph
from titletrace.state import blank_state

PHILADELPHIA, HADDONFIELD, WAYNE = SAMPLE_ADDRESSES


async def _trace(address):
    async def no_synthesis(state):
        return {}

    async with demo_client() as client:
        return await build_graph(client, synthesize=no_synthesis).ainvoke(blank_state(address))


@pytest.mark.asyncio
@pytest.mark.parametrize("address,panel,effective", [
    (PHILADELPHIA, "4207570183G", "2007-01-17"),
    (HADDONFIELD, "34007C0043E", "2007-09-28"),
    (WAYNE, "42045C0017F", "2009-11-18"),
])
async def test_the_sample_flood_zones_are_femas_own_answers(address, panel, effective):
    """Asked of the live NFHL service on 2026-12-26. The sample had made-up panel
    numbers, and a high-risk zone for a point FEMA rates as minimal hazard."""
    flood = (await _trace(address))["flood_zone"]

    assert (flood.zone_designation, flood.firm_panel, flood.effective_date) == ("X", panel, effective)


@pytest.mark.asyncio
async def test_the_philadelphia_sample_agrees_with_itself():
    result = await _trace(PHILADELPHIA)

    assert result["zoning"].zoning_code == "CMX-5"
    assert result["zoning"].zoning_description == "Commercial"
    assert [o.owner_name for o in result["ownership_history"]] == [
        "CHESTNUT PARTNERS LP", "1201 CHESTNUT ASSOCIATES",
    ]


@pytest.mark.asyncio
async def test_the_wayne_easement_is_not_counted_as_a_lienholder():
    result = await _trace(WAYNE)

    assert len(result["encumbrances"]) == 1
    assert [d.lien_type for d in result["lienholder_details"]] == ["Tax", "Mortgage"]


@pytest.mark.asyncio
async def test_the_real_attom_client_parses_a_sample_response():
    """If the sample drifts from what the client expects, this is where it
    shows, rather than as an empty panel on the demo page."""
    async with demo_client() as client:
        parcel = await attom.fetch_parcel_attom(client, "45 Lafayette Ave", "Haddonfield, NJ 08033")

    assert parcel is not None
    assert parcel.address
    assert parcel.source


@pytest.mark.asyncio
async def test_a_url_outside_the_sample_is_a_miss_not_a_silent_empty():
    """A typo in a sample key must fail loudly. Returning {} would render as
    'no liens found' and look like a real answer."""
    import httpx

    async with httpx.AsyncClient(transport=sample_transport()) as client:
        resp = await client.get("https://api.gateway.attomdata.com/propertyapi/v1.0.0/nope")

    assert resp.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("address", SAMPLE_ADDRESSES)
async def test_every_sample_address_traces_end_to_end(address):
    """The graph runs for real against the sample: fan-out, fan-in, and the
    conditional branch. Synthesis is injected because it needs a key."""
    async def no_synthesis(state):
        return {}

    async with demo_client() as client:
        graph = build_graph(client, synthesize=no_synthesis)
        result = await graph.ainvoke({
            "raw_address": address, "parcel_id": None, "state": None, "city": None,
            "parcel": None, "ownership_history": [], "liens": [], "encumbrances": [],
            "zoning": None, "tax_status": None, "flood_zone": None,
            "lienholder_details": [], "tax_claim_detail": None, "report": None, "error": None,
        })

    assert result.get("error") is None, result.get("error")
    assert result["parcel"] is not None, "parcel lookup produced nothing"
    assert result["flood_zone"] is not None, "FEMA was called with real coordinates"


@pytest.mark.asyncio
async def test_a_sample_trace_reaches_the_drill_down_branch():
    """The conditional edge after fan-in is the most interesting thing the graph
    does. A sample where no address has liens would never exercise it."""
    async def no_synthesis(state):
        return {}

    hits = []
    async with demo_client() as client:
        graph = build_graph(client, synthesize=no_synthesis)
        for address in SAMPLE_ADDRESSES:
            result = await graph.ainvoke({
                "raw_address": address, "parcel_id": None, "state": None, "city": None,
                "parcel": None, "ownership_history": [], "liens": [], "encumbrances": [],
                "zoning": None, "tax_status": None, "flood_zone": None,
                "lienholder_details": [], "tax_claim_detail": None, "report": None,
                "error": None,
            })
            if result.get("lienholder_details") or result.get("tax_claim_detail"):
                hits.append(address)

    assert hits, "no sample address drills down, so the branch is never shown"


@pytest.mark.asyncio
async def test_the_prompt_is_built_from_the_traced_state():
    """What the demo shows in place of a synthesized report. It has to be the
    real prompt assembly, not a description of it."""
    from titletrace.nodes.synthesize_report import _build_prompt

    async def no_synthesis(state):
        return {}

    async with demo_client() as client:
        graph = build_graph(client, synthesize=no_synthesis)
        result = await graph.ainvoke({
            "raw_address": SAMPLE_ADDRESSES[0], "parcel_id": None, "state": None,
            "city": None, "parcel": None, "ownership_history": [], "liens": [],
            "encumbrances": [], "zoning": None, "tax_status": None, "flood_zone": None,
            "lienholder_details": [], "tax_claim_detail": None, "report": None, "error": None,
        })

    prompt = _build_prompt(result)
    assert "submit_report" in prompt
    assert SAMPLE_ADDRESSES[0].split()[0] in prompt


@pytest.mark.asyncio
async def test_a_philadelphia_address_outside_the_sample_returns_no_parcel():
    """The demo must not answer with a parcel nobody asked about.

    The OPA entries carried predicate=None, so they matched every request to
    their path regardless of the address queried. Asking the live demo for
    "1600 Market St" answered "1201 CHESTNUT ST" owned by CHESTNUT PARTNERS LP,
    with the tax and ownership entries agreeing, so a visitor typing their own
    address got a complete and confident trace of a different property.

    routes.demo_trace already replaces the error with "No sample data for X. This
    demo only covers ..." whenever the parcel comes back None. It simply
    never got the chance.
    """
    async def no_synthesis(state):
        return {}

    async with demo_client() as client:
        graph = build_graph(client, synthesize=no_synthesis)
        result = await graph.ainvoke({
            "raw_address": "1600 Market St, Philadelphia, PA 19103",
            "parcel_id": None, "state": None, "city": None, "parcel": None,
            "ownership_history": [], "liens": [], "encumbrances": [], "zoning": None,
            "tax_status": None, "flood_zone": None, "lienholder_details": [],
            "tax_claim_detail": None, "report": None, "error": None,
        })

    assert result.get("parcel") is None, (
        f"an address outside the sample resolved to {result.get('parcel')!r}, which is "
        "some other property's record"
    )
    # Nothing downstream should have invented content for it either.
    assert result.get("ownership_history") == []
    assert result.get("liens") == []


@pytest.mark.asyncio
async def test_a_point_outside_the_sample_reads_as_no_flood_zone():
    # FEMA answers a point outside every mapped zone with an empty feature
    # list, so the sample has to say the same thing rather than 404. A 404
    # would surface as a dead trace instead of "Zone X, no determination".
    async with demo_client() as client:
        assert await fetch_flood_zone(client, 40.0, -75.0) is None

import pytest
import respx
import httpx

from titletrace.clients.fema import fetch_flood_zone, _FEMA_BASE, _PANEL_BASE


@pytest.fixture
def client():
    return httpx.AsyncClient()


@pytest.mark.asyncio
async def test_fetch_flood_zone_high_risk(client):
    """Two layers, as the live service has them: 28 answers the zone, 3 answers
    the panel. This test used to put FIRM_PANEL and EFF_DATE in the layer 28
    payload, which that layer has never returned, so it passed while production
    reported a null panel on every lookup."""
    zone_payload = {"features": [{"attributes": {"FLD_ZONE": "AE", "ZONE_SUBTY": ""}}]}
    panel_payload = {"features": [{"attributes": {
        "FIRM_PAN": "42101C0277F", "EFF_DATE": 1380240000000,
    }}]}
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=httpx.Response(200, json=zone_payload))
        respx.get(_PANEL_BASE).mock(return_value=httpx.Response(200, json=panel_payload))
        result = await fetch_flood_zone(client, lat=39.95, lon=-75.16)

    assert result is not None
    assert result.zone_designation == "AE"
    assert "base flood elevation" in result.zone_description
    assert result.firm_panel == "42101C0277F"
    assert result.effective_date == "2013-09-27"
    assert result.source == "FEMA NFHL ArcGIS REST"


@pytest.mark.asyncio
async def test_fetch_flood_zone_minimal_risk(client):
    payload = {"features": [{"attributes": {"FLD_ZONE": "X", "ZONE_SUBTY": None}}]}
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=httpx.Response(200, json=payload))
        respx.get(_PANEL_BASE).mock(return_value=httpx.Response(200, json={"features": []}))
        result = await fetch_flood_zone(client, lat=40.02, lon=-75.18)

    assert result is not None
    assert result.zone_designation == "X"
    assert "Minimal" in result.zone_description
    assert result.firm_panel is None


@pytest.mark.asyncio
async def test_fetch_flood_zone_no_features_returns_none(client):
    payload = {"features": []}
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_flood_zone(client, lat=39.95, lon=-75.16)

    assert result is None


@pytest.mark.asyncio
async def test_fetch_flood_zone_with_subtype(client):
    payload = {
        "features": [
            {
                "attributes": {
                    "FLD_ZONE": "A",
                    "ZONE_SUBTY": "FLOODWAY",
                    "FIRM_PANEL": None,
                    "EFF_DATE": None,
                }
            }
        ]
    }
    with respx.mock:
        respx.get(_FEMA_BASE).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_flood_zone(client, lat=39.9, lon=-75.2)

    assert result is not None
    assert "A" in result.zone_designation


_CENTER_CITY_ZONE = {"FLD_ZONE": "X", "ZONE_SUBTY": "AREA OF MINIMAL FLOOD HAZARD", "DFIRM_ID": "420757"}
_DELAWARE_COUNTY_PANEL = {"FIRM_PAN": "42045C0150F", "EFF_DATE": 1258502400000, "DFIRM_ID": "42045C"}
_PHILADELPHIA_PANEL = {"FIRM_PAN": "4207570183G", "EFF_DATE": 1168992000000, "DFIRM_ID": "420757"}


async def _panel_for(client, panels):
    def layer(*rows):
        return httpx.Response(200, json={"features": [{"attributes": row} for row in rows]})

    with respx.mock:
        zones = respx.get(_FEMA_BASE).mock(return_value=layer(_CENTER_CITY_ZONE))
        sheets = respx.get(_PANEL_BASE).mock(return_value=layer(*panels))
        result = await fetch_flood_zone(client, lat=39.95043, lon=-75.16127)
    for call in (zones.calls.last, sheets.calls.last):
        assert "DFIRM_ID" in call.request.url.params["outFields"]
    return result.firm_panel


@pytest.mark.asyncio
async def test_the_panel_belongs_to_the_same_study_as_the_zone(client):
    """FEMA's own answer for Center City Philadelphia on 2026-12-26. Sheets from
    neighbouring counties overlap the point, and the first one back was Delaware
    County's."""
    panel = await _panel_for(client, [_DELAWARE_COUNTY_PANEL, _PHILADELPHIA_PANEL])

    assert panel == "4207570183G"


@pytest.mark.asyncio
async def test_a_neighbouring_county_panel_is_not_reported_as_this_one(client):
    assert await _panel_for(client, [_DELAWARE_COUNTY_PANEL]) is None


def test_an_unrecognised_zone_points_at_the_firm_panel():
    from titletrace.clients.fema import _zone_description

    # FEMA has designations this table does not carry. Inventing a description
    # for one would be a flood determination nobody made, so the fallback sends
    # the reader to the authoritative panel instead.
    assert _zone_description("ZZZ") == "See FEMA FIRM panel for full designation"


def test_an_esri_date_already_a_string_passes_through():
    from titletrace.clients.fema import _esri_date

    # ArcGIS returns EFF_DATE as epoch milliseconds from the live service and
    # as an ISO string from older test fixtures. Dividing a string by 1000
    # raises, and the nodes above catch httpx errors, not TypeError.
    assert _esri_date("2015-01-01") == "2015-01-01"
    assert _esri_date(None) is None
    assert _esri_date(1420070400000) == "2015-01-01"


@pytest.mark.parametrize("zone, expected", [
    ("AREA NOT INCLUDED", "Not mapped by FEMA, flood risk unknown"),
    ("OPEN WATER", "See FEMA FIRM panel for full designation"),
])
def test_a_zone_that_is_words_is_not_read_as_its_first_letter(zone, expected):
    from titletrace.clients.fema import _zone_description

    assert _zone_description(zone) == expected


@pytest.mark.parametrize("zone", ["A", "A99", "AE", "AH", "AO", "AR", "V", "VE"])
def test_every_high_risk_zone_says_so(zone):
    from titletrace.clients.fema import _zone_description

    assert _zone_description(zone).startswith("High risk")

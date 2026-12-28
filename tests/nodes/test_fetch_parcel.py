import httpx
import pytest
import respx

from titletrace.clients.attom import _ATTOM_BASE
from titletrace.clients.opa import _SQL
from titletrace.nodes.fetch_parcel import fetch_parcel

PARCEL_DETAIL_URL = f"{_ATTOM_BASE}/property/detail"


@pytest.fixture(autouse=True)
def set_attom_key(monkeypatch):
    monkeypatch.setenv("ATTOM_API_KEY", "test-key")


@pytest.fixture
def client():
    return httpx.AsyncClient()


def _state(address: str) -> dict:
    return {
        "raw_address": address,
        "parcel_id": None,
        "state": "NJ",
        "city": "Trenton",
        "parcel": None,
        "ownership_history": [],
        "liens": [],
        "encumbrances": [],
        "zoning": None,
        "tax_status": None,
        "flood_zone": None,
        "lienholder_details": [],
        "tax_claim_detail": None,
        "report": None,
        "error": None,
    }


@pytest.mark.asyncio
async def test_fetch_parcel_success(client):
    payload = {
        "property": [
            {
                "identifier": {"apn": "NJ-001-ABC"},
                "address": {
                    "line1": "100 Broad St",
                    "city": "Trenton",
                    "countrySubd": "NJ",
                    "postal1": "08608",
                },
                "lot": {},
                "summary": {},
                "owner": {"owner1": {"fullName": "JOHNSON ALICE"}},
            }
        ]
    }
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert result["parcel_id"] == "NJ-001-ABC"
    assert result["parcel"].source == "ATTOM"


@pytest.mark.asyncio
async def test_empty_property_is_not_found(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        result = await fetch_parcel(_state("0 Nowhere Rd, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" in result["error"]


@pytest.mark.asyncio
async def test_attom_401_is_config_error_not_not_found(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(401, json={}))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" not in result["error"]
    assert "misconfigured" in result["error"]
    assert "ATTOM_API_KEY" in result["error"]


@pytest.mark.asyncio
async def test_attom_403_is_config_error(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(403, json={}))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" not in result["error"]
    assert "403" in result["error"]


@pytest.mark.asyncio
async def test_attom_500_is_upstream_error(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(500, json={}))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" not in result["error"]
    assert "upstream" in result["error"]


@pytest.mark.asyncio
async def test_attom_429_is_a_limit_not_a_bad_address(client, monkeypatch):
    """The free tier stops at 200 calls a month. This told people to check an
    address there was nothing wrong with."""
    async def no_wait(_):
        pass

    monkeypatch.setattr("titletrace.clients._base.asyncio.sleep", no_wait)
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(429, json={}))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" not in result["error"]
    assert "request limit" in result["error"]


@pytest.mark.asyncio
async def test_attom_404_still_reads_as_not_found(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(404, json={}))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" in result["error"]


@pytest.mark.asyncio
async def test_attom_network_error_is_upstream_error(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(side_effect=httpx.ConnectError("boom"))
        result = await fetch_parcel(_state("100 Broad St, Trenton, NJ 08608"), client)

    assert "parcel" not in result
    assert "Parcel not found" not in result["error"]
    assert "network or upstream" in result["error"]


@pytest.mark.asyncio
async def test_fetch_parcel_short_circuits_after_a_parse_failure():
    import httpx
    import respx

    from titletrace.clients.attom import _ATTOM_BASE
    from titletrace.nodes.fetch_parcel import fetch_parcel

    # parse_address writes an error for an address it cannot read or a state
    # outside PA/NJ. Looking that up anyway spends an ATTOM call to be told
    # what the regex already knew.
    state = {"raw_address": "nonsense", "error": "Could not parse PA or NJ address"}

    async with httpx.AsyncClient() as client:
        with respx.mock:
            route = respx.get(url__startswith=_ATTOM_BASE).mock(
                return_value=httpx.Response(200, json={"property": []})
            )
            assert await fetch_parcel(state, client) == {}

    assert route.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("city,asks_philadelphia", [
    ("Philadelphia", True),
    ("South Philadelphia", True),
    ("New Philadelphia", False),
])
async def test_only_philadelphia_itself_is_looked_up_in_philadelphia(client, city, asks_philadelphia):
    """New Philadelphia is a borough in Schuylkill County. The city lookup takes a
    street and no town, so it could answer with a Philadelphia house."""
    state = _state(f"12 Kimber St, {city}, PA 17959") | {"state": "PA", "city": city}
    with respx.mock(assert_all_called=False) as vendors:
        opa = vendors.get(_SQL).mock(return_value=httpx.Response(200, json={"rows": []}))
        vendors.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        await fetch_parcel(state, client)

    assert opa.called is asks_philadelphia


@pytest.mark.asyncio
@pytest.mark.parametrize("address, line1, line2", [
    ("500 Main St, Apt 2, Philadelphia, PA 19103", "500 Main St Apt 2", "Philadelphia, PA 19103"),
    ("500 Main St, Rear, Unit B, Philadelphia PA 19103", "500 Main St Rear Unit B", "Philadelphia PA 19103"),
    ("500 Main St, Philadelphia, PA 19103", "500 Main St", "Philadelphia, PA 19103"),
])
async def test_a_unit_stays_with_the_street_and_not_the_city(client, address, line1, line2):
    state = _state(address) | {"state": "PA", "city": "Philadelphia"}
    with respx.mock:
        city = respx.get(_SQL).mock(return_value=httpx.Response(200, json={"rows": []}))
        attom = respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        await fetch_parcel(state, client)

    sent = attom.calls.last.request.url.params
    assert (sent["address1"], sent["address2"]) == (line1, line2)
    # the city keeps units out of its street column
    assert "'500 MAIN ST'" in city.calls.last.request.url.params["q"]

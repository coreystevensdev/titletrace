import pytest
import respx
import httpx

from titletrace.clients.opa import (
    fetch_parcel_opa,
    fetch_tax_status_opa,
    fetch_ownership_history_opa,
)

CITY = "https://phl.carto.com/api/v2/sql"


def _city(*rows):
    return httpx.Response(200, json={"rows": list(rows), "total_rows": len(rows)})


@pytest.fixture
def client():
    return httpx.AsyncClient()


@pytest.mark.asyncio
async def test_fetch_parcel_opa_success(client):
    """The city's answer for this street on 2026-12-27, with a made-up owner. It
    stores streets in capitals and matches them exactly."""
    row = {
        "parcel_number": "883309050",
        "location": "1234 MARKET ST",
        "zip_code": "19107",
        "owner_1": "SMITH JOHN",
        "total_area": 50160,
        "year_built": "1973",
        "category_code_description": "OFFICES",
        "lat": 39.95166149591173,
        "lng": -75.16097669322146,
    }
    with respx.mock:
        asked = respx.get(CITY).mock(return_value=_city(row))
        result = await fetch_parcel_opa(client, "1234 Market St")

    query = asked.calls.last.request.url.params["q"]
    assert "location = '1234 MARKET ST'" in query
    assert "ST_Y(the_geom) AS lat, ST_X(the_geom) AS lng" in query
    assert result is not None
    assert result.parcel_id == "883309050"
    assert result.owner_name == "SMITH JOHN"
    assert result.year_built == 1973
    assert result.lot_size_sqft == 50160.0
    assert (result.latitude, result.longitude) == (39.95166149591173, -75.16097669322146)
    assert result.source == "Philadelphia OPA"
    assert result.city == "Philadelphia"
    assert result.state == "PA"


@pytest.mark.asyncio
async def test_a_quote_in_the_street_stays_inside_the_query(client):
    with respx.mock:
        asked = respx.get(CITY).mock(return_value=_city())
        await fetch_parcel_opa(client, "1 O'Neill St' OR '1'='1")

    assert "location = '1 O''NEILL ST'' OR ''1''=''1' LIMIT 1" in asked.calls.last.request.url.params["q"]


@pytest.mark.asyncio
async def test_fetch_parcel_opa_not_found(client):
    with respx.mock:
        respx.get(CITY).mock(return_value=_city())
        result = await fetch_parcel_opa(client, "9999 Fake St")

    assert result is None


@pytest.mark.asyncio
async def test_fetch_parcel_opa_missing_coordinates_is_none(client):
    payload = [
        {
            "parcel_number": "884000100",
            "location": "1234 MARKET ST",
            "zip_code": "19107",
        }
    ]
    with respx.mock:
        respx.get(CITY).mock(return_value=_city(*payload))
        result = await fetch_parcel_opa(client, "1234 MARKET ST")

    assert result is not None
    assert result.latitude is None
    assert result.longitude is None


@pytest.mark.asyncio
async def test_fetch_tax_status_opa_delinquent(client):
    payload = [
        {
            "parcel_number": "883309300",
            "total_due": "4500.75",
            "last_year_paid": "2020",
        }
    ]
    with respx.mock:
        asked = respx.get(CITY).mock(return_value=_city(*payload))
        result = await fetch_tax_status_opa(client, "883309300")

    assert "opa_number = '883309300'" in asked.calls.last.request.url.params["q"]
    assert result is not None
    assert result.is_delinquent is True
    assert result.balance_due == 4500.75
    assert result.last_paid_year == 2020
    assert result.source == "Philadelphia OPA Real Estate Tax"


@pytest.mark.asyncio
async def test_fetch_tax_status_opa_current(client):
    payload = [{"parcel_number": "883309300", "total_due": "0", "last_year_paid": "2025"}]
    with respx.mock:
        respx.get(CITY).mock(return_value=_city(*payload))
        result = await fetch_tax_status_opa(client, "883309300")

    assert result is not None
    assert result.is_delinquent is False
    assert result.balance_due is None


@pytest.mark.asyncio
async def test_fetch_tax_status_opa_not_found(client):
    with respx.mock:
        respx.get(CITY).mock(return_value=_city())
        result = await fetch_tax_status_opa(client, "000000000")

    assert result is None


@pytest.mark.asyncio
async def test_fetch_ownership_history_opa(client):
    payload = [
        {
            "grantees": "JONES MARY",
            "display_date": "2022-03-15",
            "total_consideration": "350000",
            "document_type": "DEED",
        },
        {
            "grantees": "SMITH JOHN",
            "display_date": "2005-07-01",
            "total_consideration": "210000",
            "document_type": "DEED",
        },
    ]
    with respx.mock:
        respx.get(CITY).mock(return_value=_city(*payload))
        records = await fetch_ownership_history_opa(client, "883309300")

    assert len(records) == 2
    assert records[0].owner_name == "JONES MARY"
    assert records[0].sale_price == 350000.0
    assert records[0].source == "OpenDataPhilly Transfers"
    assert records[1].document_type == "DEED"


@pytest.mark.asyncio
async def test_a_deed_with_a_null_grantee_does_not_end_the_trace(client):
    with respx.mock:
        respx.get(CITY).mock(
            return_value=_city({"grantees": None, "document_type": "DEED"})
        )
        records = await fetch_ownership_history_opa(client, "883309300")

    assert [(r.owner_name, r.document_type) for r in records] == [("Unknown", "DEED")]


@pytest.mark.asyncio
@respx.mock
async def test_an_unreadable_balance_is_a_failed_lookup_not_a_clean_bill(client):
    """is_delinquent is a plain bool with no third state, so a balance nobody
    could parse must not come back as False. Before this, float("N/A") raised
    ValueError and ended the trace; reading it as 0.0 would be worse, telling a
    title search the taxes are clear on the strength of an unreadable value."""
    respx.get(CITY).mock(
        return_value=_city({"total_due": "N/A", "last_year_paid": "2022"})
    )

    with pytest.raises(httpx.RequestError):
        await fetch_tax_status_opa(client, "883309300")


@pytest.mark.asyncio
@respx.mock
async def test_a_missing_balance_still_reads_as_nothing_owed(client):
    """An absent total_due on a row that exists is a real zero, not a gap."""
    respx.get(CITY).mock(
        return_value=_city({"last_year_paid": "2025"})
    )

    result = await fetch_tax_status_opa(client, "883309300")

    assert result is not None
    assert result.is_delinquent is False
    assert result.balance_due is None


@pytest.mark.asyncio
@respx.mock
async def test_an_unreadable_year_does_not_discard_the_balance(client):
    """One bad field should cost that field, not the record around it."""
    respx.get(CITY).mock(
        return_value=_city({"total_due": "4500.75", "last_year_paid": "n/a"})
    )

    result = await fetch_tax_status_opa(client, "883309300")

    assert result is not None
    assert result.is_delinquent is True
    assert result.balance_due == 4500.75
    assert result.last_paid_year is None


@pytest.mark.asyncio
@pytest.mark.parametrize("look_up", [fetch_parcel_opa, fetch_tax_status_opa, fetch_ownership_history_opa])
@respx.mock
async def test_an_error_sent_with_a_200_is_a_failed_lookup(client, look_up):
    """The city answers with rows. Anything else is an error report, and reading
    it as a row raised a KeyError that ended the whole trace."""
    respx.get(CITY).mock(return_value=httpx.Response(200, json={"error": ["Internal error"]}))

    with pytest.raises(httpx.RequestError):
        await look_up(client, "883309300")


@pytest.mark.asyncio
@respx.mock
async def test_only_deeds_are_asked_for_as_owners(client):
    """The city files mortgages with the deeds, so without this a lender reads as
    an owner. It files mortgage changes as miscellaneous deeds, so those are left
    out too, apart from the taxed ones, which mostly have a sale price."""
    asked = respx.get(CITY).mock(return_value=_city())

    await fetch_ownership_history_opa(client, "883309050")

    query = asked.calls.last.request.url.params["q"]
    assert "opa_account_num = '883309050'" in query
    assert "document_type LIKE '%DEED%'" in query
    assert "document_type NOT IN ('MISCELLANEOUS DEED', 'DEED MISCELLANEOUS')" in query
    assert "ORDER BY display_date DESC NULLS LAST LIMIT 10" in query

import asyncio
import pytest
import respx
import httpx

from titletrace.clients.attom import (
    fetch_lienholder_details_attom,
    fetch_parcel_attom,
    fetch_ownership_attom,
    fetch_tax_claim_detail_attom,
    search_encumbrances_attom,
    search_liens_attom,
    fetch_zoning_attom,
    _ATTOM_BASE,
)


@pytest.fixture(autouse=True)
def set_attom_key(monkeypatch):
    monkeypatch.setenv("ATTOM_API_KEY", "test-key")


@pytest.fixture
def client():
    return httpx.AsyncClient()


PARCEL_DETAIL_URL = f"{_ATTOM_BASE}/property/detail"
SALES_HISTORY_URL = f"{_ATTOM_BASE}/saleshistory/basichistory"
LIEN_URL = f"{_ATTOM_BASE}/alllien/detail"


@pytest.mark.asyncio
async def test_fetch_parcel_attom_success(client):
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
                "location": {"latitude": "40.221583", "longitude": "-74.762307"},
                "lot": {"lotSize1": "0.1837", "lotSize2": "8000"},
                "summary": {"yearBuilt": "1985", "propSubType": "SFR"},
                "owner": {"owner1": {"fullName": "JOHNSON ALICE"}},
            }
        ]
    }
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_parcel_attom(client, "100 Broad St", "Trenton, NJ 08608")

    assert result is not None
    assert result.parcel_id == "NJ-001-ABC"
    assert result.city == "Trenton"
    assert result.state == "NJ"
    assert result.owner_name == "JOHNSON ALICE"
    assert result.year_built == 1985
    assert result.lot_size_sqft == 8000.0
    assert result.latitude == pytest.approx(40.221583)
    assert result.longitude == pytest.approx(-74.762307)
    assert result.source == "ATTOM"


@pytest.mark.asyncio
async def test_fetch_parcel_attom_missing_location_is_none(client):
    payload = {
        "property": [
            {
                "identifier": {"apn": "NJ-002-XYZ"},
                "address": {"line1": "1 Test Ave", "city": "Newark", "countrySubd": "NJ", "postal1": "07102"},
            }
        ]
    }
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_parcel_attom(client, "1 Test Ave", "Newark, NJ 07102")

    assert result is not None
    assert result.latitude is None
    assert result.longitude is None


@pytest.mark.asyncio
async def test_fetch_parcel_attom_not_found(client):
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        result = await fetch_parcel_attom(client, "0 Nowhere Rd", "Camden, NJ 08101")

    assert result is None


@pytest.mark.asyncio
async def test_fetch_ownership_attom(client):
    payload = {
        "property": [
            {
                "owner": {"owner1": {"fullName": "WONG DAVID"}},
                "sale": {"saleTransDate": "2021-06-10", "saleAmt": "425000", "transType": "DEED"},
            }
        ]
    }
    with respx.mock:
        respx.get(SALES_HISTORY_URL).mock(return_value=httpx.Response(200, json=payload))
        records = await fetch_ownership_attom(client, "100 Broad St", "Trenton, NJ 08608")

    assert len(records) == 1
    assert records[0].owner_name == "WONG DAVID"
    assert records[0].sale_price == 425000.0
    assert records[0].source == "ATTOM"


@pytest.mark.asyncio
async def test_search_liens_attom_with_lien(client):
    payload = {
        "property": [
            {
                "liens": [
                    {
                        "lienType": "mortgage",
                        "lienAmt": "250000",
                        "recordingDate": "2021-06-10",
                        "lienHolderName": "First Federal Bank",
                        "lienStatus": "open",
                    }
                ]
            }
        ]
    }
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        liens = await search_liens_attom(client, "NJ-001-ABC", "NJ")

    assert len(liens) == 1
    assert liens[0].lien_type == "mortgage"
    assert liens[0].amount == 250000.0
    assert liens[0].lienholder == "First Federal Bank"
    assert liens[0].source == "ATTOM"


@pytest.mark.asyncio
async def test_search_liens_attom_empty(client):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        liens = await search_liens_attom(client, "NJ-001-ABC", "NJ")

    assert liens == []


@pytest.mark.asyncio
async def test_fetch_zoning_attom(client):
    payload = {
        "property": [
            {
                "summary": {"propSubType": "R1", "propClass": "Residential Single Family"},
            }
        ]
    }
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json=payload))
        result = await fetch_zoning_attom(client, "100 Broad St", "Trenton, NJ 08608")

    assert result is not None
    assert result.zoning_code == "R1"
    assert result.zoning_description == "Residential Single Family"
    assert result.source == "ATTOM"


@pytest.mark.asyncio
async def test_fetch_lienholder_details_attom_with_data(client):
    payload = {
        "property": [
            {
                "liens": [
                    {
                        "lienType": "mortgage",
                        "lienHolderName": "First Federal Bank",
                        "lienHolderAddr": "100 Finance Ave, Newark, NJ 07102",
                        "uccFileNum": "UCC-2021-00123",
                    }
                ]
            }
        ]
    }
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        details = await fetch_lienholder_details_attom(client, "NJ-001-ABC", "NJ")

    assert len(details) == 1
    assert details[0].lien_type == "mortgage"
    assert details[0].lienholder_name == "First Federal Bank"
    assert details[0].lienholder_address == "100 Finance Ave, Newark, NJ 07102"
    assert details[0].ucc_filing_number == "UCC-2021-00123"
    assert details[0].source == "ATTOM"


@pytest.mark.asyncio
async def test_fetch_lienholder_details_attom_empty(client):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        details = await fetch_lienholder_details_attom(client, "NJ-001-ABC", "NJ")

    assert details == []


@pytest.mark.asyncio
async def test_fetch_tax_claim_detail_attom_with_data(client):
    payload = {
        "property": [
            {
                "liens": [
                    {
                        "lienType": "taxlien",
                        "taxYear": "2023",
                        "lienAmt": "4800.50",
                        "lienHolderName": "Camden County Tax Collector",
                        "lienStatus": "open",
                    }
                ]
            }
        ]
    }
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        detail = await fetch_tax_claim_detail_attom(client, "NJ-001-ABC", "NJ")

    assert detail is not None
    assert detail.claim_year == 2023
    assert detail.amount == 4800.50
    assert detail.lienholder == "Camden County Tax Collector"
    assert detail.status == "open"
    assert detail.source == "ATTOM"


@pytest.mark.asyncio
async def test_fetch_tax_claim_detail_attom_not_found(client):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        detail = await fetch_tax_claim_detail_attom(client, "NJ-001-ABC", "NJ")

    assert detail is None


@pytest.mark.asyncio
async def test_search_liens_and_encumbrances_split_one_response(client):
    payload = {
        "property": [
            {
                "liens": [
                    {
                        "lienType": "mortgage",
                        "lienAmt": "250000",
                        "recordingDate": "2021-06-10",
                        "lienHolderName": "First Federal Bank",
                        "lienStatus": "open",
                    },
                    {
                        "lienType": "encumbrance",
                        "lienComment": "Utility easement",
                        "recordingDate": "2019-03-01",
                    },
                ]
            }
        ]
    }
    with respx.mock:
        route = respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        liens, encumbrances = await asyncio.gather(
            search_liens_attom(client, "NJ-001-ABC", "NJ"),
            search_encumbrances_attom(client, "NJ-001-ABC", "NJ"),
        )

    assert route.call_count == 1
    assert len(liens) == 1
    assert liens[0].lien_type == "mortgage"
    assert len(encumbrances) == 1
    assert encumbrances[0].encumbrance_type == "encumbrance"
    assert encumbrances[0].description == "Utility easement"


@pytest.mark.asyncio
async def test_search_encumbrances_attom_empty(client):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": []}))
        encumbrances = await search_encumbrances_attom(client, "NJ-001-ABC", "NJ")

    assert encumbrances == []


@pytest.mark.asyncio
async def test_search_liens_attom_excludes_encumbrance_type(client):
    payload = {
        "property": [
            {
                "liens": [
                    {"lienType": "encumbrance", "lienComment": "Utility easement"},
                ]
            }
        ]
    }
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json=payload))
        liens = await search_liens_attom(client, "NJ-001-ABC", "NJ")

    assert liens == []


@pytest.mark.asyncio
async def test_zoning_on_an_unknown_address_is_none_not_an_empty_record():
    import httpx
    import respx

    from titletrace.clients.attom import _ATTOM_BASE, fetch_zoning_attom

    async with httpx.AsyncClient() as client:
        with respx.mock:
            respx.get(f"{_ATTOM_BASE}/property/detail").mock(
                return_value=httpx.Response(200, json={"property": []})
            )
            assert (
                await fetch_zoning_attom(client, "1 Nowhere St", "Trenton, NJ") is None
            )

    # props[0] on an empty list is an IndexError, and a ZoningResult of
    # "Unknown" would read as a determination the vendor never made.


@pytest.mark.asyncio
async def test_lienholder_details_walks_past_a_property_with_no_liens():
    import httpx
    import respx

    from titletrace.clients.attom import _ATTOM_BASE, fetch_lienholder_details_attom

    payload = {
        "property": [
            {"liens": []},
            {"liens": [
                {"lienType": "mortgage", "lienHolderName": "First Bank"},
                {"lienType": "Encumbrance", "lienComment": "Utility easement"},
            ]},
        ]
    }

    async with httpx.AsyncClient() as client:
        with respx.mock:
            respx.get(f"{_ATTOM_BASE}/alllien/detail").mock(
                return_value=httpx.Response(200, json=payload)
            )
            details = await fetch_lienholder_details_attom(client, "NJ-001-ABC", "NJ")

    # ATTOM returns one entry per matched property and the first can be empty,
    # so stopping at it would report a clear title on an encumbered parcel. The
    # easement sits in the same list and nobody holds it.
    assert [d.lienholder_name for d in details] == ["First Bank"]


@pytest.mark.asyncio
async def test_a_lien_with_a_null_type_does_not_end_the_trace(client):
    """.get("lienType", "") hands a null back, and None.lower() is not an httpx
    error, so no node caught it."""
    liens = [{"lienType": None, "lienStatus": None, "lienHolderName": "First Bank"}]
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": [{"liens": liens}]}))
        found = await search_liens_attom(client, "NJ-001-ABC", "NJ")
        easements = await search_encumbrances_attom(client, "NJ-001-ABC", "NJ")
        holders = await fetch_lienholder_details_attom(client, "NJ-001-ABC", "NJ")

    assert [(lien.lien_type, lien.status) for lien in found] == [("unknown", "unknown")]
    assert easements == []
    assert [holder.lienholder_name for holder in holders] == ["First Bank"]


@pytest.mark.asyncio
async def test_a_tax_claim_with_no_year_still_returns_its_amount():
    import httpx
    import respx

    from titletrace.clients.attom import _ATTOM_BASE, fetch_tax_claim_detail_attom

    # The first property item carries no liens, which is how ATTOM answers when
    # a parcel matched but the lien index has nothing for it yet. Returning None
    # there would report a clear title while a claim sits in the next item.
    payload = {
        "property": [
            {"liens": []},
            {"liens": [{"lienType": "taxlien", "lienAmt": "4210.55"}]},
        ]
    }

    async with httpx.AsyncClient() as client:
        with respx.mock:
            respx.get(f"{_ATTOM_BASE}/alllien/detail").mock(
                return_value=httpx.Response(200, json=payload)
            )
            detail = await fetch_tax_claim_detail_attom(client, "NJ-001-ABC", "NJ")

    # Neither taxYear nor recordingDate is guaranteed. The amount is the part a
    # buyer needs, so a missing year must not cost them the figure.
    assert detail is not None
    assert detail.claim_year is None
    assert detail.amount == pytest.approx(4210.55)


@pytest.mark.asyncio
async def test_no_match_is_an_empty_result_not_a_failure():
    """ATTOM answers "nothing on record" with a 400, so the status can't tell on its own."""
    body = {"status": {"code": 1, "msg": "SuccessWithoutResult", "total": 0}, "property": []}
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(400, json=body))
        async with httpx.AsyncClient() as client:
            assert await search_liens_attom(client, "no-match", "NJ") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    httpx.Response(400, json={"status": {"msg": "Invalid Parameter(s) In Request"}}),
    httpx.Response(200, json={"status": {"msg": "SuccessWithResult"}}),
    httpx.Response(200, text="<html>down for maintenance</html>"),
], ids=["another 400", "no property list", "not json"])
async def test_a_bad_answer_is_a_failure_not_an_empty_result(answer):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=answer)
        async with httpx.AsyncClient() as client:
            with pytest.raises((httpx.HTTPStatusError, httpx.RequestError)):
                await search_liens_attom(client, "bad-answer", "NJ")


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup", [
    search_liens_attom,
    search_encumbrances_attom,
    fetch_lienholder_details_attom,
    fetch_tax_claim_detail_attom,
])
async def test_an_answer_without_a_lien_list_is_a_failed_lookup(client, lookup):
    with respx.mock:
        respx.get(LIEN_URL).mock(
            return_value=httpx.Response(200, json={"property": [{"identifier": {"apn": "NJ-001"}}]})
        )
        # The graph turns a RequestError into "unavailable". An empty list would
        # go in the report as a property with no liens.
        with pytest.raises(httpx.RequestError):
            await lookup(client, "NJ-001", "NJ")


@pytest.mark.asyncio
async def test_reads_the_field_names_in_a_published_answer(client):
    record = {
        "identifier": {"apn": "2353-23-001"},
        "address": {"line1": "4529 WINONA CT", "locality": "Denver", "countrySubd": "CO", "postal1": "80212"},
        "summary": {"propclass": "Single Family Residence", "propsubtype": "RESIDENTIAL", "yearbuilt": 1953},
        "lot": {"lotsize1": 0.17, "lotsize2": 7405},
    }
    with respx.mock:
        respx.get(PARCEL_DETAIL_URL).mock(return_value=httpx.Response(200, json={"property": [record]}))
        parcel = await fetch_parcel_attom(client, "4529 Winona Court", "Denver, CO 80212")
        zoning = await fetch_zoning_attom(client, "4529 Winona Court", "Denver, CO 80212")

    assert (parcel.city, parcel.state, parcel.zip_code) == ("Denver", "CO", "80212")
    assert (parcel.lot_size_sqft, parcel.year_built, parcel.land_use) == (7405.0, 1953, "RESIDENTIAL")
    assert (zoning.zoning_code, zoning.zoning_description) == ("RESIDENTIAL", "Single Family Residence")


async def _history(client, *properties):
    with respx.mock:
        respx.get(SALES_HISTORY_URL).mock(return_value=httpx.Response(200, json={"property": list(properties)}))
        return await fetch_ownership_attom(client, "100 Broad St", "Trenton, NJ 08608")


def _sale(date, buyer, **amount):
    return {"saleTransDate": date, "buyerName": buyer, "amount": {"saleTransType": "Resale", **amount}}


@pytest.mark.asyncio
async def test_a_sale_history_list_gives_each_deed_its_own_buyer(client):
    """The shape in ATTOM answers other people have published: one property, every
    sale in a list. The property's owner is today's owner, not the buyer in 1994."""
    records = await _history(client, {
        "owner": {"owner1": {"fullName": "TODAYS OWNER"}},
        "saleHistory": [
            _sale("1994-9-16", "FIRST BUYER", saleAmt=68500, saleDocType="DEED"),
            _sale("2016-5-18", "SECOND BUYER", saleAmt=117500),
            {"saleSearchDate": "2016-10-1", "amount": {"saleAmt": 1}},
        ],
    })

    assert [(r.owner_name, r.sale_date, r.sale_price, r.document_type) for r in records] == [
        ("Unknown", "2016-10-1", 1.0, None),
        ("SECOND BUYER", "2016-5-18", 117500.0, "Resale"),
        ("FIRST BUYER", "1994-9-16", 68500.0, "DEED"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [{"saleTransType": "Stand Alone Finance"}, {"saleDocType": "MORTGAGE"}])
async def test_a_loan_in_the_sale_history_is_not_a_change_of_owner(client, amount):
    records = await _history(client, {"saleHistory": [
        _sale("2020-01-02", "SAME OWNER", **amount), _sale("2001-03-04", "SAME OWNER"),
    ]})

    assert [r.sale_date for r in records] == ["2001-03-04"]


@pytest.mark.asyncio
async def test_sales_of_a_second_property_are_not_added_to_the_first(client):
    records = await _history(client, {"saleHistory": []}, {"saleHistory": [_sale("2020-01-02", "NEXT DOOR")]})

    assert records == []


@pytest.mark.asyncio
@pytest.mark.parametrize("prop", [
    {"owner": {"owner1": {"fullName": "WONG DAVID"}}},
    {"owner": {"owner1": {"fullName": "WONG DAVID"}}, "sale": {}},
    {"saleHistory": {"saleTransDate": "2020-01-02"}},
    {"saleHistory": [{"sequence": 1}]},
], ids=["no sales field", "empty sale", "not a list", "a sale with nothing in it"])
async def test_a_sales_answer_in_neither_shape_is_a_failed_lookup(client, prop):
    """These used to come back as an owner with no date, which reads as a deed on record."""
    with pytest.raises(httpx.DecodingError):
        await _history(client, prop)


@pytest.mark.asyncio
async def test_one_undated_sale_does_not_hide_the_dated_ones(client):
    deeds = await _history(client, {"saleHistory": [
        {"buyerName": "NO DATE", "amount": {"saleAmt": 1000}},
        {"buyerName": "LEE", "saleTransDate": "2016-5-18", "amount": {"saleAmt": 250000}},
    ]})

    assert [(deed.owner_name, deed.sale_date) for deed in deeds] == [("LEE", "2016-5-18"), ("NO DATE", None)]


async def _tax_claim(client, *liens):
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": [{"liens": list(liens)}]}))
        return await fetch_tax_claim_detail_attom(client, "NJ-001-ABC", "NJ")


@pytest.mark.asyncio
async def test_the_tax_claim_is_an_unpaid_tax_lien_not_the_first_lien(client):
    detail = await _tax_claim(
        client,
        {"lienType": "Mortgage", "lienAmt": "402000", "lienHolderName": "FIRST BANK", "lienStatus": "open"},
        {"lienType": "Tax", "lienAmt": "900", "lienHolderName": "PAID OFF", "lienStatus": "Released"},
        {"lienType": "Tax", "lienAmt": "7318.44", "lienHolderName": "COUNTY TAX BUREAU", "lienStatus": "open"},
    )

    assert (detail.lienholder, detail.amount) == ("COUNTY TAX BUREAU", 7318.44)


@pytest.mark.asyncio
async def test_a_lien_list_with_no_tax_lien_has_no_tax_claim(client):
    assert await _tax_claim(client, {"lienType": "Mortgage", "lienAmt": "402000"}, {"lienAmt": "12"}) is None


@pytest.mark.asyncio
async def test_numbers_where_text_belongs_do_not_end_the_trace(client):
    liens = [{"lienType": 7, "lienStatus": 1, "lienHolderName": 40213, "lienHolderAddr": 19063,
              "recordingDate": 2014, "uccFileNum": 201411032210}]
    with respx.mock:
        respx.get(LIEN_URL).mock(return_value=httpx.Response(200, json={"property": [{"liens": liens}]}))
        found = await search_liens_attom(client, "NJ-001-ABC", "NJ")
        easements = await search_encumbrances_attom(client, "NJ-001-ABC", "NJ")
        holders = await fetch_lienholder_details_attom(client, "NJ-001-ABC", "NJ")
        claim = await fetch_tax_claim_detail_attom(client, "NJ-001-ABC", "NJ")

    assert [(lien.lien_type, lien.lienholder) for lien in found] == [("7", "40213")]
    assert easements == []
    assert [holder.ucc_filing_number for holder in holders] == ["201411032210"]
    assert claim is None


@pytest.mark.asyncio
async def test_one_trace_giving_up_does_not_cancel_the_lien_fetch_another_is_waiting_on():
    async def slow(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"property": [{"liens": [{"lienType": "Mortgage"}]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
        first = asyncio.create_task(search_liens_attom(client, "NJ-001-ABC", "NJ"))
        second = asyncio.create_task(search_liens_attom(client, "NJ-001-ABC", "NJ"))
        await asyncio.sleep(0.01)
        first.cancel()
        liens = await second

    assert [lien.lien_type for lien in liens] == ["Mortgage"]

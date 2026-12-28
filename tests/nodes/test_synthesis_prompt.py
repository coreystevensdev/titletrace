from titletrace.nodes.synthesize_report import _build_prompt
from titletrace.state import LienResult, ParcelResult, TaxStatus


def _prompt(**found):
    return _build_prompt({"raw_address": "45 Lafayette Ave, Haddonfield, NJ 08033", **found})


def test_a_tax_debt_with_no_amount_is_not_priced_at_none():
    prompt = _prompt(tax_status=TaxStatus(is_delinquent=True, source="ATTOM"))

    assert "Tax status: delinquent, amount unknown" in prompt
    assert "None" not in prompt


def test_a_tax_debt_keeps_its_amount():
    prompt = _prompt(tax_status=TaxStatus(is_delinquent=True, balance_due=4200.5, source="ATTOM"))

    assert "Tax status: delinquent, $4200.5" in prompt


def test_a_lien_paid_down_to_zero_is_not_an_unknown_amount():
    lien = dict(lien_type="mortgage", status="released", source="ATTOM")
    prompt = _prompt(liens=[LienResult(amount=0.0, **lien), LienResult(**lien)])

    assert "mortgage: $0.0, status=released" in prompt
    assert "mortgage: amount unknown, status=released" in prompt


def test_an_owner_nobody_named_is_unknown_not_none():
    parcel = ParcelResult(parcel_id="1", address="45 Lafayette Ave", city="Haddonfield", state="NJ",
                          zip_code="08033", source="ATTOM")

    assert "Current owner (from parcel lookup): unknown" in _prompt(parcel=parcel)

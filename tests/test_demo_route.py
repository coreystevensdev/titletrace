"""The demo endpoint picks its data source and says which one it used.

Live when the vendor keys are configured and the budget holds, sample data
otherwise. The mode has to reach the response, because the sample puts made-up
owners and debts on street addresses.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from titletrace.demo import SAMPLE_ADDRESSES


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ATTOM_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from titletrace.api.main import app

    with TestClient(app) as c:
        yield c


def test_without_keys_the_demo_still_answers(client):
    resp = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[0]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "sample"
    assert body["parcel"]["parcel_id"]


@pytest.mark.parametrize("address", SAMPLE_ADDRESSES)
def test_sample_data_says_it_is_made_up(client, address):
    """It used to be called recorded, which reads as a real record saved from a
    real lookup. The payloads were typed by hand."""
    body = client.post("/api/demo/trace", json={"address": address}).json()

    assert body["mode"] == "sample"
    assert "made up" in body["mode_reason"]
    assert "No ATTOM key" in body["mode_reason"]
    assert "record" not in body["mode_reason"].lower()


def test_an_address_outside_the_sample_says_so_rather_than_half_answering(client):
    body = client.post("/api/demo/trace",
                       json={"address": "1 Nowhere Ln, Scranton, PA 18503"}).json()

    assert body["mode"] == "sample"
    assert body["error"].startswith("No sample data for '1 Nowhere Ln, Scranton, PA 18503'.")
    assert SAMPLE_ADDRESSES[0] in body["error"]
    # nothing is on the page for the made-up notice to be about
    assert body["mode_reason"] == "No ATTOM key is configured, so live lookups are off."


def test_the_demo_returns_the_prompt_the_model_would_receive(client):
    """What stands in for a synthesized report when there is no key. It is the
    real assembly, so it is worth showing rather than describing."""
    body = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[2]}).json()

    assert "submit_report" in body["prompt"]
    assert "812 Morris" in body["prompt"]


def test_the_demo_exposes_what_is_left_in_the_budget(client):
    """So the page can show it. A cost cap nobody can see is a cost cap nobody
    trusts."""
    body = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[0]}).json()

    assert "budget" in body
    assert body["budget"]["monthly_budget_usd"] > 0
    assert body["budget"]["monthly_spend_usd"] >= 0


def test_a_failed_lien_lookup_is_not_shown_as_a_clean_record(client, monkeypatch):
    async def down(*_):
        raise httpx.ConnectError("vendor down")

    monkeypatch.setattr("titletrace.graph.search_liens_attom", down)
    address = next(a for a in SAMPLE_ADDRESSES if "Philadelphia" not in a)
    body = client.post("/api/demo/trace", json={"address": address}).json()

    assert body["failed_lookups"] == ["liens", "tax status"]
    assert body["tax_status"] is None
    assert "Liens found: unavailable, the lookup failed" in body["prompt"]
    assert "Tax status: unavailable" in body["prompt"]

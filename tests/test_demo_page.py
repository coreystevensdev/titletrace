"""The page at the root.

Anything the page reads out of the trace response has to keep existing, so
these pin the contract between the two rather than just asserting a 200.
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ATTOM_API_KEY", raising=False)
    from titletrace.api.main import app

    with TestClient(app) as c:
        yield c


def test_the_root_serves_the_page(client):
    resp = client.get("/")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "<!doctype html>" in resp.text.lower()

    image = re.search(
        r'<meta property="og:image" content="https://titletrace\.coreystevens\.dev(/[^"]+)">', resp.text
    )
    assert image, "a shared link has no picture without an absolute og:image"
    preview = client.get(image.group(1))
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    # Width and height sit at fixed offsets in a PNG's first chunk.
    assert struct.unpack(">II", preview.content[16:24]) == (1200, 630)


def test_the_page_posts_to_the_route_that_exists(client):
    body = client.get("/").text

    assert "/api/demo/trace" in body


def test_every_field_the_page_reads_is_in_the_response(client):
    """A rename on either side would empty a panel with nothing failing."""
    from titletrace.demo import SAMPLE_ADDRESSES

    page = client.get("/").text
    data = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[2]}).json()

    for key in ("mode", "mode_reason", "budget", "duration_ms", "parcel",
                "ownership_history", "liens", "encumbrances", "zoning",
                "tax_status", "flood_zone", "lienholder_details",
                "tax_claim_detail", "failed_lookups", "prompt", "report", "error"):
        assert key in data, f"response lost {key}, which the page reads"
        assert key in page, f"page stopped reading {key}"

    for key in ("parcel_id", "owner_name", "year_built", "lot_size_sqft", "source"):
        assert key in data["parcel"], f"parcel lost {key}"
        assert key in page

    for key in ("zone_designation", "zone_description", "firm_panel", "effective_date"):
        assert key in data["flood_zone"], f"flood_zone lost {key}"
        assert key in page


def test_the_addresses_offered_are_the_ones_in_the_sample(client):
    """Offering an address the sample does not have is a button that fails."""
    from titletrace.demo import SAMPLE_ADDRESSES

    page = client.get("/").text
    offered = re.findall(r'data-a="([^"]+)"', page)

    assert offered, "no quick-pick addresses on the page"
    for address in offered:
        assert address in SAMPLE_ADDRESSES, f"{address!r} is offered but not in the sample"


def test_the_page_names_no_colour_the_token_set_does_not(client):
    """The palette is the product's signature. A hardcoded hex in markup is how
    it drifts back to a default."""
    page = client.get("/").text
    body = page.split("</style>", 1)[1] if "</style>" in page else page

    assert not re.search(r"#[0-9A-Fa-f]{6}\b", body), "a literal colour escaped into the markup"


def _shown_for(reply: dict) -> dict:
    """What a visitor sees when the trace answers with `reply`, by running the
    page's own script in Node."""
    done = subprocess.run(
        ["node", Path(__file__).with_name("page_script.js"), json.dumps(reply)],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")


@needs_node
def test_the_page_labels_the_sample_as_made_up(client):
    from titletrace.demo import SAMPLE_ADDRESSES

    shown = _shown_for(client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[0]}).json())

    assert shown["badge"] == "sample"
    assert "made up" in shown["why"]
    assert "CHESTNUT PARTNERS LP" in shown["trace"]
    assert shown["message"] is None


@needs_node
def test_a_paused_report_still_shows_what_the_lookups_found(client):
    """The message says the property data was still gathered. The page stopped at
    the message and showed none of it."""
    from titletrace.demo import SAMPLE_ADDRESSES

    reply = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[2]}).json()
    shown = _shown_for(reply | {"error": "Report generation is paused.", "prompt": None})

    assert shown["message"] == "Report generation is paused."
    assert "HOLLAND, BRIDGET T" in shown["trace"]


@needs_node
def test_the_report_reaches_the_page_as_text(client):
    """A live trace paid for a report and the page never showed it. The model wrote
    it from records strangers filed, so none of it may run as markup."""
    from titletrace.demo import SAMPLE_ADDRESSES
    from titletrace.state import TraceReport

    report = TraceReport(
        address=SAMPLE_ADDRESSES[2],
        lien_summary="A mortgage and a county tax claim.",
        findings=["<img src=x onerror=alert(1)> holds the mortgage."],
        data_gaps=["flood zone lookup failed"],
    )
    reply = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[2]}).json()
    trace = _shown_for(reply | {"mode": "live", "report": report.model_dump()})["trace"]

    assert "A mortgage and a county tax claim." in trace
    assert "&lt;img src=x onerror=alert(1)&gt; holds the mortgage." in trace
    assert "<img" not in trace
    assert "flood zone lookup failed" in trace
    assert "partial" in trace
    assert "What the model received" in trace


@needs_node
@pytest.mark.parametrize("change, shown", [
    ({}, "Office Building"),
    ({"zoning": None, "failed_lookups": ["property class"]}, "lookup failed"),
])
def test_the_property_class_is_not_called_zoning(client, change, shown):
    """ATTOM answers with the kind of building. Zoning is what the city lets you
    build there, and nothing here looks that up."""
    from titletrace.demo import SAMPLE_ADDRESSES

    reply = client.post("/api/demo/trace", json={"address": SAMPLE_ADDRESSES[0]}).json()
    trace = _shown_for(reply | change)["trace"]

    assert "Property class" in trace
    assert shown in trace
    assert "zoning" not in trace.lower()
    assert "zoning" not in client.get("/").text.split("<script>")[0].lower()


@needs_node
def test_an_address_with_no_parcel_shows_only_the_message(client):
    shown = _shown_for(client.post("/api/demo/trace", json={"address": "1 Nowhere Ln, Scranton, PA"}).json())

    assert shown["message"].startswith("No sample data for")
    assert shown["trace"] == ""


@needs_node
@pytest.mark.parametrize("mode, hint", [
    ("sample", "Live lookups are off right now, so only the three samples below will work."),
    ("live", "Live lookups are on, so you can try any Pennsylvania or New Jersey address."),
])
def test_the_box_says_which_addresses_will_work(client, mode, hint):
    reply = client.post("/api/demo/trace", json={"address": "1 Nowhere Ln, Scranton, PA 18503"}).json()

    assert _shown_for(reply | {"mode": mode})["hint"] == hint


def test_every_step_has_its_turn_in_the_reveal(client):
    page = client.get("/").text

    assert page.count(".trace.on .step:nth-child(") == page.count("out.push(step(")

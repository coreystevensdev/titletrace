
from titletrace.nodes.parse_address import parse_address


def _state(address: str) -> dict:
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
        "report": None,
        "error": None,
    }


def test_parse_philadelphia_address():
    result = parse_address(_state("1234 Market St, Philadelphia, PA 19107"))
    assert result["state"] == "PA"
    assert result["city"] == "Philadelphia"
    assert result["error"] is None


def test_parse_new_jersey_address():
    result = parse_address(_state("100 Broad St, Trenton, NJ 08608"))
    assert result["state"] == "NJ"
    assert result["city"] == "Trenton"
    assert result["error"] is None


def test_parse_case_insensitive_state():
    result = parse_address(_state("100 Main St, Lansdowne, pa 19050"))
    assert result["state"] == "PA"


def test_parse_invalid_address_returns_error():
    result = parse_address(_state("123 Fake Street, Nowhere"))
    assert result["error"] is not None
    assert "PA or NJ" in result["error"]


def test_parse_unsupported_state_returns_error():
    result = parse_address(_state("500 Fifth Ave, New York, NY 10110"))

    # The address is formatted fine; it is the coverage area that rejects it,
    # so the message names the state rather than complaining about the format.
    # eval/golden_dataset.json has wanted "not supported" for this case all
    # along and scored it wrong until the regex widened.
    assert "State 'NY' is not supported" in result["error"]
    assert "Could not parse" not in result["error"]


def test_parse_strips_whitespace():
    result = parse_address(_state("  1600 JFK Blvd, Philadelphia, PA 19103  "))
    assert result["state"] == "PA"
    assert result["error"] is None


def test_parse_nine_digit_zip():
    result = parse_address(_state("300 N 5th St, Philadelphia, PA 19106-2009"))
    assert result["state"] == "PA"
    assert result["error"] is None


def test_an_address_that_is_genuinely_unparseable_still_says_so():
    from titletrace.nodes.parse_address import parse_address

    # Widening the state group to any two letters must not swallow the format
    # error: a full state name is not two letters, and neither is a string
    # with no comma or zip at all.
    for raw in ("123 Main St, Philadelphia, Pennsylvania 19103", "nonsense"):
        result = parse_address({"raw_address": raw})
        assert "Could not parse PA or NJ address" in result["error"]
        assert "city" not in result


def test_coverage_is_defined_by_the_set_and_not_by_the_regex():
    from titletrace.nodes.parse_address import _STATE_RE, _SUPPORTED_STATES, parse_address

    # The regex admits any two-letter state now, so the set is the single place
    # that defines coverage. Adding a state is one entry here, not a second
    # edit to the pattern that could drift out of step with it.
    assert _STATE_RE.search(", Wilmington, DE 19801") is not None
    assert "DE" not in _SUPPORTED_STATES

    result = parse_address({"raw_address": "1 Rodney Sq, Wilmington, DE 19801"})
    assert "State 'DE' is not supported" in result["error"]


def test_a_supported_state_is_accepted_in_any_case():
    from titletrace.nodes.parse_address import parse_address

    for raw, expected in (
        ("100 Broad St, trenton, nj 08608", "NJ"),
        ("1600 JFK Blvd, Philadelphia, pa 19103", "PA"),
    ):
        result = parse_address({"raw_address": raw})
        assert result["error"] is None
        assert result["state"] == expected

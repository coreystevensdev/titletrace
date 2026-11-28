import pytest
import httpx

from titletrace.api import rate_limit


@pytest.fixture
def http_client():
    return httpx.AsyncClient()


@pytest.fixture(autouse=True)
def _clear_throttle():
    """The per-IP throttle is process state, and TestClient presents one address
    for every test, so without this the fifth request of the session starts
    getting 429s wherever it happens to land. Autouse because the test that
    trips it is never the test that looks like it is about rate limiting.
    """
    rate_limit.reset_for_tests()
    yield
    rate_limit.reset_for_tests()

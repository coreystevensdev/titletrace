"""as_float / as_int: the converters that keep a vendor typo from ending a trace."""

from __future__ import annotations

import pytest

from titletrace.clients._base import as_float, as_int


@pytest.mark.parametrize("value", [None, ""])
def test_absent_reads_as_none(value):
    assert as_float(value) is None
    assert as_int(value) is None


@pytest.mark.parametrize(
    "value,expected",
    [("1500.00", 1500.0), ("0", 0.0), (1500, 1500.0), (1500.5, 1500.5), ("-12.5", -12.5)],
)
def test_parses_the_numbers_vendors_actually_send(value, expected):
    assert as_float(value) == expected


@pytest.mark.parametrize("value", ["N/A", "n/a", "-", "unknown", "1,500.00", [], {}])
def test_unreadable_reads_as_none_rather_than_raising(value):
    """A bare float() raises ValueError here, which is not an httpx error, so it
    escapes the per-node handlers and takes the whole trace down."""
    assert as_float(value) is None
    assert as_int(value) is None


def test_as_int_truncates_a_float_string():
    assert as_int("1997.0") == 1997
    assert as_int("1997.9") == 1997


def test_zero_is_preserved_not_swallowed():
    """0.0 is falsy, so a converter that returns None for it would lose a real
    reading of zero."""
    assert as_float("0") == 0.0
    assert as_float(0) == 0.0
    assert as_int("0") == 0

"""phi_scan must not read computed floats as PHONE or VIN while real phones/VINs stay redacted."""
import pytest

from nexus_lite.phi import phi_scan

FLOATS = [
    "0.12345678901234567",
    "3.141592653589793238",
    "-12.000000000000000001",
    "x = 0.98765432109876543",
    "[0.1234567890123456, 0.12345678901234567]",
    "mean=2.718281828459045235 sd=1.41421356237309504880",
    "1.2345678901234567E+20",
    "0.123 456 7890",  # space-separated fraction groups
    "12.345.678.9012",
]


@pytest.mark.parametrize("text", FLOATS)
def test_floats_not_redacted_conservative(text):
    res = phi_scan(text, "conservative")
    assert res.count == 0, (text, res.text)
    assert res.text == text


@pytest.mark.parametrize("text", ["0.12345678901234567", "3.141592653589793238", "-12.000000000000000001"])
def test_floats_not_phone_or_vin_aggressive(text):
    # aggressive keeps its deliberate any-7+-digit rule (ID), but PHONE/VIN must not be the cause.
    kinds = set(phi_scan(text, "aggressive").kinds)
    assert not kinds & {"PHONE", "VIN"}, kinds


@pytest.mark.parametrize("text", [
    "call 215-555-0147 now",
    "call (215) 555-0147 now",
    "call 215.555.0147 now",
    "call 215 555 0147 now",
    "call +1 215-555-0147 now",
    "call 1-215-555-0147.",
    "tel: 215-555-0147, fax 215-555-0148",
])
@pytest.mark.parametrize("profile", ["conservative", "aggressive"])
def test_real_phones_redacted(text, profile):
    res = phi_scan(text, profile)
    assert "PHONE" in res.kinds, res.text
    assert "555" not in res.text


@pytest.mark.parametrize("text", [
    "VIN 1HGCM82633A004352 end",
    "vin=1HGCM82633A004352.",
    "(1HGCM82633A004352)",
    "WVWZZZ1JZXW000001",
])
@pytest.mark.parametrize("profile", ["aggressive"])  # VIN is an aggressive-only rule
def test_real_vins_redacted(text, profile):
    res = phi_scan(text, profile)
    assert "VIN" in res.kinds, res.text


def test_vin_not_inside_longer_run():
    assert "VIN" not in phi_scan("1HGCM82633A0043521", "aggressive").kinds  # 18 chars
    assert "VIN" not in phi_scan("X1HGCM82633A004352", "aggressive").kinds  # 18 chars

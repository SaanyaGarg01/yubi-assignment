"""Edge-case tests for negative yields, distressed bonds, century bonds, and bad inputs."""

from decimal import Decimal

import pytest

from pricing import price_from_yield, yield_from_price
from schema import parse_term_sheet_dict


def _make_bond(maturity: str = "2035-01-15", settle: str = "2025-01-15", rate: str = "0.06") -> dict:
    return {
        "instrument_id": f"EDGE-{maturity}",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": maturity,
        "settlement": {"settlement_date": settle},
        "coupon": {
            "type": "fixed",
            "rate": rate,
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "WEEKEND_ONLY"},
    }


def test_negative_yield_round_trip():
    ts = parse_term_sheet_dict(_make_bond())
    for y_str in ("-0.015", "-0.12"):
        y = Decimal(y_str)
        priced = price_from_yield(ts, y)
        assert priced.clean_price_exact > Decimal("100")
        solved = yield_from_price(ts, priced.clean_price_exact, is_clean=True)
        assert abs(solved.ytm_exact - y) < Decimal("1E-11")


def test_distressed_deep_discount_bond_convergence():
    ts = parse_term_sheet_dict(_make_bond())
    # Deeply distressed clean price of 15.0 -> ~80%+ yield
    solved = yield_from_price(ts, "15.0", is_clean=True)
    assert solved.ytm_exact > Decimal("0.40")
    re_priced = price_from_yield(ts, solved.ytm_exact)
    assert abs(re_priced.clean_price_exact - Decimal("15.0")) < Decimal("1E-10")


def test_100_year_bond_price_yield_round_trip():
    ts = parse_term_sheet_dict(_make_bond(maturity="2125-01-15", settle="2025-06-10", rate="0.065"))
    for y_str in ("0.02", "0.07", "0.25"):
        y = Decimal(y_str)
        priced = price_from_yield(ts, y)
        solved = yield_from_price(ts, priced.clean_price_exact, is_clean=True)
        assert abs(solved.ytm_exact - y) < Decimal("1E-11")


def test_strictly_decreasing_price_in_yield():
    ts = parse_term_sheet_dict(_make_bond(settle="2025-04-01"))
    yields = [Decimal("-0.03"), Decimal("0.0"), Decimal("0.04"), Decimal("0.08"), Decimal("0.20")]
    prices = [price_from_yield(ts, y).dirty_price_exact for y in yields]
    for i in range(1, len(prices)):
        assert prices[i] < prices[i - 1]


def test_invalid_price_or_matured_bond_raises():
    ts = parse_term_sheet_dict(_make_bond())
    with pytest.raises(ValueError, match="positive"):
        yield_from_price(ts, "0")
    with pytest.raises(ValueError, match="positive"):
        yield_from_price(ts, "-5")

    matured = parse_term_sheet_dict(_make_bond(maturity="2026-01-15", settle="2026-01-15"))
    with pytest.raises(ValueError, match="no remaining future cash flows"):
        yield_from_price(matured, "100")

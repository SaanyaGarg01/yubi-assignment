"""Unit tests for demand curve calibration, price elasticity, EBP clearing, and coupon solver."""

from decimal import Decimal

import pytest

from demand import (
    aggregate_cumulative_demand,
    build_order_book,
    calibrate_demand_curve,
    clear_issue,
    solve_coupon_for_issue_price,
)
from pricing import price_from_yield
from schema import parse_term_sheet_dict


def _ncd_template(settle: str = "2025-02-15", day_count: str = "ACT/365F") -> dict:
    return {
        "instrument_id": "YUBI-NCD-5Y",
        "issuer_type": "corporate",
        "currency": "INR",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": settle},
        "coupon": {
            "type": "fixed",
            "rate": "0.0800",
            "frequency": "semi_annual",
            "day_count": day_count,
        },
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    }


def _sample_ebp_yield_bids() -> list[dict]:
    # Realistic Indian EBP yield bids (in decimal rate) across 7.65% - 8.20%
    return [
        {"investor_id": "MF-A", "bid_yield": "0.0770", "quantity_crore": "75"},
        {"investor_id": "INS-B", "bid_yield": "0.0780", "quantity_crore": "125"},
        {"investor_id": "BANK-C", "bid_yield": "0.0790", "quantity_crore": "180"},
        {"investor_id": "PF-D", "bid_yield": "0.0795", "quantity_crore": "150"},
        {"investor_id": "MF-E", "bid_yield": "0.0805", "quantity_crore": "220"},
        {"investor_id": "BANK-F", "bid_yield": "0.0815", "quantity_crore": "150"},
        {"investor_id": "HNI-G", "bid_yield": "0.0825", "quantity_crore": "100"},
    ]


def test_order_book_cumulative_demand_is_monotone_in_price():
    ts = parse_term_sheet_dict(_ncd_template(settle="2025-01-15"))
    bids = build_order_book(ts, _sample_ebp_yield_bids())
    pts = aggregate_cumulative_demand(bids)
    assert len(pts) == 7
    for i in range(1, len(pts)):
        assert pts[i][0] > pts[i - 1][0]
        assert pts[i][1] < pts[i - 1][1]  # Higher price -> lower cumulative demand


def test_smooth_demand_elasticity_matches_finite_diff_and_maximises_proceeds():
    ts = parse_term_sheet_dict(_ncd_template(settle="2025-01-15"))
    bids = build_order_book(ts, _sample_ebp_yield_bids())
    curve = calibrate_demand_curve(bids)
    assert curve.r_squared > Decimal("0.97")

    # Point elasticity matches finite-difference (dQ/Q)/(dP/P)
    p_mid = curve.p0
    dp = Decimal("0.0001")
    q_mid = curve.demand_at(p_mid)
    q_up = curve.demand_at(p_mid + dp)
    q_dn = curve.demand_at(p_mid - dp)
    fd_elas = ((q_up - q_dn) / (Decimal("2") * dp)) * (p_mid / q_mid)
    assert abs(curve.price_elasticity_at(p_mid) - fd_elas) < Decimal("1E-5")

    # Regime transition: low price -> inelastic, high price -> elastic
    p_star = curve.revenue_maximising_price()
    assert curve.regime_at(p_star) == "unitary"
    assert abs(abs(curve.price_elasticity_at(p_star)) - Decimal("1")) < Decimal("1E-6")
    assert curve.regime_at(p_star - Decimal("2")) == "inelastic"
    assert curve.regime_at(p_star + Decimal("2")) == "elastic"

    # Proceeds strictly maximised at P*
    rev_star = (p_star / Decimal("100")) * curve.demand_at(p_star)
    rev_lo = ((p_star - Decimal("0.1")) / Decimal("100")) * curve.demand_at(p_star - Decimal("0.1"))
    rev_hi = ((p_star + Decimal("0.1")) / Decimal("100")) * curve.demand_at(p_star + Decimal("0.1"))
    assert rev_star > rev_lo and rev_star > rev_hi


def test_clear_issue_and_at_what_coupon_do_i_clear_rs_x_crore():
    # Mid-period settlement + ACT/365F so clearing coupon != clearing yield trivially
    ts = parse_term_sheet_dict(_ncd_template(settle="2025-02-15", day_count="ACT/365F"))
    bids = build_order_book(ts, _sample_ebp_yield_bids())

    # Target Rs 500 crore: 75 + 125 + 180 + 150 = 530 >= 500 -> clears at 7.95% yield
    res = clear_issue(ts, bids, target_crore="500", issue_price_pct="100")
    assert res.is_fully_subscribed is True
    assert res.total_book_crore == Decimal("1000")
    assert res.oversubscription_ratio == Decimal("2")
    assert res.discrete_clearing_yield == Decimal("0.0795")
    assert res.recommended_coupon_at_par is not None

    # Verify the recommended coupon actually prices at exact par (100.0) at clearing yield!
    ts_solved = ts.model_copy(
        update={"coupon": ts.coupon.model_copy(update={"rate": res.recommended_coupon_at_par})}
    )
    verify = price_from_yield(ts_solved, res.discrete_clearing_yield)
    assert abs(verify.clean_price_exact - Decimal("100")) < Decimal("1E-10")


def test_undersubscribed_book_and_price_bids():
    ts = parse_term_sheet_dict(_ncd_template(settle="2025-01-15"))
    price_bids = build_order_book(
        ts,
        [
            {"investor_id": "A", "bid_price_pct": "101.0", "quantity_crore": "100"},
            {"investor_id": "B", "bid_price_pct": "100.0", "quantity_crore": "150"},
            {"investor_id": "C", "bid_price_pct": "99.0", "quantity_crore": "200"},
        ],
    )
    res = clear_issue(ts, price_bids, target_crore="600")
    assert res.is_fully_subscribed is False
    assert res.discrete_clearing_price_pct is None
    assert res.total_book_crore == Decimal("450")


def test_solve_coupon_for_discount_issue_price():
    ts = parse_term_sheet_dict(_ncd_template(settle="2025-01-15", day_count="30E/360_ISDA"))
    c = solve_coupon_for_issue_price(ts, target_yield="0.0850", issue_price_pct="98.50")
    ts_c = ts.model_copy(update={"coupon": ts.coupon.model_copy(update={"rate": c})})
    check = price_from_yield(ts_c, "0.0850")
    assert abs(check.clean_price_exact - Decimal("98.50")) < Decimal("1E-11")
    with pytest.raises(ValueError, match="positive"):
        clear_issue(ts, build_order_book(ts, _sample_ebp_yield_bids()), "0")

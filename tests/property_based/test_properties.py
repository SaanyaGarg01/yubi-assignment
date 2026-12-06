"""Property-based tests (Hypothesis) verifying core mathematical and schedule invariants."""

from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json

from hypothesis import given, settings, strategies as st

from pricing import price_from_yield, yield_from_price
from risk import compute_risk_metrics
from schedule import generate_schedule
from schema import parse_term_sheet_dict

_DAY_COUNTS = ["30/360_US", "30E/360", "30E/360_ISDA", "ACT/360", "ACT/365F", "ACT/ACT_ISDA"]
_FREQS = ["annual", "semi_annual", "quarterly"]
_BDCS = ["following", "modified_following", "preceding"]


def _plain_bond_strategy():
    return st.fixed_dictionaries({
        "years": st.integers(min_value=2, max_value=25),
        "coupon_bps": st.integers(min_value=100, max_value=1400),
        "yield_bps": st.integers(min_value=-200, max_value=2000),
        "settle_offset_days": st.integers(min_value=0, max_value=360),
        "freq": st.sampled_from(_FREQS),
        "dc": st.sampled_from(_DAY_COUNTS),
        "bdc": st.sampled_from(_BDCS),
    })


def _build_ts(params: dict) -> tuple:
    issue = date(2024, 1, 15)
    maturity = date(2024 + params["years"], 1, 15)
    settle = issue + timedelta(days=params["settle_offset_days"])
    coupon_rate = Decimal(params["coupon_bps"]) / Decimal("10000")
    ts = parse_term_sheet_dict({
        "instrument_id": "HYP-BOND",
        "face_value": "1000",
        "issue_date": issue.isoformat(),
        "maturity_date": maturity.isoformat(),
        "settlement": {"settlement_date": settle.isoformat()},
        "coupon": {
            "type": "fixed",
            "rate": str(coupon_rate),
            "frequency": params["freq"],
            "day_count": params["dc"],
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": params["bdc"],
            "accrual_convention": "unadjusted",
        },
        "pricing_conventions": {
            "yield_compounding": "periodic",
            "rounding_profile": "INDIA_FIMMDA",
        },
    })
    ytm = Decimal(params["yield_bps"]) / Decimal("10000")
    return ts, ytm


@settings(max_examples=40, deadline=None)
@given(params=_plain_bond_strategy())
def test_property_round_trip_clean_dirty_sum_pv_and_determinism(params):
    ts, ytm = _build_ts(params)
    res = price_from_yield(ts, ytm)

    # 1. Sum of PV == dirty price & clean + accrued == dirty (within 28d ULP for exact, strictly exact after rounding)
    pv_sum = sum((r.pv_per_100 for r in res.cash_flows), Decimal("0"))
    assert abs(pv_sum - res.dirty_price_exact) < Decimal("1E-20")
    assert abs((res.clean_price_exact + res.accrued_exact) - res.dirty_price_exact) < Decimal("1E-24")
    assert res.clean_price_rounded + res.accrued_rounded == res.dirty_price_rounded

    # 2. Round-trip: yield(price(ytm)) == ytm
    solved = yield_from_price(ts, res.clean_price_exact, is_clean=True)
    assert abs(solved.ytm_exact - ytm) < Decimal("1E-10")

    # 3. Determinism: identical SHA-256 hash on re-execution
    h1 = hashlib.sha256(json.dumps(asdict(res), default=str, sort_keys=True).encode()).hexdigest()
    res2 = price_from_yield(ts, ytm)
    h2 = hashlib.sha256(json.dumps(asdict(res2), default=str, sort_keys=True).encode()).hexdigest()
    assert h1 == h2


@settings(max_examples=30, deadline=None)
@given(
    params=_plain_bond_strategy(),
    dy_bps=st.integers(min_value=5, max_value=300),
)
def test_property_strictly_decreasing_price_in_yield(params, dy_bps):
    ts, ytm = _build_ts(params)
    p_lo = price_from_yield(ts, ytm).dirty_price_exact
    p_hi = price_from_yield(ts, ytm + Decimal(dy_bps) / Decimal("10000")).dirty_price_exact
    assert p_hi < p_lo


@settings(max_examples=30, deadline=None)
@given(
    years=st.integers(min_value=2, max_value=20),
    rate_bps=st.integers(min_value=200, max_value=1200),
    freq=st.sampled_from(_FREQS),
    dc=st.sampled_from(["30/360_US", "30E/360", "30E/360_ISDA", "ACT/ACT_ICMA"]),
)
def test_property_par_on_coupon_date_and_zero_accrued(years, rate_bps, freq, dc):
    issue = date(2024, 1, 15)
    maturity = date(2024 + years, 1, 15)
    rate = Decimal(rate_bps) / Decimal("10000")
    ts = parse_term_sheet_dict({
        "instrument_id": "PAR-PROP",
        "face_value": "1000",
        "issue_date": issue.isoformat(),
        "maturity_date": maturity.isoformat(),
        "settlement": {"settlement_date": "2025-01-15"},  # Coupon anniversary
        "coupon": {"type": "fixed", "rate": str(rate), "frequency": freq, "day_count": dc},
        "schedule_conventions": {"calendar": "WEEKEND_ONLY", "accrual_convention": "unadjusted"},
    })
    res = price_from_yield(ts, rate)
    assert res.accrued_exact == Decimal("0")
    assert abs(res.clean_price_exact - Decimal("100")) < Decimal("1E-12")


@settings(max_examples=25, deadline=None)
@given(params=_plain_bond_strategy())
def test_property_schedule_monotone_business_days_and_risk_fd(params):
    ts, ytm = _build_ts(params)
    sched = generate_schedule(ts)

    for i, p in enumerate(sched.periods):
        assert p.accrual_start < p.accrual_end
        assert sched.calendar.is_business_day(p.payment_date)
        if i > 0:
            assert sched.periods[i - 1].payment_date < p.payment_date

    # Analytical duration & convexity vs central finite difference
    risk = compute_risk_metrics(ts, ytm=ytm, schedule=sched)
    dy = Decimal("0.0001")
    p0 = price_from_yield(ts, ytm, schedule=sched).dirty_price_exact
    p_up = price_from_yield(ts, ytm + dy, schedule=sched).dirty_price_exact
    p_dn = price_from_yield(ts, ytm - dy, schedule=sched).dirty_price_exact
    fd_dur = (p_dn - p_up) / (Decimal("2") * p0 * dy)
    fd_conv = (p_dn + p_up - Decimal("2") * p0) / (p0 * dy * dy)
    assert abs(risk.modified_duration - fd_dur) < Decimal("1E-4")
    assert abs(risk.convexity - fd_conv) < Decimal("1E-2")

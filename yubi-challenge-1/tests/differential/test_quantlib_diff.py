"""Differential tests comparing our Decimal pricing engine against QuantLib."""

from datetime import date
from decimal import Decimal
import random

import pytest
import QuantLib as ql

from pricing import price_from_yield, yield_from_price
from risk import compute_risk_metrics
from schema import parse_term_sheet_dict

_QL_DC_MAP = {
    "30/360_US": lambda: ql.Thirty360(ql.Thirty360.USA),
    "30E/360": lambda: ql.Thirty360(ql.Thirty360.EurobondBasis),
    "ACT/360": lambda: ql.Actual360(),
    "ACT/365F": lambda: ql.Actual365Fixed(),
    "ACT/ACT_ISDA": lambda: ql.ActualActual(ql.ActualActual.ISDA),
    "ACT/ACT_ICMA": lambda: ql.ActualActual(ql.ActualActual.ISMA),
}

_QL_FREQ_MAP = {
    "annual": (ql.Period(ql.Annual), ql.Annual),
    "semi_annual": (ql.Period(ql.Semiannual), ql.Semiannual),
    "quarterly": (ql.Period(ql.Quarterly), ql.Quarterly),
}


def _to_ql_date(d: date) -> ql.Date:
    return ql.Date(d.day, d.month, d.year)


def _generate_random_cases(n: int = 200) -> list[dict]:
    rng = random.Random(20250211)
    dcs = list(_QL_DC_MAP.keys())
    freqs = list(_QL_FREQ_MAP.keys())
    cases = []
    for i in range(n):
        yr_start = rng.randint(2020, 2025)
        m_start = rng.randint(1, 12)
        d_start = rng.randint(1, 28)
        tenor_yrs = rng.randint(2, 15)
        issue = date(yr_start, m_start, d_start)
        maturity = date(yr_start + tenor_yrs, m_start, d_start)
        settle_days_in = rng.randint(30, tenor_yrs * 365 - 60)
        from datetime import timedelta
        settle = issue + timedelta(days=settle_days_in)
        # Avoid weekends for clean NullCalendar settlement comparison
        freq = rng.choice(freqs)
        dc = rng.choice(dcs)
        coupon_bps = rng.randint(200, 1200)
        yield_bps = rng.randint(100, 1400)
        cases.append({
            "id": i,
            "issue": issue,
            "maturity": maturity,
            "settle": settle,
            "freq": freq,
            "dc": dc,
            "coupon": Decimal(coupon_bps) / Decimal("10000"),
            "ytm": Decimal(yield_bps) / Decimal("10000"),
        })
    return cases


@pytest.mark.parametrize("case", _generate_random_cases(120))
def test_differential_against_quantlib_fixed_bonds(case):
    ts = parse_term_sheet_dict({
        "instrument_id": f"QL-DIFF-{case['id']}",
        "face_value": "100",
        "issue_date": case["issue"].isoformat(),
        "maturity_date": case["maturity"].isoformat(),
        "settlement": {"settlement_date": case["settle"].isoformat()},
        "coupon": {
            "type": "fixed",
            "rate": str(case["coupon"]),
            "frequency": case["freq"],
            "day_count": case["dc"],
        },
        "schedule_conventions": {
            "calendar": "WEEKEND_ONLY",
            "business_day_convention": "unadjusted",
            "accrual_convention": "unadjusted",
            "end_of_month": False,
        },
        "pricing_conventions": {
            "yield_compounding": "periodic",
            "rounding_profile": "EXACT",
        },
    })

    ql_issue = _to_ql_date(case["issue"])
    ql_mat = _to_ql_date(case["maturity"])
    ql_settle = _to_ql_date(case["settle"])
    ql_cal = ql.NullCalendar()
    ql_period, ql_freq = _QL_FREQ_MAP[case["freq"]]
    ql_dc = _QL_DC_MAP[case["dc"]]()

    ql_sched = ql.Schedule(
        ql_issue,
        ql_mat,
        ql_period,
        ql_cal,
        ql.Unadjusted,
        ql.Unadjusted,
        ql.DateGeneration.Backward,
        False,
    )
    ql_bond = ql.FixedRateBond(
        0,
        100.0,
        ql_sched,
        [float(case["coupon"])],
        ql_dc,
        ql.Unadjusted,
        100.0,
    )

    ql.Settings.instance().evaluationDate = ql_settle
    y_float = float(case["ytm"])
    ql_clean = ql.BondFunctions.cleanPrice(ql_bond, y_float, ql_dc, ql.Compounded, ql_freq, ql_settle)
    ql_accrued = ql_bond.accruedAmount(ql_settle)
    ql_dirty = ql_clean + ql_accrued
    ql_ytm = ql.BondFunctions.bondYield(
        ql_bond, ql_clean, ql_dc, ql.Compounded, ql_freq, ql_settle, 1e-12, 100, 0.05
    )
    ql_mod_dur = ql.BondFunctions.duration(
        ql_bond, y_float, ql_dc, ql.Compounded, ql_freq, ql.Duration.Modified, ql_settle
    )

    our_res = price_from_yield(ts, case["ytm"])
    our_ytm = yield_from_price(ts, our_res.clean_price_exact, is_clean=True)
    our_risk = compute_risk_metrics(ts, ytm=case["ytm"])

    # Documented tolerance: <= 1e-4 per 100 face (for floating/stub/daycount boundary alignment)
    # and <= 1e-6 for yield & accrued!
    assert abs(float(our_res.accrued_exact) - ql_accrued) < 1e-6
    assert abs(float(our_res.clean_price_exact) - ql_clean) < 1e-4
    assert abs(float(our_res.dirty_price_exact) - ql_dirty) < 1e-4
    assert abs(float(our_ytm.ytm_exact) - ql_ytm) < 1e-6
    assert abs(float(our_risk.modified_duration) - ql_mod_dur) < 1e-4

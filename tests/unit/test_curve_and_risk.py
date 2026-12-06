"""Unit tests for ZeroCurve bootstrapping, duration, convexity, DV01, KRD, Z-spread, and G-spread."""

from datetime import date
from decimal import Decimal

from curve import CurveInstrument, CurveInterpolation, bootstrap_zero_curve
from daycount import DayCountConvention
from pricing import price_from_yield
from risk import (
    compute_g_spread,
    compute_key_rate_durations,
    compute_risk_metrics,
    compute_spread_metrics,
    compute_z_spread,
)
from schema import parse_term_sheet_dict


def _sample_india_curve(interp: CurveInterpolation = CurveInterpolation.LOG_LINEAR_DF):
    ref = date(2025, 1, 15)
    instruments = [
        CurveInstrument(Decimal("0.25"), Decimal("0.0640"), "deposit"),
        CurveInstrument(Decimal("0.5"), Decimal("0.0655"), "deposit"),
        CurveInstrument(Decimal("1"), Decimal("0.0665"), "par_bond", frequency=2),
        CurveInstrument(Decimal("2"), Decimal("0.0672"), "par_bond", frequency=2),
        CurveInstrument(Decimal("3"), Decimal("0.0680"), "par_bond", frequency=2),
        CurveInstrument(Decimal("5"), Decimal("0.0695"), "par_bond", frequency=2),
        CurveInstrument(Decimal("7"), Decimal("0.0705"), "par_bond", frequency=2),
        CurveInstrument(Decimal("10"), Decimal("0.0715"), "par_bond", frequency=2),
        CurveInstrument(Decimal("15"), Decimal("0.0725"), "par_bond", frequency=2),
    ]
    return bootstrap_zero_curve(ref, instruments, interpolation=interp)


def _sample_corp_bond(settle: str = "2025-01-15", maturity: str = "2035-01-15") -> dict:
    return {
        "instrument_id": "CORP-AAA-10Y",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": maturity,
        "settlement": {"settlement_date": settle},
        "coupon": {
            "type": "fixed",
            "rate": "0.0815",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    }


def test_curve_bootstrap_reprices_par_instruments_exactly():
    for interp in (CurveInterpolation.LOG_LINEAR_DF, CurveInterpolation.LINEAR_ZERO):
        curve = _sample_india_curve(interp)
        for tenor, expected_par in [
            (Decimal("1"), Decimal("0.0665")),
            (Decimal("2"), Decimal("0.0672")),
            (Decimal("5"), Decimal("0.0695")),
            (Decimal("10"), Decimal("0.0715")),
            (Decimal("15"), Decimal("0.0725")),
        ]:
            implied = curve.par_yield(tenor, frequency=2)
            assert abs(implied - expected_par) < Decimal("1E-11")

        # Upward sloping curve -> positive forward rates
        fwd = curve.forward_rate(date(2027, 1, 15), date(2028, 1, 15))
        assert fwd > Decimal("0.065")


def test_floating_rate_bond_projects_forward_coupons_from_curve():
    curve = _sample_india_curve()
    frb = parse_term_sheet_dict({
        "instrument_id": "FRB-CURVE-PROJ",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": "2027-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {
            "type": "floating",
            "rate": "0",
            "frequency": "semi_annual",
            "day_count": "ACT/365F",
            "floating": {
                "index_name": "T_BILL_182D",
                "spread_bps": "100",
                "fixing_lag_days": 2,
                "current_fixing": "0.0655",
            },
        },
    })
    res = price_from_yield(frb, "0.076", curve=curve)
    assert len(res.cash_flows) == 4
    assert all(r.coupon_cf_per_100 > Decimal("0") for r in res.cash_flows)


def test_duration_convexity_dv01_match_bump_and_reprice():
    ts = parse_term_sheet_dict(_sample_corp_bond())
    y = Decimal("0.0815")
    risk = compute_risk_metrics(ts, ytm=y)

    dy = Decimal("0.0001")  # 1 bp
    p0 = price_from_yield(ts, y).dirty_price_exact
    p_up = price_from_yield(ts, y + dy).dirty_price_exact
    p_dn = price_from_yield(ts, y - dy).dirty_price_exact

    fd_mod_dur = (p_dn - p_up) / (Decimal("2") * p0 * dy)
    fd_conv = (p_dn + p_up - Decimal("2") * p0) / (p0 * dy * dy)
    fd_dv01 = (p_dn - p_up) / Decimal("2")

    assert abs(risk.modified_duration - fd_mod_dur) < Decimal("1E-5")
    assert abs(risk.convexity - fd_conv) < Decimal("1E-3")
    assert abs(risk.dv01_per_100 - fd_dv01) < Decimal("1E-5")
    assert abs(risk.pv01_cash - risk.dv01_per_100 * Decimal("10")) < Decimal("1E-8")


def test_zero_coupon_macaulay_duration_equals_maturity():
    zcb = parse_term_sheet_dict({
        "instrument_id": "ZCB-5Y",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "30E/360_ISDA"},
        "pricing_conventions": {"yield_compounding": "annual"},
    })
    risk = compute_risk_metrics(zcb, ytm="0.07")
    assert abs(risk.macaulay_duration - Decimal("5")) < Decimal("1E-12")


def test_z_spread_and_g_spread_against_bootstrapped_curve():
    curve = _sample_india_curve()

    # 1. Sovereign par 10Y bond (7.15% at 100) -> ~0 G-spread and ~0 Z-spread
    gsec = parse_term_sheet_dict({
        "instrument_id": "GSEC-10Y-PAR",
        "issue_date": "2025-01-15",
        "maturity_date": "2035-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {
            "type": "fixed",
            "rate": "0.0715",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    })
    g_sp_par, _ = compute_g_spread(gsec, "0.0715", curve, benchmark_tenor_years="10")
    z_sp_par = compute_z_spread(gsec, "100", curve, is_clean=True)
    assert abs(g_sp_par) < Decimal("1E-10")
    assert abs(z_sp_par) < Decimal("1E-4")

    # 2. Corporate 10Y bond priced at par with 8.15% coupon -> ~100 bps G-spread & Z-spread
    corp = parse_term_sheet_dict(_sample_corp_bond())
    sp = compute_spread_metrics(corp, "100", curve, is_clean=True)
    assert abs(sp.g_spread_bps - Decimal("100")) < Decimal("1.5")
    assert Decimal("90") < sp.z_spread_bps < Decimal("110")

    # Verify Z-spread prices the bond back to exact dirty 100
    krd_res = compute_key_rate_durations(corp, curve, z_spread=sp.z_spread)
    assert abs(krd_res.base_dirty_price - Decimal("100")) < Decimal("1E-10")


def test_key_rate_durations_sum_to_effective_duration():
    curve = _sample_india_curve()
    corp = parse_term_sheet_dict(_sample_corp_bond())
    res = compute_key_rate_durations(corp, curve, z_spread="0.01")

    # Fundamental KRD invariant: sum of tent KRDs == effective duration (within 1e-4)
    assert abs(res.sum_of_krds - res.effective_duration) < Decimal("1E-4")

    # 10Y bullet bond must have its dominant KRD at the 10Y pillar
    krd_dict = dict(res.key_rate_durations)
    max_tenor = max(krd_dict, key=lambda k: krd_dict[k])
    assert max_tenor == Decimal("10")
    assert krd_dict[Decimal("10")] > krd_dict[Decimal("2")]

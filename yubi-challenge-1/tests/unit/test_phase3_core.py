"""Phase 3 tests: Perpetuals, T-Bills, Cubic Spline/Nelson-Siegel curves, I-Spread, and Ho-Lee OAS."""

from datetime import date
from decimal import Decimal

from curve import (
    CurveInstrument,
    CurveInterpolation,
    ZeroCurve,
    bootstrap_zero_curve,
    compute_bootstrap_residuals,
    fit_nelson_siegel,
)
from pricing import price_from_yield, yield_from_price
from risk import compute_i_spread, compute_oas, compute_risk_metrics
from schema import parse_term_sheet_dict


def test_perpetual_bond_exact_closed_form_and_risk():
    perp = parse_term_sheet_dict({
        "instrument_id": "AT1-PERP-950",
        "issuer_type": "bank_at1",
        "currency": "INR",
        "face_value": "1000000",
        "issue_date": "2024-01-15",
        "maturity_date": None,
        "settlement": {"settlement_date": "2025-01-15"},  # Coupon anniversary
        "coupon": {
            "type": "perpetual",
            "rate": "0.0950",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "WEEKEND_ONLY"},
    })
    res = price_from_yield(perp, "0.0950")
    assert res.accrued_exact == Decimal("0")
    assert abs(res.clean_price_exact - Decimal("100")) < Decimal("1E-10")

    # Price at 8.00% yield -> 9.5 / 8.0 * 100 = 118.75
    res_prem = price_from_yield(perp, "0.0800")
    assert abs(res_prem.clean_price_exact - Decimal("118.75")) < Decimal("1E-10")

    # Round-trip YTM
    solved = yield_from_price(perp, "118.75", is_clean=True)
    assert abs(solved.ytm_exact - Decimal("0.0800")) < Decimal("1E-10")

    # Duration matches closed-form perpetuity: D_mod = 1/y = 1/0.08 = 12.5
    risk = compute_risk_metrics(perp, ytm="0.0800")
    assert abs(risk.modified_duration - Decimal("12.5")) < Decimal("1E-4")


def test_tbill_and_audit_columns():
    tbill = parse_term_sheet_dict({
        "instrument_id": "TBILL-182D",
        "issuer_type": "sovereign",
        "currency": "INR",
        "face_value": "100",
        "issue_date": "2025-01-15",
        "maturity_date": "2025-07-16",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "tbill", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
        "pricing_conventions": {"yield_compounding": "annual"},
    })
    res = price_from_yield(tbill, "0.0660")
    assert res.accrued_exact == Decimal("0")
    assert res.cash_flows[0].actual_accrual_days == 182
    assert res.cash_flows[0].discount_rate == Decimal("0.0660")
    solved = yield_from_price(tbill, res.clean_price_exact)
    assert abs(solved.ytm_exact - Decimal("0.0660")) < Decimal("1E-11")


def test_cubic_spline_linear_df_nelson_siegel_and_residuals():
    ref = date(2025, 2, 11)
    instruments = [
        CurveInstrument(Decimal("0.25"), Decimal("0.0640"), "deposit"),
        CurveInstrument(Decimal("0.5"), Decimal("0.0655"), "deposit"),
        CurveInstrument(Decimal("1"), Decimal("0.0665"), "par_bond", 2),
        CurveInstrument(Decimal("2"), Decimal("0.0672"), "par_bond", 2),
        CurveInstrument(Decimal("5"), Decimal("0.0695"), "par_bond", 2),
        CurveInstrument(Decimal("10"), Decimal("0.0715"), "par_bond", 2),
        CurveInstrument(Decimal("20"), Decimal("0.0728"), "par_bond", 2),
    ]
    for interp in (CurveInterpolation.CUBIC_SPLINE, CurveInterpolation.LINEAR_DF):
        c = bootstrap_zero_curve(ref, instruments, interpolation=interp)
        residuals = compute_bootstrap_residuals(c, instruments)
        assert max(abs(r["residual_bps"]) for r in residuals) < 1e-6
        assert c.period_forward_rate("2", "5") > Decimal("0.065")
        assert c.instantaneous_forward_rate("5") > Decimal("0.065")

    c_log = bootstrap_zero_curve(ref, instruments, interpolation=CurveInterpolation.LOG_LINEAR_DF)
    ns = fit_nelson_siegel(c_log.tenors, c_log.zero_rates)
    assert ns.rmse_bps < Decimal("5.0")
    ns_curve = ZeroCurve.from_nelson_siegel(ref, ns)
    assert abs(ns_curve.zero_rate("10") - c_log.zero_rate("10")) < Decimal("0.001")

    twisted = c_log.with_steepener_twist("-25", "50")
    assert twisted.zero_rate("2") < c_log.zero_rate("2")
    assert twisted.zero_rate("10") > c_log.zero_rate("10")


def test_i_spread_and_ho_lee_oas_callable_bond():
    ref = date(2025, 1, 15)
    instruments = [
        CurveInstrument(Decimal("0.5"), Decimal("0.0650"), "deposit"),
        CurveInstrument(Decimal("1"), Decimal("0.0660"), "par_bond", 2),
        CurveInstrument(Decimal("2"), Decimal("0.0670"), "par_bond", 2),
        CurveInstrument(Decimal("3"), Decimal("0.0680"), "par_bond", 2),
        CurveInstrument(Decimal("5"), Decimal("0.0695"), "par_bond", 2),
    ]
    curve = bootstrap_zero_curve(ref, instruments)

    bullet = parse_term_sheet_dict({
        "instrument_id": "BULLET-5Y",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "fixed", "rate": "0.0800", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
        "schedule_conventions": {"calendar": "WEEKEND_ONLY"},
    })
    i_sp, _ = compute_i_spread(bullet, "0.0800", curve, benchmark_tenor_years="5")
    assert abs(i_sp * Decimal("10000") - Decimal("105")) < Decimal("1")

    oas_bullet = compute_oas(bullet, "100.0", curve, volatility_bps="0", steps_per_year=4)
    assert abs(oas_bullet.oas_bps - oas_bullet.z_spread_bps) < Decimal("0.5")

    callable_bond = parse_term_sheet_dict({
        "instrument_id": "CALLABLE-5Y",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "fixed", "rate": "0.0850", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
        "schedule_conventions": {"calendar": "WEEKEND_ONLY"},
        "embedded_options": {
            "call_schedule": [
                {"date": "2027-01-15", "price_pct": "100.0"},
                {"date": "2028-01-15", "price_pct": "100.0"},
            ]
        },
    })
    oas_call = compute_oas(callable_bond, "101.0", curve, volatility_bps="100", steps_per_year=4)
    assert oas_call.oas_bps < oas_call.z_spread_bps
    assert oas_call.option_value_per_100 > Decimal("0")

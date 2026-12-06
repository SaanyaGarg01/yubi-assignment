"""Unit tests for single-bond Decimal pricing, accrued interest, YTM, YTW, and batch parity."""

from decimal import Decimal

import numpy as np

from batch import (
    FP_SCALE,
    batch_price_from_yield,
    batch_yield_from_price,
    fp_to_decimal,
    pack_term_sheets_to_batch,
)
from pricing import (
    compute_accrued_interest,
    format_explain_report,
    price_from_yield,
    yield_from_price,
    yield_to_worst,
)
from schema import parse_term_sheet_dict


def _sample_gsec(settle: str = "2024-02-14", ex_days: int = 0) -> dict:
    return {
        "instrument_id": "IN0020230085",
        "issuer_type": "sovereign",
        "currency": "INR",
        "face_value": "1000",
        "issue_date": "2023-08-14",
        "maturity_date": "2033-08-14",
        "settlement": {"settlement_date": settle},
        "coupon": {
            "type": "fixed",
            "rate": "0.0718",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": "modified_following",
            "accrual_convention": "unadjusted",
            "ex_coupon_days": ex_days,
        },
        "pricing_conventions": {
            "yield_compounding": "periodic",
            "rounding_profile": "INDIA_FIMMDA",
        },
    }


def test_par_pricing_when_coupon_equals_yield_on_coupon_date():
    ts = parse_term_sheet_dict(_sample_gsec(settle="2024-02-14"))
    res = price_from_yield(ts, "0.0718")
    assert res.accrued_exact == Decimal("0")
    assert res.clean_price_rounded == Decimal("100.0000")
    assert res.dirty_price_rounded == Decimal("100.0000")
    assert res.settlement_cash_amount == Decimal("1000.00")
    assert abs(res.clean_price_exact - Decimal("100")) < Decimal("1E-12")


def test_sum_of_pvs_equals_dirty_and_clean_plus_accrued_invariant():
    ts = parse_term_sheet_dict(_sample_gsec(settle="2024-05-20"))
    res = price_from_yield(ts, "0.0745")
    pv_sum = sum((r.pv_per_100 for r in res.cash_flows), Decimal("0"))
    assert pv_sum == res.dirty_price_exact
    assert res.clean_price_exact + res.accrued_exact == res.dirty_price_exact
    assert res.clean_price_rounded + res.accrued_rounded == res.dirty_price_rounded


def test_round_trip_price_yield_all_compounding_modes():
    for comp in ("periodic", "annual", "continuous"):
        d = _sample_gsec(settle="2024-05-20")
        d["pricing_conventions"]["yield_compounding"] = comp
        ts = parse_term_sheet_dict(d)
        target_y = Decimal("0.08125")
        priced = price_from_yield(ts, target_y)
        solved_clean = yield_from_price(ts, priced.clean_price_exact, is_clean=True)
        solved_dirty = yield_from_price(ts, priced.dirty_price_exact, is_clean=False)
        assert abs(solved_clean.ytm_exact - target_y) < Decimal("1E-11")
        assert abs(solved_dirty.ytm_exact - target_y) < Decimal("1E-11")


def test_ex_coupon_negative_accrued_and_excludes_next_coupon():
    # Next coupon payment date is 2024-08-14; ex_coupon_days=7 -> ex-date = 2024-08-07
    ts_ex = parse_term_sheet_dict(_sample_gsec(settle="2024-08-10", ex_days=7))
    acc = compute_accrued_interest(ts_ex)
    assert acc.is_ex_coupon is True
    assert acc.accrued_exact_per_100 < Decimal("0")

    res = price_from_yield(ts_ex, "0.0718")
    assert res.is_ex_coupon is True
    # First future row (2024-08-14) has coupon_cf_per_100 == 0 because trade is ex-coupon
    assert res.cash_flows[0].is_ex_coupon is True
    assert res.cash_flows[0].coupon_cf_per_100 == Decimal("0")
    assert res.clean_price_rounded + res.accrued_rounded == res.dirty_price_rounded


def test_step_up_amortising_and_zero_coupon_pricing():
    zcb = parse_term_sheet_dict({
        "instrument_id": "ZCB-TEST",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
        "pricing_conventions": {"yield_compounding": "annual"},
    })
    res_z = price_from_yield(zcb, "0.08")
    assert res_z.accrued_exact == Decimal("0")
    solved = yield_from_price(zcb, res_z.clean_price_exact)
    assert abs(solved.ytm_exact - Decimal("0.08")) < Decimal("1E-12")

    amort = parse_term_sheet_dict({
        "instrument_id": "AMORT-STEP",
        "face_value": "1000",
        "issue_date": "2024-01-15",
        "maturity_date": "2026-01-15",
        "settlement": {"settlement_date": "2024-07-15"},
        "coupon": {
            "type": "step_up",
            "rate": "0.08",
            "frequency": "annual",
            "day_count": "ACT/365F",
            "step_schedule": [{"effective_date": "2025-01-15", "rate": "0.095"}],
        },
        "redemption": {
            "type": "amortising",
            "amortisation_schedule": [
                {"date": "2025-01-15", "principal_pct": "50"},
                {"date": "2026-01-15", "principal_pct": "50"},
            ],
        },
    })
    res_a = price_from_yield(amort, "0.085")
    solved_a = yield_from_price(amort, res_a.clean_price_exact)
    assert abs(solved_a.ytm_exact - Decimal("0.085")) < Decimal("1E-12")


def test_yield_to_worst_callable_bond():
    ts = parse_term_sheet_dict({
        "instrument_id": "CALL-NCD",
        "face_value": "1000",
        "issue_date": "2024-01-15",
        "maturity_date": "2029-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {"type": "fixed", "rate": "0.095", "frequency": "annual", "day_count": "ACT/365F"},
        "schedule_conventions": {"calendar": "WEEKEND_ONLY"},
        "embedded_options": {
            "call_schedule": [
                {"date": "2026-01-15", "price_pct": "100.5", "notice_days": 30},
                {"date": "2027-01-15", "price_pct": "100.0", "notice_days": 30},
            ]
        },
    })
    # Trading at premium 104 clean -> call at 100.5 in 1 year gives much lower YTC than YTM
    ytw = yield_to_worst(ts, "104.0", is_clean=True)
    assert ytw.yield_to_worst < ytw.ytm
    assert ytw.worst_type == "call"


def test_explain_report_contains_audit_columns():
    ts = parse_term_sheet_dict(_sample_gsec(settle="2024-05-20"))
    res = price_from_yield(ts, "0.0725")
    report = format_explain_report(res)
    assert "Bond Pricing Audit Trace: IN0020230085" in report
    assert "Sum of Cash-Flow PVs (Dirty Exact)" in report
    assert "2033-08-14" in report


def test_batch_engine_matches_decimal_reference():
    sheets = [
        parse_term_sheet_dict(_sample_gsec(settle="2024-02-14")),
        parse_term_sheet_dict(_sample_gsec(settle="2024-05-20")),
        parse_term_sheet_dict(_sample_gsec(settle="2024-08-10", ex_days=7)),
    ]
    yields = [Decimal("0.0718"), Decimal("0.0785"), Decimal("0.0640")]
    ref = [price_from_yield(ts, y) for ts, y in zip(sheets, yields)]

    batch = pack_term_sheets_to_batch(sheets)
    y_arr = np.array([float(y) for y in yields], dtype=np.float64)
    out_p = batch_price_from_yield(batch, y_arr)

    for i, r in enumerate(ref):
        clean_batch = fp_to_decimal(int(out_p.clean_fp[i]))
        dirty_batch = fp_to_decimal(int(out_p.dirty_fp[i]))
        assert abs(clean_batch - r.clean_price_exact) < Decimal("1E-6")
        assert abs(dirty_batch - r.dirty_price_exact) < Decimal("1E-6")

    # Round-trip batch yield solver
    out_y = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)
    for i, y in enumerate(yields):
        assert abs(out_y.yields[i] - float(y)) < 1e-10

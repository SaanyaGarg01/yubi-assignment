"""MODULE 3: CONVENTION IMPACT ANALYZER.

Prices the same instrument across multiple market/day-count/schedule/rounding conventions
with fixed market yield, isolating cash-flow date changes, accrued interest differences,
clean/dirty price deltas, yield equivalents, and a sequential Convention Impact Waterfall.
"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from typing import Any

from pricing import price_from_yield
from risk import compute_risk_metrics
from rounding import HUNDRED, ZERO
from schema import CouponType, parse_term_sheet_dict


def _apply_variant(base_dict: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
    d = deepcopy(base_dict)
    cpn = d.setdefault("coupon", {})
    sch = d.setdefault("schedule_conventions", {})
    stl = d.setdefault("settlement", {})
    prc = d.setdefault("pricing_conventions", {})

    if variant.get("day_count"):
        cpn["day_count"] = variant["day_count"]
    if variant.get("frequency") and cpn.get("type") not in ("zero", "tbill"):
        cpn["frequency"] = variant["frequency"]
    if variant.get("business_day_convention"):
        sch["business_day_convention"] = variant["business_day_convention"]
    if variant.get("calendar"):
        sch["calendar"] = variant["calendar"]
    if variant.get("accrual_convention"):
        sch["accrual_convention"] = variant["accrual_convention"]
    if variant.get("ex_coupon_days") is not None:
        sch["ex_coupon_days"] = int(variant["ex_coupon_days"])
    if variant.get("rounding_profile"):
        prc["rounding_profile"] = variant["rounding_profile"]
    if variant.get("yield_compounding"):
        prc["yield_compounding"] = variant["yield_compounding"]
    if variant.get("settlement_date"):
        stl["settlement_date"] = variant["settlement_date"]
        stl["trade_date"] = None
    elif variant.get("settlement_days") is not None:
        if not stl.get("trade_date"):
            stl["trade_date"] = stl.get("settlement_date") or "2025-02-10"
        stl["settlement_date"] = None
        stl["settlement_days"] = int(variant["settlement_days"])
    return d


def analyze_convention_impact(
    term_sheet_dict: dict[str, Any],
    *,
    ytm: str = "0.0715",
    variants: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare baseline conventions against alternative configurations holding YTM fixed."""
    base_ts = parse_term_sheet_dict(term_sheet_dict)
    base_res = price_from_yield(base_ts, ytm)
    base_risk = compute_risk_metrics(base_ts, ytm=ytm)
    base_dates = {str(cf.payment_date) for cf in base_res.cash_flows}

    if not variants:
        variants = [
            {"label": "ACT/ACT_ICMA", "day_count": "ACT/ACT_ICMA"},
            {"label": "ACT/365F", "day_count": "ACT/365F"},
            {"label": "ACT/360", "day_count": "ACT/360"},
            {"label": "30/360_US", "day_count": "30/360_US"},
            {"label": "Adjusted Accrual + US_NY", "accrual_convention": "adjusted", "calendar": "US_NY"},
            {"label": "Quarterly Frequency", "frequency": "quarterly"},
            {"label": "Ex-Coupon (7 Days)", "ex_coupon_days": 7},
            {"label": "Continuous Yield + US Rounding", "yield_compounding": "continuous", "rounding_profile": "US_TREASURY"},
        ]

    rows: list[dict[str, Any]] = []
    for idx, var in enumerate(variants, start=1):
        label = var.get("label") or f"Variant-{idx}"
        # Skip invalid frequency change on zero/tbill gracefully
        if base_ts.coupon.type in (CouponType.ZERO, CouponType.TBILL) and var.get("frequency"):
            var = {k: v for k, v in var.items() if k != "frequency"}
        mod_dict = _apply_variant(term_sheet_dict, var)
        try:
            v_ts = parse_term_sheet_dict(mod_dict)
            v_res = price_from_yield(v_ts, ytm)
            v_risk = compute_risk_metrics(v_ts, ytm=ytm)
            v_dates = {str(cf.payment_date) for cf in v_res.cash_flows}
            date_diffs = len(base_dates.symmetric_difference(v_dates))
            clean_diff = v_res.clean_price_exact - base_res.clean_price_exact
            dirty_diff = v_res.dirty_price_exact - base_res.dirty_price_exact
            acc_diff = v_res.accrued_exact - base_res.accrued_exact

            rows.append({
                "label": label,
                "day_count": v_ts.coupon.day_count.value,
                "frequency": v_ts.coupon.frequency.value,
                "calendar": v_ts.schedule_conventions.calendar,
                "bdc": v_ts.schedule_conventions.business_day_convention.value,
                "accrual_conv": v_ts.schedule_conventions.accrual_convention.value,
                "ex_coupon_days": v_ts.schedule_conventions.ex_coupon_days,
                "clean_price": str(v_res.clean_price_rounded),
                "dirty_price": str(v_res.dirty_price_rounded),
                "accrued_interest": str(v_res.accrued_rounded),
                "mod_duration": f"{v_risk.modified_duration:.4f}",
                "clean_diff": f"{clean_diff:+.6f}",
                "dirty_diff": f"{dirty_diff:+.6f}",
                "accrued_diff": f"{acc_diff:+.6f}",
                "pv_diff": f"{dirty_diff:+.6f}",
                "cash_flow_count": len(v_res.cash_flows),
                "date_differences": date_diffs,
                "status": "OK",
            })
        except Exception as exc:
            rows.append({
                "label": label,
                "clean_price": "-",
                "dirty_price": "-",
                "accrued_interest": "-",
                "clean_diff": "0.000000",
                "dirty_diff": "0.000000",
                "accrued_diff": "0.000000",
                "pv_diff": "0.000000",
                "date_differences": 0,
                "status": f"REJECTED: {exc}",
            })

    # Sequential Convention Impact Waterfall applying the first multi-step target transformation cumulatively
    target_var = variants[-1]
    step_keys = [
        ("Day-Count Convention", "day_count"),
        ("Coupon Frequency", "frequency"),
        ("Calendar & BDC", "calendar"),
        ("Accrual & Ex-Coupon", "ex_coupon_days"),
        ("Compounding & Rounding", "yield_compounding"),
    ]
    cum_dict = deepcopy(term_sheet_dict)
    prev_clean = base_res.clean_price_exact
    waterfall: list[dict[str, Any]] = [
        {
            "step": "Baseline Conventions",
            "clean_price": f"{base_res.clean_price_exact:.6f}",
            "incremental_diff": "0.000000",
            "cumulative_diff": "0.000000",
        }
    ]
    # Walk meaningful progressive convention switches for clear decomposition
    progressive_steps = [
        ("1. Switch Day-Count -> ACT/360", {"day_count": target_var.get("day_count") or "ACT/360"}),
        ("2. Switch Calendar -> US_NY", {"calendar": target_var.get("calendar") or "US_NY"}),
        ("3. Apply Adjusted Accrual", {"accrual_convention": "adjusted"}),
        ("4. Apply Ex-Coupon (7d)", {"ex_coupon_days": 7}),
        ("5. Apply Rounding Profile", {"rounding_profile": target_var.get("rounding_profile") or "ICMA_EUROBOND"}),
    ]
    for s_name, s_patch in progressive_steps:
        cum_dict = _apply_variant(cum_dict, s_patch)
        try:
            s_ts = parse_term_sheet_dict(cum_dict)
            s_res = price_from_yield(s_ts, ytm)
            inc = s_res.clean_price_exact - prev_clean
            cum = s_res.clean_price_exact - base_res.clean_price_exact
            prev_clean = s_res.clean_price_exact
            waterfall.append({
                "step": s_name,
                "clean_price": f"{s_res.clean_price_exact:.6f}",
                "incremental_diff": f"{inc:+.6f}",
                "cumulative_diff": f"{cum:+.6f}",
            })
        except Exception:
            waterfall.append({
                "step": s_name,
                "clean_price": f"{prev_clean:.6f}",
                "incremental_diff": "0.000000",
                "cumulative_diff": f"{(prev_clean - base_res.clean_price_exact):+.6f}",
            })

    return {
        "instrument_id": base_ts.instrument_id,
        "fixed_market_ytm_pct": f"{(Decimal(ytm) * HUNDRED):.4f}",
        "note": "Market yield is held constant across all columns so all differences isolate contractual & day-count convention impact only.",
        "baseline": {
            "label": "Baseline Term Sheet",
            "day_count": base_ts.coupon.day_count.value,
            "frequency": base_ts.coupon.frequency.value,
            "calendar": base_ts.schedule_conventions.calendar,
            "bdc": base_ts.schedule_conventions.business_day_convention.value,
            "accrual_conv": base_ts.schedule_conventions.accrual_convention.value,
            "ex_coupon_days": base_ts.schedule_conventions.ex_coupon_days,
            "rounding_profile": base_res.rounding_profile,
            "clean_price": str(base_res.clean_price_rounded),
            "dirty_price": str(base_res.dirty_price_rounded),
            "accrued_interest": str(base_res.accrued_rounded),
            "mod_duration": f"{base_risk.modified_duration:.4f}",
            "cash_flow_count": len(base_res.cash_flows),
        },
        "comparisons": rows,
        "waterfall": waterfall,
    }

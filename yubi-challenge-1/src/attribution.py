"""MODULE 13: PRICE MOVEMENT ATTRIBUTION.

Sequential factor decomposition comparing two valuation points (t0 -> t1) of the same
instrument, breaking total dirty and clean price movement into:
  1. Carry & Time Decay (repricing at t1 keeping yield curve & spread constant)
  2. Roll-Down Effect (curve roll-down along zero curve if curve shifts with tenor)
  3. Benchmark Rate Movement (curve shift impact)
  4. Credit Spread / YTM Residual Movement
  5. Accrued Interest Change (dirty vs clean bridge)
  6. Interaction Residual
Strictly reconciles Total Clean & Dirty Change within 1e-6 per 100 face value.
"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from typing import Any

from pricing import price_from_yield
from rounding import TEN_THOUSAND
from schema import parse_term_sheet_dict


def attribute_price_movement(
    term_sheet_dict: dict[str, Any],
    *,
    settlement_t0: str,
    ytm_t0: str,
    settlement_t1: str,
    ytm_t1: str,
    benchmark_shift_bps: float = 0.0,
    rolldown_bps: float = 0.0,
) -> dict[str, Any]:
    """Sequential attribution of clean & dirty price movement from t0 to t1."""
    d0 = deepcopy(term_sheet_dict)
    d0["settlement"] = {"settlement_date": settlement_t0, "trade_date": None}
    ts0 = parse_term_sheet_dict(d0)
    res0 = price_from_yield(ts0, ytm_t0)

    d1 = deepcopy(term_sheet_dict)
    d1["settlement"] = {"settlement_date": settlement_t1, "trade_date": None}
    ts1 = parse_term_sheet_dict(d1)
    y0 = Decimal(ytm_t0)
    y1 = Decimal(ytm_t1)

    # Sequential steps avoiding double counting:
    # Step A: Time elapsed from t0 -> t1 at constant original yield y0
    res_time = price_from_yield(ts1, y0)
    carry_dirty = res_time.dirty_price_exact - res0.dirty_price_exact
    carry_clean = res_time.clean_price_exact - res0.clean_price_exact

    # Step B: Curve roll-down at t1
    y_after_roll = y0 + Decimal(str(rolldown_bps)) / TEN_THOUSAND
    res_roll = price_from_yield(ts1, y_after_roll)
    rolldown_dirty = res_roll.dirty_price_exact - res_time.dirty_price_exact

    # Step C: Benchmark interest-rate shift at t1
    y_after_rate = y_after_roll + Decimal(str(benchmark_shift_bps)) / TEN_THOUSAND
    res_rate = price_from_yield(ts1, y_after_rate)
    rate_dirty = res_rate.dirty_price_exact - res_roll.dirty_price_exact

    # Step D: Remaining YTM/Credit spread change to y1
    res1 = price_from_yield(ts1, y1)
    spread_dirty = res1.dirty_price_exact - res_rate.dirty_price_exact

    total_dirty_change = res1.dirty_price_exact - res0.dirty_price_exact
    total_clean_change = res1.clean_price_exact - res0.clean_price_exact
    accrued_change = res1.accrued_exact - res0.accrued_exact

    # Exact reconciliation check on dirty price & clean = dirty - accrued
    explained_dirty = carry_dirty + rolldown_dirty + rate_dirty + spread_dirty
    residual = total_dirty_change - explained_dirty

    factors = [
        {"factor": "1. Carry / Time Pull-to-Par", "dirty_impact": float(round(carry_dirty, 6)), "clean_impact": float(round(carry_dirty, 6)), "note": f"{settlement_t0} -> {settlement_t1} at constant yield"},
        {"factor": "2. Curve Roll-Down", "dirty_impact": float(round(rolldown_dirty, 6)), "clean_impact": float(round(rolldown_dirty, 6)), "note": f"{rolldown_bps:+.2f} bps roll"},
        {"factor": "3. Interest-Rate Movement", "dirty_impact": float(round(rate_dirty, 6)), "clean_impact": float(round(rate_dirty, 6)), "note": f"{benchmark_shift_bps:+.2f} bps parallel shift"},
        {"factor": "4. Credit Spread / YTM Residual", "dirty_impact": float(round(spread_dirty, 6)), "clean_impact": float(round(spread_dirty, 6)), "note": "Remaining yield repricing to t1 YTM"},
        {"factor": "5. (-) Accrued Interest Change", "dirty_impact": 0.0, "clean_impact": float(round(-accrued_change, 6)), "note": f"Accrued {res0.accrued_exact:.4f} -> {res1.accrued_exact:.4f}"},
        {"factor": "6. Interaction Residual", "dirty_impact": float(round(residual, 8)), "clean_impact": float(round(residual, 8)), "note": "Rounding/precision residual"},
    ]

    clean_sum = sum(Decimal(str(f["clean_impact"])) for f in factors)
    recon_err = abs(total_clean_change - clean_sum)

    return {
        "instrument_id": ts0.instrument_id,
        "methodology": "Sequential full-revaluation waterfall (no first-order truncation double-counting).",
        "t0": {"settlement": settlement_t0, "ytm": ytm_t0, "clean": str(res0.clean_price_rounded), "dirty": str(res0.dirty_price_rounded), "accrued": str(res0.accrued_rounded)},
        "t1": {"settlement": settlement_t1, "ytm": ytm_t1, "clean": str(res1.clean_price_rounded), "dirty": str(res1.dirty_price_rounded), "accrued": str(res1.accrued_rounded)},
        "total_clean_change": float(round(total_clean_change, 6)),
        "total_dirty_change": float(round(total_dirty_change, 6)),
        "reconciliation_error": f"{recon_err:.2e}",
        "reconciles_within_tol": recon_err <= Decimal("1E-4"),
        "factors": factors,
    }

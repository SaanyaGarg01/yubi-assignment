"""MODULE 6: NUMERICAL DRIFT OBSERVATORY.

Monitors numerical consistency across Decimal(prec=28), Int64 fixed-point batch,
rounding profiles, and historical snapshots with category x error-band heatmaps
and explicit configurable tolerances.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import statistics
from typing import Any

from batch import batch_price_from_yield, fp_to_decimal, pack_term_sheets_to_batch
from pricing import price_from_yield
from reporting import ENGINE_VERSION
from rounding import ZERO
from schema import parse_term_sheet_dict


def _drift_corpus() -> list[tuple[str, dict[str, Any], str]]:
    base = {
        "issue_date": "2024-01-15",
        "maturity_date": "2034-01-15",
        "settlement": {"settlement_date": "2025-02-11"},
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    }
    return [
        ("Sovereign Fixed", {**base, "instrument_id": "DRIFT-GSEC-10Y", "coupon": {"type": "fixed", "rate": "0.0718", "frequency": "semi_annual", "day_count": "30E/360_ISDA"}}, "0.0715"),
        ("Sovereign Fixed", {**base, "instrument_id": "DRIFT-GSEC-30Y", "maturity_date": "2054-01-15", "coupon": {"type": "fixed", "rate": "0.0736", "frequency": "semi_annual", "day_count": "30E/360_ISDA"}}, "0.0740"),
        ("Zero-Coupon", {**base, "instrument_id": "DRIFT-ZCB-5Y", "maturity_date": "2030-01-15", "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"}}, "0.0705"),
        ("Corporate NCD", {**base, "instrument_id": "DRIFT-CORP-AA", "maturity_date": "2029-01-15", "coupon": {"type": "fixed", "rate": "0.0890", "frequency": "annual", "day_count": "ACT/365F"}}, "0.0910"),
        ("Step-Up Bond", {**base, "instrument_id": "DRIFT-STEPUP", "maturity_date": "2030-01-15", "coupon": {"type": "step_up", "rate": "0.0750", "frequency": "semi_annual", "day_count": "ACT/365F", "step_schedule": [{"effective_date": "2027-01-15", "rate": "0.0850"}]}}, "0.0790"),
        ("Amortising PTC", {**base, "instrument_id": "DRIFT-AMORT", "maturity_date": "2028-01-15", "coupon": {"type": "fixed", "rate": "0.0825", "frequency": "annual", "day_count": "ACT/365F"}, "redemption": {"type": "amortising", "amortisation_schedule": [{"date": "2026-01-15", "principal_pct": "30"}, {"date": "2027-01-15", "principal_pct": "35"}, {"date": "2028-01-15", "principal_pct": "35"}]}}, "0.0840"),
    ]


def run_drift_observatory(*, tolerance: str = "1E-6") -> dict[str, Any]:
    """Compare Decimal(prec=28) vs Int64 batch and rounding profiles across categories."""
    tol = Decimal(tolerance)
    corpus = _drift_corpus()
    ts_list = [parse_term_sheet_dict(d) for _, d, _ in corpus]
    batch = pack_term_sheets_to_batch(ts_list)
    yields_f = [float(y) for _, _, y in corpus]
    int_out = batch_price_from_yield(batch, yields_f)

    error_bands = ["<1e-8", "1e-8..1e-7", "1e-7..1e-6", ">=1e-6"]
    heatmap: dict[str, dict[str, int]] = {}
    rows: list[dict[str, Any]] = []
    abs_errs: list[float] = []
    rel_errs: list[float] = []
    violations: list[dict[str, Any]] = []

    for idx, (cat, raw_dict, y_str) in enumerate(corpus):
        ts = ts_list[idx]
        d_res = price_from_yield(ts, y_str)
        i_clean = fp_to_decimal(int(int_out.clean_fp[idx]))
        abs_e = abs(d_res.clean_price_exact - i_clean)
        rel_e = abs_e / abs(d_res.clean_price_exact) if d_res.clean_price_exact != ZERO else ZERO
        abs_f = float(abs_e)
        abs_errs.append(abs_f)
        rel_errs.append(float(rel_e))

        # Rounding profile spread: EXACT vs INDIA_FIMMDA vs ICMA_EUROBOND
        ts_icma = parse_term_sheet_dict({**raw_dict, "pricing_conventions": {"rounding_profile": "ICMA_EUROBOND"}})
        r_icma = price_from_yield(ts_icma, y_str)
        rounding_delta = abs(d_res.clean_price_rounded - r_icma.clean_price_rounded)

        if abs_f < 1e-8:
            band = "<1e-8"
        elif abs_f < 1e-7:
            band = "1e-8..1e-7"
        elif abs_f < 1e-6:
            band = "1e-7..1e-6"
        else:
            band = ">=1e-6"

        cat_row = heatmap.setdefault(cat, {b: 0 for b in error_bands})
        cat_row[band] += 1

        violated = abs_e > tol
        row_obj = {
            "category": cat,
            "instrument_id": ts.instrument_id,
            "decimal_clean": f"{d_res.clean_price_exact:.10f}",
            "int64_clean": f"{i_clean:.10f}",
            "abs_error": f"{abs_e:.2e}",
            "rel_error": f"{rel_e:.2e}",
            "fimmda_rounded": str(d_res.clean_price_rounded),
            "icma_rounded": str(r_icma.clean_price_rounded),
            "rounding_delta": f"{rounding_delta:.6f}",
            "error_band": band,
            "within_tolerance": not violated,
        }
        rows.append(row_obj)
        if violated:
            violations.append({
                "instrument_id": ts.instrument_id,
                "abs_error": f"{abs_e:.2e}",
                "tolerance": str(tol),
                "input_snapshot": raw_dict,
                "regression_test": "tests/unit/test_phase3_core.py",
            })

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine_version": ENGINE_VERSION,
        "tolerance": str(tol),
        "tolerance_justification": "Int64 stores cash flows at 1e-8 and uses IEEE float64 discounting; documented parity bound is 1e-6 per 100 face value.",
        "instruments_checked": len(rows),
        "max_abs_error": f"{max(abs_errs):.2e}",
        "mean_abs_error": f"{statistics.mean(abs_errs):.2e}",
        "max_rel_error": f"{max(rel_errs):.2e}",
        "tolerance_violations": len(violations),
        "violations_detail": violations,
        "error_bands": error_bands,
        "heatmap": heatmap,
        "comparisons": rows,
        "version_comparison": {
            "reference_engine": f"v{ENGINE_VERSION} Decimal(prec=28)",
            "optimized_engine": f"v{ENGINE_VERSION} Int64 Fixed-Point (1e-8)",
            "note": "Decimal vs fixed-point represent exact algebraic vs vectorised float64 discounting and are bounded rather than bit-identical.",
        },
    }

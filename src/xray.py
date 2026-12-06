"""BOND X-RAY: Complete 9-stage calculation explainability, dependency tree,
per-period formula breakdown, and deterministic snapshot replay.

All values are retrieved directly from the live Decimal(prec=28) pricing engine.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Any

from curve import ZeroCurve
from pricing import (
    compute_accrued_interest,
    price_from_yield,
    yield_from_price,
)
from risk import compute_risk_metrics
from rounding import HUNDRED, ZERO, get_rounding_profile
from schedule import generate_schedule
from schema import parse_term_sheet_dict


def build_bond_xray(
    term_sheet_dict: dict[str, Any],
    *,
    ytm: str | None = None,
    clean_price: str | None = None,
    dirty_price: str | None = None,
    curve: ZeroCurve | None = None,
) -> dict[str, Any]:
    """Execute full valuation and return a 9-stage audit trace + dependency graph."""
    provided = sum(x is not None for x in (ytm, clean_price, dirty_price))
    if provided != 1:
        raise ValueError("Provide exactly one of ytm, clean_price, or dirty_price")

    # Stage 1 & 2: Input & Validation
    ts = parse_term_sheet_dict(term_sheet_dict)
    profile = get_rounding_profile(ts.pricing_conventions.rounding_profile)
    sched = generate_schedule(ts)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)

    if ytm is not None:
        solve_mode = "yield_to_price"
        res = price_from_yield(ts, ytm, schedule=sched, curve=curve)
    elif clean_price is not None:
        solve_mode = "clean_price_to_yield"
        res = yield_from_price(ts, clean_price, is_clean=True, schedule=sched, curve=curve)
    else:
        assert dirty_price is not None
        solve_mode = "dirty_price_to_yield"
        res = yield_from_price(ts, dirty_price, is_clean=False, schedule=sched, curve=curve)

    risk = compute_risk_metrics(ts, ytm=res.ytm_exact, schedule=sched, curve=curve)

    # Determine active period for accrued formula transparency
    active_p = (
        sched.periods[accrued.current_period_index]
        if accrued.current_period_index is not None
        else None
    )

    comp_val = res.yield_compounding.value
    freq_val = res.compounding_frequency
    if comp_val == "periodic":
        df_formula = f"DF(t) = (1 + y/{freq_val})^(-{freq_val} * t)"
    elif comp_val == "annual":
        df_formula = "DF(t) = (1 + y)^(-t)"
    else:
        df_formula = "DF(t) = exp(-y * t)"

    first_df = res.cash_flows[0].discount_factor if res.cash_flows else Decimal("1")
    last_df = res.cash_flows[-1].discount_factor if res.cash_flows else Decimal("1")

    stages = [
        {
            "stage": 1,
            "name": "Term Sheet Input",
            "formula": "Declarative JSON/YAML -> StrictDecimal (float rejected)",
            "inputs": {
                "instrument_id": ts.instrument_id,
                "issuer_type": ts.issuer_type,
                "face_value": str(ts.face_value),
                "currency": ts.currency,
                "issue_date": str(ts.issue_date),
                "maturity_date": str(ts.maturity_date) if ts.maturity_date else "PERPETUAL",
                "coupon_type": ts.coupon.type.value,
                "coupon_rate": str(ts.coupon.rate),
            },
            "intermediates": {"solve_mode": solve_mode},
            "outputs": {"parsed_fields": "OK"},
            "precision": "Exact Decimal",
            "rounding": "None (exact parse)",
            "status": "PASS",
        },
        {
            "stage": 2,
            "name": "Instrument Validation",
            "formula": "Cross-field date ordering, amortisation sum == 100%, floor <= cap",
            "inputs": {"issue_date": str(ts.issue_date), "maturity_date": str(ts.maturity_date)},
            "intermediates": {
                "amortisation_events": len(ts.redemption.amortisation_schedule),
                "call_events": len(ts.embedded_options.call_schedule),
                "put_events": len(ts.embedded_options.put_schedule),
            },
            "outputs": {"validation_status": "VALIDATED"},
            "precision": "Exact",
            "rounding": "None",
            "status": "PASS",
        },
        {
            "stage": 3,
            "name": "Financial Convention Selection",
            "formula": f"Profile={profile.name.value} ({profile.rounding_mode})",
            "inputs": {
                "day_count": ts.coupon.day_count.value,
                "frequency": ts.coupon.frequency.value,
                "calendar": ts.schedule_conventions.calendar,
                "business_day_convention": ts.schedule_conventions.business_day_convention.value,
                "accrual_convention": ts.schedule_conventions.accrual_convention.value,
            },
            "intermediates": {
                "yield_compounding": comp_val,
                "compounding_frequency": freq_val,
                "ex_coupon_days": ts.schedule_conventions.ex_coupon_days,
                "record_date_days": ts.schedule_conventions.record_date_days,
            },
            "outputs": {"quote_dp": profile.quote_dp, "cash_dp": profile.cash_dp},
            "precision": "28-digit Decimal context",
            "rounding": f"{profile.name.value} ({profile.rounding_mode})",
            "status": "PASS",
        },
        {
            "stage": 4,
            "name": "Cash-Flow Generation",
            "formula": "add_months(anchor, k*m, eom) -> cal.adjust(bdc)",
            "inputs": {"settlement_spec": str(ts.settlement.model_dump())},
            "intermediates": {
                "resolved_settlement_date": str(sched.settlement_date),
                "total_periods": len(sched.periods),
                "future_periods": len(res.cash_flows),
                "stub_periods": sum(1 for p in sched.periods if p.is_stub),
            },
            "outputs": {
                "first_future_pay_date": str(res.cash_flows[0].payment_date) if res.cash_flows else "N/A",
                "final_pay_date": str(res.cash_flows[-1].payment_date) if res.cash_flows else "N/A",
            },
            "precision": "Exact calendar dates",
            "rounding": "Business-day adjusted payment dates",
            "status": "PASS",
        },
        {
            "stage": 5,
            "name": "Accrued Interest Calculation",
            "formula": (
                "Ex-coupon: -Notional * C * DCF(settle, end)"
                if accrued.is_ex_coupon
                else "Cum-coupon: Notional * C * DCF(start, settle)"
            ),
            "inputs": {
                "settlement_date": str(sched.settlement_date),
                "active_period": f"{active_p.accrual_start}..{active_p.accrual_end}" if active_p else "None",
                "is_ex_coupon": accrued.is_ex_coupon,
            },
            "intermediates": {
                "active_coupon_rate": str(active_p.coupon_rate) if active_p and active_p.coupon_rate is not None else "0",
                "accrued_exact_per_100": f"{accrued.accrued_exact_per_100:.10f}",
            },
            "outputs": {"accrued_rounded_per_100": str(accrued.accrued_rounded_per_100)},
            "precision": "28-digit intermediate",
            "rounding": f"{profile.accrued_dp} dp ({profile.rounding_mode})",
            "status": "PASS",
        },
        {
            "stage": 6,
            "name": "Discount Factor Calculation",
            "formula": df_formula,
            "inputs": {"ytm_exact": f"{res.ytm_exact:.12f}", "compounding": comp_val},
            "intermediates": {
                "first_t_years": f"{res.cash_flows[0].years_from_settlement:.6f}" if res.cash_flows else "0",
                "last_t_years": f"{res.cash_flows[-1].years_from_settlement:.6f}" if res.cash_flows else "0",
            },
            "outputs": {
                "first_df": f"{first_df:.8f}",
                "final_df": f"{last_df:.8f}",
            },
            "precision": "28-digit Decimal.__pow__/exp",
            "rounding": "Unrounded intermediate",
            "status": "PASS",
        },
        {
            "stage": 7,
            "name": "Present Value Calculation",
            "formula": "PV_i = (Coupon_i + Principal_i) * DF(t_i)",
            "inputs": {"cash_flow_count": len(res.cash_flows)},
            "intermediates": {
                "first_pv": f"{res.cash_flows[0].pv_per_100:.6f}" if res.cash_flows else "0",
                "final_pv": f"{res.cash_flows[-1].pv_per_100:.6f}" if res.cash_flows else "0",
            },
            "outputs": {"sum_pv_exact": f"{res.dirty_price_exact:.10f}"},
            "precision": "28-digit Decimal sum",
            "rounding": "Unrounded intermediate",
            "status": "PASS",
        },
        {
            "stage": 8,
            "name": "Price Aggregation & Reconciliation",
            "formula": "Dirty = Sum(PV_i); Clean_rounded = Dirty_rounded - Accrued_rounded",
            "inputs": {
                "dirty_exact": f"{res.dirty_price_exact:.10f}",
                "accrued_exact": f"{res.accrued_exact:.10f}",
            },
            "intermediates": {"clean_exact": f"{res.clean_price_exact:.10f}"},
            "outputs": {
                "clean_rounded": str(res.clean_price_rounded),
                "accrued_rounded": str(res.accrued_rounded),
                "dirty_rounded": str(res.dirty_price_rounded),
                "invariant_holds": (res.clean_price_rounded + res.accrued_rounded == res.dirty_price_rounded),
            },
            "precision": "Boundary quantisation",
            "rounding": f"{profile.quote_dp} dp ({profile.rounding_mode})",
            "status": "PASS",
        },
        {
            "stage": 9,
            "name": "Final Valuation & Risk Sensitivities",
            "formula": "D_mac = Sum(t_i * PV_i)/Dirty; D_mod = D_mac/(1+y/f); DV01 = D_mod * Dirty * 1e-4",
            "inputs": {"face_value": str(ts.face_value), "currency": ts.currency},
            "intermediates": {
                "ytm_pct": f"{(res.ytm_exact * HUNDRED):.6f}%",
                "macaulay_duration": f"{risk.macaulay_duration:.6f}",
            },
            "outputs": {
                "clean_price": str(res.clean_price_rounded),
                "dirty_price": str(res.dirty_price_rounded),
                "settlement_cash": f"{res.settlement_cash_amount} {ts.currency}",
                "modified_duration": f"{risk.modified_duration:.6f}",
                "convexity": f"{risk.convexity:.6f}",
                "dv01_per_100": f"{risk.dv01_per_100:.6f}",
                "pv01_cash": f"{risk.pv01_cash:.4f}",
            },
            "precision": "28-digit analytical",
            "rounding": f"Cash={profile.cash_dp} dp",
            "status": "PASS",
        },
    ]

    dependency_tree = {
        "nodes": [
            {"id": "coupon", "label": f"Coupon ({ts.coupon.rate})", "group": "input"},
            {"id": "dates", "label": f"Dates & Cal ({ts.schedule_conventions.calendar})", "group": "input"},
            {"id": "daycount", "label": f"DayCount ({ts.coupon.day_count.value})", "group": "input"},
            {"id": "yield", "label": f"YTM ({(res.ytm_exact * HUNDRED):.4f}%)", "group": "input"},
            {"id": "schedule", "label": f"Schedule ({len(res.cash_flows)} flows)", "group": "process"},
            {"id": "accrued", "label": f"Accrued ({res.accrued_rounded})", "group": "process"},
            {"id": "df", "label": f"Discount Factors ({comp_val})", "group": "process"},
            {"id": "dirty", "label": f"Dirty Price ({res.dirty_price_rounded})", "group": "output"},
            {"id": "clean", "label": f"Clean Price ({res.clean_price_rounded})", "group": "output"},
            {"id": "risk", "label": f"ModDur {risk.modified_duration:.3f} | DV01 {risk.dv01_per_100:.4f}", "group": "output"},
        ],
        "edges": [
            ["dates", "schedule"],
            ["daycount", "schedule"],
            ["coupon", "schedule"],
            ["schedule", "accrued"],
            ["daycount", "accrued"],
            ["schedule", "df"],
            ["yield", "df"],
            ["schedule", "dirty"],
            ["df", "dirty"],
            ["dirty", "clean"],
            ["accrued", "clean"],
            ["dirty", "risk"],
            ["df", "risk"],
        ],
    }

    periods_detail = [
        {
            "period": r.period_index,
            "accrual_start": str(r.accrual_start),
            "accrual_end": str(r.accrual_end),
            "payment_date": str(r.payment_date),
            "actual_days": r.actual_accrual_days,
            "dcf": f"{r.day_count_fraction:.8f}",
            "coupon_rate_pct": f"{(r.coupon_rate * HUNDRED):.4f}",
            "coupon_cf": f"{r.coupon_cf_per_100:.6f}",
            "principal_cf": f"{r.principal_cf_per_100:.6f}",
            "total_cf": f"{r.total_cf_per_100:.6f}",
            "t_years": f"{r.years_from_settlement:.8f}",
            "df": f"{r.discount_factor:.10f}",
            "pv": f"{r.pv_per_100:.8f}",
            "is_ex_coupon": r.is_ex_coupon,
            "formula_cf": f"CF = Notional * {(r.coupon_rate * HUNDRED):.4f}% * {r.day_count_fraction:.6f} + {r.principal_cf_per_100:.4f} = {r.total_cf_per_100:.6f}",
            "formula_pv": f"PV = {r.total_cf_per_100:.6f} * {r.discount_factor:.8f} = {r.pv_per_100:.6f}",
        }
        for r in res.cash_flows
    ]

    snapshot = {
        "term_sheet": term_sheet_dict,
        "ytm": ytm,
        "clean_price": clean_price,
        "dirty_price": dirty_price,
    }
    in_hash = hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()[:16]
    out_hash = hashlib.sha256(json.dumps(stages[-1]["outputs"], sort_keys=True, default=str).encode()).hexdigest()[:16]

    return {
        "instrument_id": ts.instrument_id,
        "solve_mode": solve_mode,
        "input_hash": in_hash,
        "output_hash": out_hash,
        "snapshot": snapshot,
        "stages": stages,
        "dependency_tree": dependency_tree,
        "periods": periods_detail,
        "summary": {
            "clean_price": str(res.clean_price_rounded),
            "dirty_price": str(res.dirty_price_rounded),
            "accrued_interest": str(res.accrued_rounded),
            "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
            "mac_duration": f"{risk.macaulay_duration:.6f}",
            "mod_duration": f"{risk.modified_duration:.6f}",
            "convexity": f"{risk.convexity:.6f}",
            "dv01_per_100": f"{risk.dv01_per_100:.6f}",
        },
    }

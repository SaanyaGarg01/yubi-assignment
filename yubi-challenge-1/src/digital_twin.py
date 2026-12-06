"""MODULE 2: BOND DIGITAL TWIN.

Represents the complete financial lifecycle of a bond from issuance to maturity.
Allows re-evaluating contractual schedules, valuation, and risk sensitivities at any
selected date on the lifecycle timeline, separating contractual cash flows from
hypothetical yield/spread scenarios.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Any

from pricing import price_from_yield
from risk import compute_risk_metrics
from rounding import HUNDRED, TEN_THOUSAND, ZERO
from schedule import generate_schedule
from schema import CouponType, parse_term_sheet_dict


def build_bond_digital_twin(
    term_sheet_dict: dict[str, Any],
    *,
    valuation_date: str | None = None,
    assumed_ytm: str = "0.0715",
    spread_shock_bps: float = 0.0,
) -> dict[str, Any]:
    """Generate lifecycle milestones and reprice bond at `valuation_date`."""
    base_ts = parse_term_sheet_dict(term_sheet_dict)
    base_sched = generate_schedule(base_ts)

    issue_dt = base_ts.issue_date
    mat_dt = base_ts.maturity_date or date(issue_dt.year + 10, issue_dt.month, issue_dt.day)
    sel_dt = date.fromisoformat(valuation_date) if valuation_date else base_sched.settlement_date

    # Clamp selected valuation date inside [issue_date, mat_dt - 1 day]
    if sel_dt < issue_dt:
        sel_dt = issue_dt
    if base_ts.maturity_date and sel_dt >= base_ts.maturity_date:
        sel_dt = base_ts.maturity_date

    scenario_ytm = Decimal(assumed_ytm) + (Decimal(str(spread_shock_bps)) / TEN_THOUSAND)
    base_ytm_d = Decimal(assumed_ytm)

    # Full issuance-to-maturity contractual milestones from original schedule
    milestones: list[dict[str, Any]] = [
        {"date": str(issue_dt), "type": "ISSUE", "label": f"Issue ({base_ts.currency} {base_ts.face_value})"}
    ]
    coupon_dates: list[str] = []
    principal_dates: list[str] = []
    for p in base_sched.periods:
        p_dt = str(p.payment_date)
        coupon_dates.append(p_dt)
        if p.principal_per_100 > ZERO:
            principal_dates.append(p_dt)
            mtype = "MATURITY" if base_ts.maturity_date and p.payment_date >= base_ts.maturity_date else "AMORTIZATION"
        else:
            mtype = "COUPON"
        milestones.append({
            "date": p_dt,
            "type": mtype,
            "label": f"P#{p.period_index} ({mtype})",
        })

    # Recalculate at the chosen timeline date if before maturity
    if base_ts.maturity_date and sel_dt >= base_ts.maturity_date:
        contractual_remaining = []
        base_clean, base_dirty, acc_str = "100.0000", "100.0000", "0.0000"
        scen_clean, scen_dirty = "100.0000", "100.0000"
        mod_dur, conv, dv01 = "0.0000", "0.0000", "0.000000"
    else:
        ts_at_dt = deepcopy(term_sheet_dict)
        ts_at_dt["settlement"] = {"settlement_date": str(sel_dt), "trade_date": None}
        parsed_dt = parse_term_sheet_dict(ts_at_dt)
        sched_dt = generate_schedule(parsed_dt)

        res_base = price_from_yield(parsed_dt, base_ytm_d, schedule=sched_dt)
        risk_base = compute_risk_metrics(parsed_dt, ytm=base_ytm_d, schedule=sched_dt)
        res_scen = price_from_yield(parsed_dt, scenario_ytm, schedule=sched_dt)

        base_clean = str(res_base.clean_price_rounded)
        base_dirty = str(res_base.dirty_price_rounded)
        acc_str = str(res_base.accrued_rounded)
        scen_clean = str(res_scen.clean_price_rounded)
        scen_dirty = str(res_scen.dirty_price_rounded)
        mod_dur = f"{risk_base.modified_duration:.4f}"
        conv = f"{risk_base.convexity:.4f}"
        dv01 = f"{risk_base.dv01_per_100:.6f}"
        contractual_remaining = [
            {
                "period": cf.period_index,
                "payment_date": str(cf.payment_date),
                "coupon_cf_per_100": f"{cf.coupon_cf_per_100:.4f}",
                "principal_cf_per_100": f"{cf.principal_cf_per_100:.4f}",
                "total_cf_per_100": f"{cf.total_cf_per_100:.4f}",
                "scenario_pv_per_100": f"{res_scen.cash_flows[i].pv_per_100:.6f}" if i < len(res_scen.cash_flows) else "0",
            }
            for i, cf in enumerate(res_base.cash_flows)
        ]

    total_days = max(1, (mat_dt - issue_dt).days)
    elapsed_days = max(0, min(total_days, (sel_dt - issue_dt).days))
    progress_pct = round((elapsed_days / total_days) * 100.0, 2)

    return {
        "instrument_id": base_ts.instrument_id,
        "coupon_type": base_ts.coupon.type.value,
        "is_perpetual": base_ts.coupon.type == CouponType.PERPETUAL,
        "issue_date": str(issue_dt),
        "original_settlement_date": str(base_sched.settlement_date),
        "selected_valuation_date": str(sel_dt),
        "maturity_date": str(base_ts.maturity_date) if base_ts.maturity_date else "PERPETUAL",
        "lifecycle_progress_pct": progress_pct,
        "coupon_dates_count": len(coupon_dates),
        "principal_dates_count": len(principal_dates),
        "remaining_flows_count": len(contractual_remaining),
        "milestones": milestones,
        "contractual_metrics": {
            "assumed_ytm_pct": f"{(base_ytm_d * HUNDRED):.4f}",
            "clean_price": base_clean,
            "dirty_price": base_dirty,
            "accrued_interest": acc_str,
            "modified_duration": mod_dur,
            "convexity": conv,
            "dv01_per_100": dv01,
        },
        "hypothetical_scenario": {
            "is_hypothetical": True,
            "disclaimer": "Scenario valuations depend on assumed yield/spread inputs and do not imply actual historical market quotes.",
            "scenario_ytm_pct": f"{(scenario_ytm * HUNDRED):.4f}",
            "spread_shock_bps": spread_shock_bps,
            "scenario_clean_price": scen_clean,
            "scenario_dirty_price": scen_dirty,
        },
        "remaining_cash_flows": contractual_remaining,
    }

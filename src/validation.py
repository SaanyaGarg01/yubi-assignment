"""Numerical Validation & Invariant Center.

Executes:
1. All 10 automated mathematical/accounting/validation invariants
2. All 11 adversarial edge-case scenarios
3. Numerical Parity check comparing Decimal (prec=28) vs Int64 fixed-point batch engine
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Any

import numpy as np

from batch import batch_price_from_yield, batch_yield_from_price, fp_to_decimal, pack_term_sheets_to_batch
from pricing import price_from_yield, yield_from_price
from rounding import ZERO
from schedule import generate_schedule
from schema import TermSheetValidationError, parse_term_sheet_dict


def _base_bond(**overrides: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "instrument_id": "VAL-BOND-01",
        "face_value": "1000",
        "issue_date": "2024-01-15",
        "maturity_date": "2034-01-15",
        "settlement": {"settlement_date": "2025-04-10"},
        "coupon": {
            "type": "fixed",
            "rate": "0.0750",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
        "pricing_conventions": {"rounding_profile": "INDIA_FIMMDA"},
    }
    d.update(overrides)
    return d


def run_invariant_suite() -> list[dict[str, Any]]:
    """Run all 10 automated invariants and return structured audit checks."""
    checks: list[dict[str, Any]] = []

    def _rec(idx: int, name: str, passed: bool, detail: str) -> None:
        checks.append({"id": idx, "name": name, "passed": bool(passed), "detail": detail})

    ts1 = parse_term_sheet_dict(_base_bond())
    r1 = price_from_yield(ts1, "0.0785")
    ok1 = (r1.clean_price_exact + r1.accrued_exact == r1.dirty_price_exact) and (
        r1.clean_price_rounded + r1.accrued_rounded == r1.dirty_price_rounded
    )
    _rec(1, "Clean + Accrued == Dirty (Exact & Rounded)", ok1, f"{r1.clean_price_rounded} + {r1.accrued_rounded} == {r1.dirty_price_rounded}")

    ts_z = parse_term_sheet_dict(_base_bond(
        instrument_id="ZCB",
        coupon={"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
    ))
    rz = price_from_yield(ts_z, "0.07")
    ok2 = rz.accrued_exact == ZERO and all(cf.coupon_cf_per_100 == ZERO for cf in rz.cash_flows)
    _rec(2, "Zero-Coupon Generates Zero Coupons", ok2, f"accrued={rz.accrued_exact}, rows={len(rz.cash_flows)}")

    r0 = price_from_yield(ts1, "0")
    ok3 = all(cf.discount_factor == Decimal("1") for cf in r0.cash_flows)
    _rec(3, "Zero Yield Produces Discount Factor == 1", ok3, f"checked {len(r0.cash_flows)} cash flows")

    p_lo = price_from_yield(ts1, "0.05").dirty_price_exact
    p_hi = price_from_yield(ts1, "0.10").dirty_price_exact
    _rec(4, "Monotone Decreasing Price in Yield", p_hi < p_lo, f"P(5%)={p_lo:.4f} > P(10%)={p_hi:.4f}")

    pv_sum = sum((cf.pv_per_100 for cf in r1.cash_flows), ZERO)
    diff5 = abs(pv_sum - r1.dirty_price_exact)
    _rec(5, "Sum(PV of Cash Flows) == Dirty Price", diff5 < Decimal("1E-20"), f"|diff|={diff5:.2e}")

    h1 = hashlib.sha256(json.dumps(asdict(r1), default=str, sort_keys=True).encode()).hexdigest()
    r1_b = price_from_yield(parse_term_sheet_dict(_base_bond()), "0.0785")
    h2 = hashlib.sha256(json.dumps(asdict(r1_b), default=str, sort_keys=True).encode()).hexdigest()
    _rec(6, "Bit-Identical Determinism (SHA-256)", h1 == h2, f"hash={h1[:16]}...")

    rejected_date = False
    try:
        parse_term_sheet_dict(_base_bond(maturity_date="2020-01-01"))
    except TermSheetValidationError:
        rejected_date = True
    _rec(7, "Invalid Dates Rejected", rejected_date, "maturity_date < issue_date rejected")

    rejected_cfg = False
    try:
        parse_term_sheet_dict(_base_bond(face_value="-100"))
    except TermSheetValidationError:
        rejected_cfg = True
    _rec(8, "Invalid Configurations Rejected", rejected_cfg, "negative face_value rejected")

    ts_big = parse_term_sheet_dict(_base_bond(face_value="10000000000"))
    r_big = price_from_yield(ts_big, "0.075")
    ok9 = r_big.settlement_cash_amount > Decimal("10000000000")
    _rec(9, "Large Notional Scale Without Overflow", ok9, f"cash={r_big.settlement_cash_amount}")

    ts_us = parse_term_sheet_dict(_base_bond(pricing_conventions={"rounding_profile": "US_TREASURY"}))
    r_us = price_from_yield(ts_us, "0.0785")
    ok10 = abs(r1.clean_price_rounded.as_tuple().exponent) == 4 and abs(r_us.clean_price_rounded.as_tuple().exponent) == 6
    _rec(10, "Rounding Profile Precision Adherence", ok10, f"FIMMDA=4dp ({r1.clean_price_rounded}), US=6dp ({r_us.clean_price_rounded})")

    return checks


def run_adversarial_suite() -> list[dict[str, Any]]:
    """Run all 11 adversarial edge-case checks."""
    cases: list[dict[str, Any]] = []

    def _rec(name: str, passed: bool, detail: str) -> None:
        cases.append({"name": name, "passed": bool(passed), "detail": detail})

    ts_leap = parse_term_sheet_dict(_base_bond(
        issue_date="2024-02-29",
        maturity_date="2032-02-29",
        settlement={"settlement_date": "2024-02-29"},
        coupon={"type": "fixed", "rate": "0.07", "frequency": "semi_annual", "day_count": "ACT/ACT_ICMA"},
        schedule_conventions={"calendar": "WEEKEND_ONLY", "end_of_month": True},
    ))
    sched_leap = generate_schedule(ts_leap)
    _rec("Leap-Year Feb 29 EOM Settlement", sched_leap.periods[0].unadjusted_end == date(2024, 8, 31), f"next_end={sched_leap.periods[0].unadjusted_end}")

    ts_irreg = parse_term_sheet_dict(_base_bond(
        issue_date="2024-03-10",
        maturity_date="2027-09-20",
        settlement={"settlement_date": "2024-04-01"},
        schedule_conventions={"first_coupon_date": "2024-06-30", "penultimate_coupon_date": "2027-06-30"},
    ))
    r_ir = price_from_yield(ts_irreg, "0.08")
    _rec("Irregular Coupon Schedule", len(r_ir.cash_flows) >= 4, f"periods={len(r_ir.cash_flows)}, clean={r_ir.clean_price_rounded}")

    s_ir = yield_from_price(ts_irreg, r_ir.clean_price_exact, is_clean=True)
    _rec("Stub Period YTM Round-Trip", abs(s_ir.ytm_exact - Decimal("0.08")) < Decimal("1E-10"), f"err={abs(s_ir.ytm_exact - Decimal('0.08')):.2e}")

    ts_ex = parse_term_sheet_dict(_base_bond(
        issue_date="2023-08-14",
        maturity_date="2033-08-14",
        settlement={"settlement_date": "2024-08-10"},
        schedule_conventions={"calendar": "IN_MUMBAI", "ex_coupon_days": 7},
    ))
    r_ex = price_from_yield(ts_ex, "0.075")
    _rec("Ex-Coupon Negative Accrued", r_ex.is_ex_coupon and r_ex.accrued_exact < ZERO, f"accrued={r_ex.accrued_rounded}")

    r_neg = price_from_yield(parse_term_sheet_dict(_base_bond()), "-0.025")
    s_neg = yield_from_price(parse_term_sheet_dict(_base_bond()), r_neg.clean_price_exact)
    _rec("Negative Yield (-2.50%) Round-Trip", abs(s_neg.ytm_exact - Decimal("-0.025")) < Decimal("1E-10"), f"clean={r_neg.clean_price_rounded}")

    ts_xl = parse_term_sheet_dict(_base_bond(face_value="100000000000"))
    r_xl = price_from_yield(ts_xl, "0.075")
    _rec("Extremely Large Face Value (1e11)", r_xl.settlement_cash_amount > ZERO, f"cash={r_xl.settlement_cash_amount}")

    ts_tiny = parse_term_sheet_dict(_base_bond(coupon={"type": "fixed", "rate": "0.0001", "frequency": "annual", "day_count": "ACT/365F"}))
    r_tiny = price_from_yield(ts_tiny, "0.07")
    s_tiny = yield_from_price(ts_tiny, r_tiny.clean_price_exact)
    _rec("Very Small Coupon Rate (1 bp)", abs(s_tiny.ytm_exact - Decimal("0.07")) < Decimal("1E-10"), f"clean={r_tiny.clean_price_rounded}")

    ts_100 = parse_term_sheet_dict(_base_bond(issue_date="2025-01-15", maturity_date="2125-01-15", settlement={"settlement_date": "2025-01-15"}))
    r_100 = price_from_yield(ts_100, "0.068")
    _rec("100-Year Ultra-Long Bond (200 Periods)", len(r_100.cash_flows) == 200, f"clean={r_100.clean_price_rounded}")

    ts_mat = parse_term_sheet_dict(_base_bond(settlement={"settlement_date": "2034-01-15"}))
    mat_rejected = False
    try:
        yield_from_price(ts_mat, "100")
    except ValueError:
        mat_rejected = True
    _rec("Maturity-Date Boundary Guard", mat_rejected, "YTM undefined on maturity date properly raised ValueError")

    r_shock = price_from_yield(parse_term_sheet_dict(_base_bond()), "0.175")
    s_shock = yield_from_price(parse_term_sheet_dict(_base_bond()), r_shock.clean_price_exact)
    _rec("Extreme Rate Shock (+1000 bps)", abs(s_shock.ytm_exact - Decimal("0.175")) < Decimal("1E-10"), f"clean={r_shock.clean_price_rounded}")

    bad_settle = False
    try:
        parse_term_sheet_dict(_base_bond(settlement={"trade_date": "2025-05-10", "settlement_date": "2025-05-01"}))
    except TermSheetValidationError:
        bad_settle = True
    _rec("Invalid Settlement Date Rejected", bad_settle, "settlement_date < trade_date rejected")

    return cases


def run_numerical_parity_suite() -> dict[str, Any]:
    """Compare Decimal (prec=28) reference engine vs Int64 fixed-point batch engine."""
    tolerance = Decimal("1E-6")
    specs = [
        ("G-Sec 10Y (30E/360_ISDA)", _base_bond(), Decimal("0.0715")),
        ("Corporate 5Y (ACT/365F)", _base_bond(maturity_date="2030-01-15", coupon={"type": "fixed", "rate": "0.0825", "frequency": "annual", "day_count": "ACT/365F"}), Decimal("0.0840")),
        ("Quarterly Bond (ACT/360)", _base_bond(coupon={"type": "fixed", "rate": "0.0680", "frequency": "quarterly", "day_count": "ACT/360"}), Decimal("0.0710")),
        ("Zero-Coupon 5Y", _base_bond(maturity_date="2030-01-15", coupon={"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"}, pricing_conventions={"yield_compounding": "periodic", "rounding_profile": "INDIA_FIMMDA"}), Decimal("0.0750")),
        ("Negative Yield (-1.5%)", _base_bond(), Decimal("-0.0150")),
        ("Distressed High Yield (25%)", _base_bond(), Decimal("0.2500")),
    ]
    sheets = [parse_term_sheet_dict(d) for _, d, _ in specs]
    yields = [y for _, _, y in specs]

    batch = pack_term_sheets_to_batch(sheets)
    out_p = batch_price_from_yield(batch, np.array([float(y) for y in yields], dtype=np.float64))
    out_y = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)

    rows = []
    passed_count = 0
    max_abs_err = ZERO
    for i, (label, _, y) in enumerate(specs):
        ref = price_from_yield(sheets[i], y)
        opt_clean = fp_to_decimal(int(out_p.clean_fp[i]))
        abs_err = abs(ref.clean_price_exact - opt_clean)
        rel_err = abs_err / abs(ref.clean_price_exact) if ref.clean_price_exact != ZERO else ZERO
        ytm_err = abs(float(y) - float(out_y.yields[i]))
        ok = abs_err <= tolerance and ytm_err <= 1e-8
        if ok:
            passed_count += 1
        if abs_err > max_abs_err:
            max_abs_err = abs_err
        rows.append({
            "instrument": label,
            "reference_clean": f"{ref.clean_price_exact:.8f}",
            "batch_int64_clean": f"{opt_clean:.8f}",
            "abs_error": f"{abs_err:.2e}",
            "rel_error": f"{rel_err:.2e}",
            "ytm_roundtrip_err": f"{ytm_err:.2e}",
            "tolerance": "1.00e-06",
            "passed": ok,
        })

    return {
        "tolerance_per_100": "1.00e-06",
        "tolerance_note": "Batch stores cash flows in int64 (1e-8 scale) and evaluates discounting via IEEE-754 float64 power ops; parity within 1e-6 (100x finer than 0.0001 INR FIMMDA tick) guarantees quote-level equivalence.",
        "total_cases": len(rows),
        "passed_cases": passed_count,
        "parity_pct": round((passed_count / len(rows)) * 100.0, 2),
        "max_abs_error": f"{max_abs_err:.2e}",
        "rows": rows,
    }

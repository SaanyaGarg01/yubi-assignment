"""QUANT CHALLENGE ARENA: Interactive reviewer verification challenges.

Provides 6 reproducible, non-mocked challenges:
  1. Precision Challenge
  2. Convention Challenge
  3. Adversarial Input Challenge
  4. High-Throughput Challenge
  5. Numerical Parity Challenge
  6. Historical Replay Challenge
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import time
from typing import Any

import numpy as np

from batch import BatchScheduleMatrix, FP_SCALE, batch_price_from_yield, batch_yield_from_price, fp_to_decimal
from daycount import DayCountConvention, year_fraction
from drift_observatory import run_drift_observatory
from pricing import price_from_yield, yield_from_price
from rounding import ZERO
from schedule import generate_schedule
from schema import TermSheetValidationError, parse_term_sheet_dict
from time_machine import GLOBAL_TIME_MACHINE


def list_challenges() -> list[dict[str, str]]:
    return [
        {
            "challenge_id": "precision",
            "title": "1. Precision Challenge",
            "difficulty": "Hard",
            "dataset": "20-decimal 10Y Bond",
            "summary": "Verify 28-digit Decimal precision, 20-decimal coupon round-trip (< 1e-11), and 1-ULP clean+accrued==dirty reconciliation.",
        },
        {
            "challenge_id": "conventions",
            "title": "2. Financial Convention Challenge",
            "difficulty": "Hard",
            "dataset": "ICMA Stub + ISDA + IN_MUMBAI",
            "summary": "Verify ACT/ACT_ICMA Rule 251 long first stub, 30E/360_ISDA Feb termination rule, ex-coupon negative accrued, and IN_MUMBAI holiday adjustment.",
        },
        {
            "challenge_id": "adversarial",
            "title": "3. Adversarial Stress Challenge",
            "difficulty": "Extreme",
            "dataset": "-5% / +150% / 100Y / Bad Schema",
            "summary": "Stress solver on -5.00% negative yield, +150% distressed yield, 100-year ultra-long bond (200 periods), and bad-schema rejection.",
        },
        {
            "challenge_id": "throughput",
            "title": "4. High-Throughput Benchmark Challenge",
            "difficulty": "Extreme",
            "dataset": "50,000 Fixed-Income Schedules",
            "summary": "Execute 50,000-bond Int64 fixed-point pricing & YTM solve clearing > 1,000,000 bonds/min with 100% parity within 1e-6.",
        },
        {
            "challenge_id": "parity",
            "title": "5. Numerical Parity Challenge",
            "difficulty": "Medium",
            "dataset": "6-Category Drift Corpus",
            "summary": "Verify Decimal(prec=28) vs Int64 fixed-point engine stays strictly within 1e-6 tolerance across Sovereign, ZCB, Step-Up, and Amortising bonds.",
        },
        {
            "challenge_id": "replay",
            "title": "6. Historical Replay Challenge",
            "difficulty": "Medium",
            "dataset": "Time Machine Snapshot Store",
            "summary": "Verify SHA-256 bit-identical replay of current-engine historical snapshot vs honest unavailability flag for legacy engine versions.",
        },
    ]


def run_challenge(challenge_id: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    logs: list[str] = []
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})
        logs.append(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}")

    if challenge_id == "precision":
        logs.append("Running 28-digit Decimal precision & 1-ULP boundary challenge...")
        ts = parse_term_sheet_dict({
            "instrument_id": "CHAL-PREC-01",
            "face_value": "1000000.00",
            "issue_date": "2024-01-15",
            "maturity_date": "2034-01-15",
            "settlement": {"settlement_date": "2025-04-11"},
            "coupon": {"type": "fixed", "rate": "0.07181234567890123456", "frequency": "semi_annual", "day_count": "ACT/365F"},
            "pricing_conventions": {"rounding_profile": "INDIA_FIMMDA"},
        })
        y_in = Decimal("0.074567890123456789")
        res = price_from_yield(ts, y_in)
        solved = yield_from_price(ts, res.clean_price_exact, is_clean=True)
        ytm_err = abs(solved.ytm_exact - y_in)
        pv_sum = sum((r.pv_per_100 for r in res.cash_flows), ZERO)
        add_check("20-Digit Round-Trip YTM (< 1e-11)", ytm_err < Decimal("1E-11"), f"err={ytm_err:.2e}")
        add_check("Sum(PV) == Dirty Exact (< 1e-20)", abs(pv_sum - res.dirty_price_exact) < Decimal("1E-20"), f"dirty={res.dirty_price_exact:.12f}")
        add_check("Boundary Clean + Accrued == Dirty", res.clean_price_rounded + res.accrued_rounded == res.dirty_price_rounded, f"{res.clean_price_rounded} + {res.accrued_rounded} == {res.dirty_price_rounded}")

    elif challenge_id == "conventions":
        logs.append("Verifying ICMA Rule 251 stubs, 30E/360_ISDA, ex-coupon, and IN_MUMBAI holidays...")
        dcf_long = year_fraction(
            date(2024, 11, 1), date(2025, 7, 15), DayCountConvention.ACT_ACT_ICMA,
            ref_start=date(2024, 11, 1), ref_end=date(2025, 7, 15), frequency_per_year=2, stub_direction="backward",
        )
        exp_long = Decimal(75) / Decimal(2 * 184) + Decimal("0.5")
        add_check("ICMA Rule 251 Long First Stub", dcf_long == exp_long, f"dcf={dcf_long:.10f}")

        dcf_term = year_fraction(date(2024, 8, 31), date(2025, 2, 28), DayCountConvention.THIRTY_E_360_ISDA, termination_date=date(2025, 2, 28))
        add_check("30E/360_ISDA Feb Termination Rule", dcf_term == Decimal(178) / Decimal(360), f"dcf={dcf_term:.8f}")

        ts_ex = parse_term_sheet_dict({
            "instrument_id": "CHAL-EX-01",
            "issue_date": "2023-08-14",
            "maturity_date": "2026-08-15",
            "settlement": {"settlement_date": "2024-08-10"},
            "coupon": {"type": "fixed", "rate": "0.08", "frequency": "annual", "day_count": "30E/360_ISDA"},
            "schedule_conventions": {"calendar": "IN_MUMBAI", "business_day_convention": "following", "ex_coupon_days": 7},
        })
        sched = generate_schedule(ts_ex)
        res_ex = price_from_yield(ts_ex, "0.075", schedule=sched)
        add_check("Ex-Coupon Negative Accrued", res_ex.is_ex_coupon and res_ex.accrued_exact < ZERO, f"accrued={res_ex.accrued_rounded}")
        add_check("Aug 15 Holiday Rolls to Business Day", sched.calendar.is_business_day(sched.periods[-1].payment_date) and sched.periods[-1].payment_date > date(2026, 8, 15), f"pay_date={sched.periods[-1].payment_date}")

    elif challenge_id == "adversarial":
        logs.append("Stressing solver on negative yield, distressed 150%, 100Y bond, and bad schema...")
        ts_std = parse_term_sheet_dict({
            "instrument_id": "CHAL-ADV-01",
            "issue_date": "2025-01-15",
            "maturity_date": "2035-01-15",
            "settlement": {"settlement_date": "2025-01-15"},
            "coupon": {"type": "fixed", "rate": "0.07", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
        })
        p_neg = price_from_yield(ts_std, "-0.05")
        s_neg = yield_from_price(ts_std, p_neg.clean_price_exact)
        add_check("Negative Yield (-5.00%) Round-Trip", abs(s_neg.ytm_exact - Decimal("-0.05")) < Decimal("1E-10"), f"clean={p_neg.clean_price_rounded}")

        p_dis = price_from_yield(ts_std, "1.50")
        s_dis = yield_from_price(ts_std, p_dis.clean_price_exact)
        add_check("Distressed Yield (+150%) Round-Trip", abs(s_dis.ytm_exact - Decimal("1.50")) < Decimal("1E-10"), f"clean={p_dis.clean_price_rounded}")

        ts_100 = parse_term_sheet_dict({
            "instrument_id": "CHAL-100Y",
            "issue_date": "2025-01-15",
            "maturity_date": "2125-01-15",
            "settlement": {"settlement_date": "2025-01-15"},
            "coupon": {"type": "fixed", "rate": "0.065", "frequency": "semi_annual", "day_count": "30/360_US"},
        })
        r_100 = price_from_yield(ts_100, "0.068")
        add_check("100-Year Bond (200 Periods)", len(r_100.cash_flows) == 200, f"clean={r_100.clean_price_rounded}")

        rejected = False
        try:
            parse_term_sheet_dict({"instrument_id": "BAD", "issue_date": "2026-01-01", "maturity_date": "2024-01-01", "settlement": {"settlement_date": "2025-01-01"}})
        except TermSheetValidationError:
            rejected = True
        add_check("Malformed Dates Cleanly Rejected", rejected, "TermSheetValidationError raised")

    elif challenge_id == "throughput":
        logs.append("Running 50,000-bond Int64 fixed-point pricing + YTM challenge...")
        n = 50_000
        m = 17
        rng = np.random.default_rng(99)
        times = np.broadcast_to(np.linspace(0.5, 8.5, m), (n, m)).copy()
        cf_fp = np.full((n, m), int(3.59 * FP_SCALE), dtype=np.int64)
        cf_fp[:, -1] += 100 * FP_SCALE
        batch = BatchScheduleMatrix(
            cf_fp, times, np.full(n, int(1.5 * FP_SCALE), dtype=np.int64),
            np.full(n, 2, dtype=np.int64), parse_term_sheet_dict({"instrument_id": "T", "issue_date": "2024-01-15", "maturity_date": "2034-01-15", "settlement": {"settlement_date": "2025-01-15"}}).pricing_conventions.yield_compounding,
        )
        y_arr = rng.uniform(0.05, 0.11, size=n)
        _ = batch_price_from_yield(batch, y_arr)

        t_p0 = time.perf_counter()
        out_p = batch_price_from_yield(batch, y_arr)
        dt_p = time.perf_counter() - t_p0
        bpm_p = (n / dt_p) * 60.0

        t_y0 = time.perf_counter()
        out_y = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)
        dt_y = time.perf_counter() - t_y0
        bpm_y = (n / dt_y) * 60.0

        max_y_err = float(np.max(np.abs(out_y.yields - y_arr)))
        add_check("Pricing Throughput > 1M bonds/min", bpm_p > 1_000_000, f"{bpm_p:,.0f} bonds/min ({dt_p*1000:.2f}ms)")
        add_check("YTM Solver Throughput > 1M bonds/min", bpm_y > 1_000_000, f"{bpm_y:,.0f} bonds/min ({dt_y*1000:.2f}ms)")
        add_check("50k Round-Trip YTM Parity (< 1e-7)", max_y_err < 1e-7, f"max_err={max_y_err:.2e}")

    elif challenge_id == "parity":
        logs.append("Executing Decimal(prec=28) vs Int64 parity audit across 6 instrument categories...")
        drift = run_drift_observatory(tolerance="1E-6")
        add_check("Zero Tolerance Violations (<= 1e-6)", drift["tolerance_violations"] == 0, f"violations={drift['tolerance_violations']}, max_err={drift['max_abs_error']}")
        add_check("Mean Abs Error < 1e-7", float(drift["mean_abs_error"]) < 1e-7, f"mean={drift['mean_abs_error']}")

    elif challenge_id == "replay":
        logs.append("Verifying Historical Replay SHA-256 bit-identity and legacy-engine distinction...")
        snaps = GLOBAL_TIME_MACHINE.list_snapshots()
        newest = snaps[0]
        oldest = snaps[-1]
        rep_cur = GLOBAL_TIME_MACHINE.replay_snapshot(newest["snapshot_id"], mode="current")
        rep_old = GLOBAL_TIME_MACHINE.replay_snapshot(oldest["snapshot_id"], mode="original")
        add_check("Active Snapshot Bit-Identical Replay", rep_cur["reproduced_exact"] is True, f"hash={rep_cur['recalculated_output_hash']}")
        add_check("Legacy Binary Honestly Flagged Unavailable", rep_old["reproduced_exact"] is False, f"v{rep_old['original_engine_version']} != v{rep_old['current_engine_version']}")
    else:
        raise ValueError(f"Unknown challenge_id '{challenge_id}'")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "challenge_id": challenge_id,
        "passed": all(c["passed"] for c in checks),
        "checks_passed": sum(1 for c in checks if c["passed"]),
        "checks_total": len(checks),
        "execution_ms": elapsed_ms,
        "checks": checks,
        "logs": logs,
    }

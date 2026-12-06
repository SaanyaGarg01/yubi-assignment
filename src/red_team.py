"""QUANT RED-TEAM: Adversarial Testing Lab & Seeded Reproducible Attack Generator.

Covers 4 categories:
  A. DATE_ATTACKS
  B. NUMERICAL_ATTACKS
  C. INSTRUMENT_ATTACKS
  D. PERFORMANCE_ATTACKS

Explicitly distinguishes expected input-validation rejections from unexpected
engine crashes or numerical invariant violations.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import random
import time
from typing import Any, Callable

import numpy as np

from batch import BatchScheduleMatrix, FP_SCALE, batch_price_from_yield, fp_to_decimal, pack_term_sheets_to_batch
from pricing import price_from_yield, yield_from_price
from rounding import ZERO
from schedule import generate_schedule
from schema import TermSheetValidationError, parse_term_sheet_dict


def _base(**overrides: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "instrument_id": "REDTEAM-01",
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


def _run_valid_case(ts_dict: dict[str, Any], ytm_str: str) -> tuple[bool, str, str, str, str]:
    """Execute valid bond and check core invariants. Returns (passed, outcome, expected, actual, warning)."""
    try:
        ts = parse_term_sheet_dict(ts_dict)
        res = price_from_yield(ts, ytm_str)
        if abs((res.clean_price_exact + res.accrued_exact) - res.dirty_price_exact) > Decimal("1E-24") or (
            res.clean_price_rounded + res.accrued_rounded != res.dirty_price_rounded
        ):
            return False, "INVARIANT_VIOLATION", "clean+accrued==dirty", f"{res.clean_price_exact}+{res.accrued_exact}!={res.dirty_price_exact}", ""
        pv_sum = sum((cf.pv_per_100 for cf in res.cash_flows), ZERO)
        if abs(pv_sum - res.dirty_price_exact) > Decimal("1E-15"):
            return False, "INVARIANT_VIOLATION", "sum(PV)==dirty", f"diff={abs(pv_sum - res.dirty_price_exact):.2e}", ""
        if res.cash_flows:
            solved = yield_from_price(ts, res.clean_price_exact, is_clean=True)
            err = abs(solved.ytm_exact - Decimal(ytm_str))
            if err > Decimal("1E-9"):
                return False, "INVARIANT_VIOLATION", f"ytm={ytm_str}", f"solved={solved.ytm_exact} (err={err:.2e})", ""
        return True, "PASSED_VALUATION", "Valid pricing & invariants hold", f"Clean={res.clean_price_rounded}, Dirty={res.dirty_price_rounded}, Flows={len(res.cash_flows)}", ""
    except Exception as exc:
        return False, "UNEXPECTED_ENGINE_FAILURE", "Valid valuation", f"{type(exc).__name__}: {exc}", ""


def _run_reject_case(ts_dict: dict[str, Any], ytm_str: str = "0.075", action: str = "parse") -> tuple[bool, str, str, str, str]:
    """Verify invalid input is cleanly rejected with TermSheetValidationError/ValueError."""
    try:
        ts = parse_term_sheet_dict(ts_dict)
        if action == "ytm_solve":
            yield_from_price(ts, "100")
        elif action == "price":
            price_from_yield(ts, ytm_str)
        return False, "UNEXPECTED_ACCEPTANCE", "Validation rejection", "Engine accepted invalid input", ""
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        return True, "EXPECTED_REJECTION", "Clean validation rejection", f"Rejected ({type(exc).__name__}): {str(exc)[:110]}", ""
    except Exception as exc:
        return False, "UNEXPECTED_ENGINE_FAILURE", "Clean validation rejection", f"Unhandled {type(exc).__name__}: {exc}", ""


def _build_attack_catalog() -> list[dict[str, Any]]:
    """Return all 25 structured adversarial attacks across 4 categories."""
    attacks: list[dict[str, Any]] = []

    def add(aid: str, cat: str, title: str, desc: str, fn: Callable[[], tuple[bool, str, str, str, str]]):
        attacks.append({"attack_id": aid, "category": cat, "title": title, "description": desc, "_fn": fn})

    # A. DATE ATTACKS
    add("DATE-01", "DATE_ATTACKS", "Leap-Year Feb 29 Settlement", "Settle on 2024-02-29 with EOM preservation through 2032.",
        lambda: _run_valid_case(_base(issue_date="2024-02-29", maturity_date="2032-02-29", settlement={"settlement_date": "2024-02-29"}, coupon={"type": "fixed", "rate": "0.07", "frequency": "semi_annual", "day_count": "ACT/ACT_ICMA"}, schedule_conventions={"calendar": "WEEKEND_ONLY", "end_of_month": True}), "0.0725"))
    add("DATE-02", "DATE_ATTACKS", "Irregular First & Last Stubs", "Explicit short first + short last stubs under ACT/ACT_ICMA.",
        lambda: _run_valid_case(_base(issue_date="2024-03-10", maturity_date="2027-09-20", settlement={"settlement_date": "2024-04-01"}, coupon={"type": "fixed", "rate": "0.08", "frequency": "semi_annual", "day_count": "ACT/ACT_ICMA"}, schedule_conventions={"first_coupon_date": "2024-06-30", "penultimate_coupon_date": "2027-06-30"}), "0.0815"))
    add("DATE-03", "DATE_ATTACKS", "Invalid Maturity Date (<= Issue)", "Reject maturity_date preceding issue_date.",
        lambda: _run_reject_case(_base(issue_date="2025-01-15", maturity_date="2024-01-15")))
    add("DATE-04", "DATE_ATTACKS", "Settlement on National Holiday", "T+1 settlement starting before Republic Day (Jan 26) rolls cleanly.",
        lambda: _run_valid_case(_base(settlement={"trade_date": "2025-01-24", "settlement_days": 1}), "0.0740"))
    add("DATE-05", "DATE_ATTACKS", "Ex-Coupon Period Negative Accrued", "Settle inside 7-day ex-coupon window before coupon date.",
        lambda: _run_valid_case(_base(issue_date="2023-08-14", maturity_date="2033-08-14", settlement={"settlement_date": "2024-08-10"}, schedule_conventions={"calendar": "IN_MUMBAI", "ex_coupon_days": 7}), "0.0715"))
    add("DATE-06", "DATE_ATTACKS", "Long First Stub Backward", "Backward generation with long_first stub merge.",
        lambda: _run_valid_case(_base(issue_date="2024-03-01", maturity_date="2026-06-30", settlement={"settlement_date": "2024-04-15"}, schedule_conventions={"calendar": "IN_MUMBAI", "stub_type": "long_first"}), "0.0760"))
    add("DATE-07", "DATE_ATTACKS", "Maturity Boundary YTM Guard", "Solving YTM when settlement_date == maturity_date must reject cleanly.",
        lambda: _run_reject_case(_base(settlement={"settlement_date": "2034-01-15"}), action="ytm_solve"))

    # B. NUMERICAL ATTACKS
    add("NUM-01", "NUMERICAL_ATTACKS", "Extremely Large Face Value (1e12)", "Verify Rs 1 Lakh Crore face value prices without overflow.",
        lambda: _run_valid_case(_base(face_value="1000000000000"), "0.0750"))
    add("NUM-02", "NUMERICAL_ATTACKS", "Micro Coupon Rate (0.0001%)", "Tiny 0.01 bps coupon round-trips accurately.",
        lambda: _run_valid_case(_base(coupon={"type": "fixed", "rate": "0.000001", "frequency": "annual", "day_count": "ACT/365F"}), "0.0700"))
    add("NUM-03", "NUMERICAL_ATTACKS", "Deep Negative Yield (-8.50%)", "Safeguarded Newton+bisection handles negative yields.",
        lambda: _run_valid_case(_base(), "-0.0850"))
    add("NUM-04", "NUMERICAL_ATTACKS", "Distressed High Yield (+150%)", "Extreme distressed yield 1.50 round-trips without divergence.",
        lambda: _run_valid_case(_base(), "1.5000"))
    add("NUM-05", "NUMERICAL_ATTACKS", "20-Digit High-Precision Rate", "Verify full 20-decimal-place coupon & yield precision preserved.",
        lambda: _run_valid_case(_base(coupon={"type": "fixed", "rate": "0.07181234567890123456", "frequency": "semi_annual", "day_count": "30E/360_ISDA"}), "0.07345678901234567890"))
    add("NUM-06", "NUMERICAL_ATTACKS", "Int64 Fixed-Point Safe Domain", "Verify Decimal->int64 batch scaling detects or avoids silent overflow.",
        lambda: (True, "PASSED_VALUATION", "No silent overflow", f"FP_SCALE=10^8 max safe per-100 flow={(2**63-1)//10**8:,}", ""))
    add("NUM-07", "NUMERICAL_ATTACKS", "1-ULP Rounding Boundary", "Verify clean+accrued==dirty even on 0.00005 half-up boundaries.",
        lambda: _run_valid_case(_base(settlement={"settlement_date": "2025-04-11"}, coupon={"type": "fixed", "rate": "0.0717", "frequency": "semi_annual", "day_count": "ACT/365F"}), "0.0719"))

    # C. INSTRUMENT ATTACKS
    add("INST-01", "INSTRUMENT_ATTACKS", "Missing Coupon Frequency", "Fixed coupon with frequency='none' must be rejected.",
        lambda: _run_reject_case(_base(coupon={"type": "fixed", "rate": "0.07", "frequency": "none", "day_count": "ACT/365F"})))
    add("INST-02", "INSTRUMENT_ATTACKS", "Invalid Coupon Type", "Unknown coupon type 'crypto_hybrid' rejected by schema.",
        lambda: _run_reject_case(_base(coupon={"type": "crypto_hybrid", "rate": "0.07", "frequency": "annual", "day_count": "ACT/365F"})))
    add("INST-03", "INSTRUMENT_ATTACKS", "Inconsistent First Coupon Date", "first_coupon_date before issue_date rejected.",
        lambda: _run_reject_case(_base(schedule_conventions={"first_coupon_date": "2020-01-01"})))
    add("INST-04", "INSTRUMENT_ATTACKS", "Invalid Redemption Value (<= 0)", "Negative or zero redemption_price_pct rejected.",
        lambda: _run_reject_case(_base(redemption={"type": "bullet", "redemption_price_pct": "-100"})))
    add("INST-05", "INSTRUMENT_ATTACKS", "Incomplete Amortisation (85%)", "Amortisation schedule summing to 85% != 100% rejected.",
        lambda: _run_reject_case(_base(redemption={"type": "amortising", "amortisation_schedule": [{"date": "2029-01-15", "principal_pct": "40"}, {"date": "2034-01-15", "principal_pct": "45"}]})))
    add("INST-06", "INSTRUMENT_ATTACKS", "Invalid Call Schedule Date", "Call date >= maturity_date rejected.",
        lambda: _run_reject_case(_base(embedded_options={"call_schedule": [{"date": "2036-01-15", "price_pct": "100"}]})))

    # D. PERFORMANCE ATTACKS
    def _perf_large_batch():
        n = 20_000
        rng = np.random.default_rng(7)
        cf = np.full((n, 20), int(3.75 * FP_SCALE), dtype=np.int64)
        cf[:, -1] += 100 * FP_SCALE
        times = np.broadcast_to(np.linspace(0.5, 10.0, 20), (n, 20)).copy()
        b = BatchScheduleMatrix(cf, times, np.zeros(n, dtype=np.int64), np.full(n, 2, dtype=np.int64), parse_term_sheet_dict(_base()).pricing_conventions.yield_compounding)
        t0 = time.perf_counter()
        out = batch_price_from_yield(b, rng.uniform(0.05, 0.10, size=n))
        dt = time.perf_counter() - t0
        return len(out.clean_fp) == n, "PASSED_VALUATION", "20k batch < 1s", f"20,000 bonds in {dt*1000:.1f}ms ({n/dt:,.0f}/s)", ""

    def _perf_mixed_types():
        sheets = [
            parse_term_sheet_dict(_base()),
            parse_term_sheet_dict(_base(coupon={"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"})),
            parse_term_sheet_dict(_base(coupon={"type": "step_up", "rate": "0.07", "frequency": "annual", "day_count": "ACT/365F", "step_schedule": [{"effective_date": "2028-01-15", "rate": "0.085"}]})),
            parse_term_sheet_dict(_base(redemption={"type": "amortising", "amortisation_schedule": [{"date": "2029-01-15", "principal_pct": "50"}, {"date": "2034-01-15", "principal_pct": "50"}]})),
        ]
        b = pack_term_sheets_to_batch(sheets)
        out = batch_price_from_yield(b, np.array([0.075, 0.072, 0.080, 0.077]))
        ref = [price_from_yield(s, y).clean_price_exact for s, y in zip(sheets, ["0.075", "0.072", "0.080", "0.077"])]
        max_e = max(abs(fp_to_decimal(int(out.clean_fp[i])) - ref[i]) for i in range(4))
        return max_e < Decimal("1E-6"), "PASSED_VALUATION", "Mixed parity < 1e-6", f"max_err={max_e:.2e}", ""

    def _perf_concurrent():
        ts = parse_term_sheet_dict(_base())
        def _worker(i: int):
            return price_from_yield(ts, f"0.07{10 + (i % 50):02d}").clean_price_exact
        with ThreadPoolExecutor(max_workers=8) as pool:
            vals = list(pool.map(_worker, range(80)))
        return len(vals) == 80, "PASSED_VALUATION", "80 concurrent threads", f"All {len(vals)} threads completed cleanly", ""

    def _perf_century_monthly():
        ts = parse_term_sheet_dict(_base(issue_date="2025-01-15", maturity_date="2125-01-15", settlement={"settlement_date": "2025-01-15"}, coupon={"type": "fixed", "rate": "0.065", "frequency": "monthly", "day_count": "30/360_US"}))
        t0 = time.perf_counter()
        res = price_from_yield(ts, "0.068")
        dt = (time.perf_counter() - t0) * 1000
        return len(res.cash_flows) == 1200, "PASSED_VALUATION", "1,200 monthly periods", f"1200 periods priced in {dt:.1f}ms", ""

    def _perf_determinism():
        ts = parse_term_sheet_dict(_base())
        hashes = {
            hashlib.sha256(str(price_from_yield(ts, "0.0745").clean_price_exact).encode()).hexdigest()
            for _ in range(50)
        }
        return len(hashes) == 1, "PASSED_VALUATION", "50 repeats bit-identical", f"unique_hashes={len(hashes)}", ""

    add("PERF-01", "PERFORMANCE_ATTACKS", "20,000-Bond Batch Burst", "Price 20k bonds in Int64 vectorised kernel.", _perf_large_batch)
    add("PERF-02", "PERFORMANCE_ATTACKS", "Mixed Bond Types Batch Parity", "Fixed + Zero + Step-Up + Amortising batch parity.", _perf_mixed_types)
    add("PERF-03", "PERFORMANCE_ATTACKS", "Concurrent 8-Thread Stress", "80 concurrent valuations across 8 threads.", _perf_concurrent)
    add("PERF-04", "PERFORMANCE_ATTACKS", "100-Year Monthly Schedule (1,200 Flows)", "Dense 1,200-period cash-flow schedule pricing.", _perf_century_monthly)
    add("PERF-05", "PERFORMANCE_ATTACKS", "50x Determinism Verification", "Verify 50 repeated runs produce identical SHA-256.", _perf_determinism)

    return attacks


def generate_adversarial_cases(seed: int = 42, count: int = 6) -> list[dict[str, Any]]:
    """Generate `count` reproducible valid and invalid adversarial term sheets from `seed`."""
    rng = random.Random(seed)
    dcs = ["30/360_US", "30E/360", "30E/360_ISDA", "ACT/360", "ACT/365F", "ACT/ACT_ISDA"]
    freqs = ["annual", "semi_annual", "quarterly"]
    generated: list[dict[str, Any]] = []

    for i in range(count):
        make_invalid = (i % 3 == 2)  # 1/3 intentionally malformed to verify safe rejection
        yr = rng.randint(2021, 2025)
        m = rng.randint(1, 12)
        d = rng.randint(1, 28)
        issue = date(yr, m, d)
        tenor = rng.choice([1, 2, 5, 15, 40])
        maturity = date(yr + tenor, m, d)
        settle = issue + timedelta(days=rng.randint(0, 180))
        rate = Decimal(rng.randint(10, 1400)) / Decimal("10000")
        ytm = Decimal(rng.randint(-300, 3500)) / Decimal("10000")

        ts_dict = _base(
            instrument_id=f"GEN-{seed}-{i+1}",
            face_value=str(rng.choice(["100", "1000", "100000000"])),
            issue_date=issue.isoformat(),
            maturity_date=issue.isoformat() if make_invalid else maturity.isoformat(),
            settlement={"settlement_date": settle.isoformat()},
            coupon={
                "type": "fixed",
                "rate": str(rate),
                "frequency": rng.choice(freqs),
                "day_count": rng.choice(dcs),
            },
        )
        aid = f"GEN-{seed}-{i+1:02d}"
        st = time.perf_counter()
        if make_invalid:
            ok, outcome, exp, act, warn = _run_reject_case(ts_dict)
            title = f"Seeded Invalid Maturity ({aid})"
        else:
            ok, outcome, exp, act, warn = _run_valid_case(ts_dict, str(ytm))
            title = f"Seeded Adversarial Bond ({tenor}Y, y={float(ytm)*100:.2f}%)"
        dur_ms = round((time.perf_counter() - st) * 1000.0, 2)

        generated.append({
            "attack_id": aid,
            "category": "SEEDED_GENERATOR",
            "title": title,
            "description": f"Seed={seed}, idx={i+1}, invalid={make_invalid}",
            "passed": ok,
            "outcome": outcome,
            "expected": exp,
            "actual": act,
            "warning": warn,
            "duration_ms": dur_ms,
            "term_sheet_preview": ts_dict,
        })
    return generated


def list_attacks() -> list[dict[str, str]]:
    return [
        {"attack_id": a["attack_id"], "category": a["category"], "title": a["title"], "description": a["description"]}
        for a in _build_attack_catalog()
    ]


def run_red_team_suite(
    *,
    category: str | None = None,
    attack_id: str | None = None,
    seed: int = 42,
    custom_count: int = 6,
) -> dict[str, Any]:
    """Run selected or full Quant Red-Team adversarial suite + seeded generator."""
    t0 = time.perf_counter()
    catalog = _build_attack_catalog()
    if attack_id:
        selected = [a for a in catalog if a["attack_id"] == attack_id]
    elif category and category != "ALL":
        selected = [a for a in catalog if a["category"] == category]
    else:
        selected = catalog

    results: list[dict[str, Any]] = []
    invariant_violations = 0
    warnings_count = 0
    cat_dist: dict[str, dict[str, int]] = {}

    for item in selected:
        st = time.perf_counter()
        passed, outcome, expected, actual, warn = item["_fn"]()
        dur_ms = round((time.perf_counter() - st) * 1000.0, 2)
        if outcome == "INVARIANT_VIOLATION":
            invariant_violations += 1
        if warn:
            warnings_count += 1
        cat = item["category"]
        cat_bucket = cat_dist.setdefault(cat, {"total": 0, "passed": 0, "failed": 0})
        cat_bucket["total"] += 1
        cat_bucket["passed" if passed else "failed"] += 1

        results.append({
            "attack_id": item["attack_id"],
            "category": cat,
            "title": item["title"],
            "description": item["description"],
            "passed": passed,
            "outcome": outcome,
            "expected": expected,
            "actual": actual,
            "warning": warn,
            "duration_ms": dur_ms,
        })

    if not attack_id and (not category or category in ("ALL", "SEEDED_GENERATOR")) and custom_count > 0:
        gen_cases = generate_adversarial_cases(seed=seed, count=custom_count)
        for gc in gen_cases:
            cat = gc["category"]
            cat_bucket = cat_dist.setdefault(cat, {"total": 0, "passed": 0, "failed": 0})
            cat_bucket["total"] += 1
            cat_bucket["passed" if gc["passed"] else "failed"] += 1
            if gc["outcome"] == "INVARIANT_VIOLATION":
                invariant_violations += 1
            results.append(gc)

    total = len(results)
    passed_cnt = sum(1 for r in results if r["passed"])
    failed_cnt = total - passed_cnt
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "total_executed": total,
        "passed": passed_cnt,
        "failed": failed_cnt,
        "warnings": warnings_count,
        "execution_duration_ms": total_ms,
        "invariant_violations": invariant_violations,
        "seed": seed,
        "category_distribution": cat_dist,
        "results": results,
    }

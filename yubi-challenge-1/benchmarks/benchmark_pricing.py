"""Latency (p50/p95/p99) and throughput benchmarks: Naive Decimal vs Vectorised Fixed-Point."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time

import numpy as np

# Allow running directly as `python benchmarks/benchmark_pricing.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from batch import (
    BatchScheduleMatrix,
    FP_SCALE,
    batch_price_from_yield,
    batch_yield_from_price,
)
from pricing import price_from_yield, yield_from_price
from schedule import generate_schedule
from schema import YieldCompounding, parse_term_sheet_dict


def _make_sample_bond() -> dict:
    return {
        "instrument_id": "BENCH-GSEC-10Y",
        "face_value": "1000",
        "issue_date": "2023-08-14",
        "maturity_date": "2033-08-14",
        "settlement": {"settlement_date": "2025-02-11"},
        "coupon": {
            "type": "fixed",
            "rate": "0.0718",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    }


def _percentiles_us(latencies_ns: list[int]) -> dict[str, float]:
    s = sorted(latencies_ns)
    n = len(s)
    return {
        "p50_us": round(s[int(0.50 * (n - 1))] / 1_000.0, 2),
        "p95_us": round(s[int(0.95 * (n - 1))] / 1_000.0, 2),
        "p99_us": round(s[int(0.99 * (n - 1))] / 1_000.0, 2),
        "mean_us": round(statistics.mean(s) / 1_000.0, 2),
    }


def run_benchmarks(n_single: int = 500, n_naive: int = 2000, n_batch: int = 100_000) -> dict:
    ts = parse_term_sheet_dict(_make_sample_bond())
    sched = generate_schedule(ts)

    # 1. Single-bond Decimal path latency (price_from_yield + yield_from_price)
    p_lats: list[int] = []
    y_lats: list[int] = []
    for i in range(n_single):
        y_str = f"0.07{10 + (i % 80):02d}"
        t0 = time.perf_counter_ns()
        res = price_from_yield(ts, y_str, schedule=sched)
        t1 = time.perf_counter_ns()
        yield_from_price(ts, res.clean_price_exact, schedule=sched)
        t2 = time.perf_counter_ns()
        p_lats.append(t1 - t0)
        y_lats.append(t2 - t1)

    # 2. Naive pure-Python Decimal batch baseline (no vectorisation)
    t_naive_start = time.perf_counter()
    for i in range(n_naive):
        price_from_yield(ts, Decimal("0.065") + Decimal(i % 200) * Decimal("0.0001"), schedule=sched)
    naive_elapsed = time.perf_counter() - t_naive_start
    naive_bonds_per_min = (n_naive / naive_elapsed) * 60.0

    # 3. Vectorised fixed-point NumPy batch path (N=100,000 bonds x 17 periods)
    rng = np.random.default_rng(42)
    m_periods = 17
    base_times = np.linspace(0.5, 8.5, m_periods, dtype=np.float64)
    times = np.broadcast_to(base_times, (n_batch, m_periods)).copy()
    coupons = rng.integers(500, 1100, size=(n_batch, 1), dtype=np.int64) * (FP_SCALE // 20000)
    cf_fp = np.repeat(coupons, m_periods, axis=1)
    cf_fp[:, -1] += 100 * FP_SCALE
    accrued_fp = np.full(n_batch, int(1.75 * FP_SCALE), dtype=np.int64)
    freqs = np.full(n_batch, 2, dtype=np.int64)
    batch = BatchScheduleMatrix(
        cashflows_fp=cf_fp,
        times=times,
        accrued_fp=accrued_fp,
        freqs=freqs,
        compounding=YieldCompounding.PERIODIC,
    )
    yields = rng.uniform(0.05, 0.12, size=n_batch)

    # Warm-up
    _ = batch_price_from_yield(batch, yields)

    batch_p_times: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        out_p = batch_price_from_yield(batch, yields)
        batch_p_times.append(time.perf_counter() - t0)

    best_p_s = min(batch_p_times)
    mean_p_s = statistics.mean(batch_p_times)
    vec_price_per_min = (n_batch / mean_p_s) * 60.0

    t0 = time.perf_counter()
    _ = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)
    ytm_elapsed = time.perf_counter() - t0
    vec_ytm_per_min = (n_batch / ytm_elapsed) * 60.0

    return {
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
            "cpu_count": os.cpu_count(),
            "numpy": np.__version__,
        },
        "single_decimal_price_from_yield": _percentiles_us(p_lats),
        "single_decimal_yield_from_price": _percentiles_us(y_lats),
        "naive_decimal_loop": {
            "n_bonds": n_naive,
            "elapsed_s": round(naive_elapsed, 4),
            "throughput_bonds_per_min": round(naive_bonds_per_min, 0),
        },
        "vectorised_fixed_point_price": {
            "n_bonds": n_batch,
            "periods_per_bond": m_periods,
            "mean_elapsed_s": round(mean_p_s, 4),
            "best_elapsed_s": round(best_p_s, 4),
            "effective_ns_per_bond": round((mean_p_s / n_batch) * 1e9, 1),
            "throughput_bonds_per_min": round(vec_price_per_min, 0),
            "speedup_vs_naive": round(vec_price_per_min / naive_bonds_per_min, 1),
        },
        "vectorised_fixed_point_ytm": {
            "n_bonds": n_batch,
            "elapsed_s": round(ytm_elapsed, 4),
            "effective_ns_per_bond": round((ytm_elapsed / n_batch) * 1e9, 1),
            "throughput_bonds_per_min": round(vec_ytm_per_min, 0),
        },
    }


if __name__ == "__main__":
    results = run_benchmarks()
    print(json.dumps(results, indent=2))

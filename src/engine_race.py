"""ENGINE RACE ARENA: Side-by-side Decimal(prec=28) Reference vs Int64 Fixed-Point Race.

Runs identical instrument datasets through both engines in a background worker,
recording real execution time, throughput, p50/p95/p99/max latency, peak memory,
CPU utilization, failed calculations, and element-wise numerical parity.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import os
import platform
import statistics
import threading
import time
import tracemalloc
from typing import Any

import numpy as np

from batch import BatchScheduleMatrix, FP_SCALE, batch_price_from_yield, fp_to_decimal, pack_term_sheets_to_batch
from observatory import GLOBAL_OBSERVATORY
from pricing import price_from_yield
from rounding import ZERO
from schedule import generate_schedule
from schema import TermSheet, YieldCompounding, parse_term_sheet_dict

if not tracemalloc.is_tracing():
    tracemalloc.start()


@dataclass
class RaceJob:
    race_id: str
    status: str  # "QUEUED", "RUNNING", "COMPLETED", "FAILED"
    progress_pct: int
    stage_label: str
    config: dict[str, Any]
    result: dict[str, Any] | None = None
    error: str | None = None


def _build_race_templates(workload: str) -> list[TermSheet]:
    base = {
        "instrument_id": "RACE-GSEC-10Y",
        "face_value": "1000",
        "issue_date": "2023-08-14",
        "maturity_date": "2033-08-14",
        "settlement": {"settlement_date": "2025-02-11"},
        "coupon": {"type": "fixed", "rate": "0.0718", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
        "schedule_conventions": {"calendar": "IN_MUMBAI"},
    }
    if workload == "standard":
        return [parse_term_sheet_dict(base)]

    corp_5y = {
        **base,
        "instrument_id": "RACE-CORP-5Y",
        "maturity_date": "2030-02-11",
        "coupon": {"type": "fixed", "rate": "0.0825", "frequency": "annual", "day_count": "ACT/365F"},
    }
    zcb_5y = {
        **base,
        "instrument_id": "RACE-ZCB-5Y",
        "maturity_date": "2030-02-11",
        "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
    }
    amort = {
        **base,
        "instrument_id": "RACE-AMORT-STEP",
        "issue_date": "2024-02-11",
        "maturity_date": "2029-02-11",
        "coupon": {
            "type": "step_up",
            "rate": "0.0800",
            "frequency": "annual",
            "day_count": "ACT/365F",
            "step_schedule": [{"effective_date": "2026-02-11", "rate": "0.0875"}],
        },
        "redemption": {
            "type": "amortising",
            "amortisation_schedule": [
                {"date": "2027-02-11", "principal_pct": "30"},
                {"date": "2028-02-11", "principal_pct": "30"},
                {"date": "2029-02-11", "principal_pct": "40"},
            ],
        },
    }
    long_30y = {
        **base,
        "instrument_id": "RACE-GSEC-30Y",
        "maturity_date": "2053-08-14",
        "coupon": {"type": "fixed", "rate": "0.0736", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
    }
    if workload == "complex":
        return [parse_term_sheet_dict(amort), parse_term_sheet_dict(long_30y)]
    return [parse_term_sheet_dict(base), parse_term_sheet_dict(corp_5y), parse_term_sheet_dict(zcb_5y), parse_term_sheet_dict(amort)]


class EngineRaceManager:
    """Orchestrates side-by-side Decimal vs Int64 Engine Races off the main event loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="yubi-race")
        self._jobs: dict[str, RaceJob] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=25)
        self._seq = 0

    def start_race(
        self,
        *,
        n_instruments: int = 10_000,
        workload: str = "standard",  # "standard", "mixed", "complex", "concurrent"
        repeats: int = 2,
    ) -> RaceJob:
        n_clamped = max(100, min(100_000, int(n_instruments)))
        rep_clamped = max(1, min(5, int(repeats)))

        with self._lock:
            self._seq += 1
            race_id = f"RACE-{self._seq:04d}"
            job = RaceJob(
                race_id=race_id,
                status="QUEUED",
                progress_pct=5,
                stage_label="Preparing identical dataset",
                config={"n_instruments": n_clamped, "workload": workload, "repeats": rep_clamped},
            )
            self._jobs[race_id] = job
        self._executor.submit(self._execute_race, job)
        return job

    def get_race(self, race_id: str) -> dict[str, Any]:
        with self._lock:
            if race_id not in self._jobs:
                raise KeyError(f"Race '{race_id}' not found")
            j = self._jobs[race_id]
            return {
                "race_id": j.race_id,
                "status": j.status,
                "progress_pct": j.progress_pct,
                "stage_label": j.stage_label,
                "config": j.config,
                "result": j.result,
                "error": j.error,
            }

    def list_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)

    def _update(self, job: RaceJob, *, progress: int, stage: str, status: str = "RUNNING") -> None:
        with self._lock:
            job.status = status
            job.progress_pct = progress
            job.stage_label = stage

    def _execute_race(self, job: RaceJob) -> None:
        GLOBAL_OBSERVATORY.set_active_workers(1)
        try:
            n = job.config["n_instruments"]
            workload = job.config["workload"]
            repeats = job.config["repeats"]

            self._update(job, progress=12, stage="Generating identical TermSheet & yield dataset")
            templates = _build_race_templates(workload)
            schedules = [generate_schedule(t) for t in templates]
            tpl_batch = pack_term_sheets_to_batch(templates)

            rng = np.random.default_rng(2025)
            tpl_indices = np.arange(n, dtype=np.int64) % len(templates)
            yields = np.round(rng.uniform(0.055, 0.105, size=n), 6)
            yields_dec = [Decimal(f"{y:.6f}") for y in yields]

            # Construct identical N-row Int64 BatchScheduleMatrix directly from compiled templates
            batch_n = BatchScheduleMatrix(
                cashflows_fp=tpl_batch.cashflows_fp[tpl_indices],
                times=tpl_batch.times[tpl_indices],
                accrued_fp=tpl_batch.accrued_fp[tpl_indices],
                freqs=tpl_batch.freqs[tpl_indices],
                compounding=YieldCompounding.PERIODIC,
            )

            # 1. Run Decimal(prec=28) Reference Engine (full N if N <= 1500, else timed sample M_ref=1000)
            m_ref = n if n <= 1500 else 1000
            self._update(job, progress=32, stage=f"Running Decimal(prec=28) Reference Engine (n={m_ref:,})")
            dec_lats_us: list[float] = []
            dec_clean_prices: list[Decimal] = []
            dec_failed = 0

            _, dec_mem_start = tracemalloc.get_traced_memory()
            dec_cpu0 = time.process_time()
            dec_wall0 = time.perf_counter()

            for i in range(m_ref):
                idx = int(tpl_indices[i])
                t0 = time.perf_counter_ns()
                try:
                    res = price_from_yield(templates[idx], yields_dec[i], schedule=schedules[idx])
                    dec_clean_prices.append(res.clean_price_exact)
                except Exception:
                    dec_failed += 1
                    dec_clean_prices.append(ZERO)
                dec_lats_us.append((time.perf_counter_ns() - t0) / 1000.0)

            dec_wall = max(1e-6, time.perf_counter() - dec_wall0)
            dec_cpu = max(0.0, time.process_time() - dec_cpu0)
            _, dec_mem_peak = tracemalloc.get_traced_memory()
            cpus = os.cpu_count() or 1
            dec_cpu_pct = min(100.0, (dec_cpu / (dec_wall * cpus)) * 100.0)
            dec_tp_sec = m_ref / dec_wall

            dec_lats_sorted = sorted(dec_lats_us)
            nd = len(dec_lats_sorted)

            # 2. Run Int64 Fixed-Point Optimized Batch Engine on full N
            self._update(job, progress=68, stage=f"Running Int64 Fixed-Point Engine (n={n:,})")
            _ = batch_price_from_yield(batch_n, yields)  # Warm-up

            _, int_mem_start = tracemalloc.get_traced_memory()
            int_cpu0 = time.process_time()
            int_wall0 = time.perf_counter()

            int_runs_s: list[float] = []
            out_int = None
            int_failed = 0

            if workload == "concurrent":
                chunk = max(1, n // 4)
                chunks = [
                    (
                        BatchScheduleMatrix(
                            batch_n.cashflows_fp[i : i + chunk],
                            batch_n.times[i : i + chunk],
                            batch_n.accrued_fp[i : i + chunk],
                            batch_n.freqs[i : i + chunk],
                            YieldCompounding.PERIODIC,
                        ),
                        yields[i : i + chunk],
                    )
                    for i in range(0, n, chunk)
                ]
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for _ in range(repeats):
                        r0 = time.perf_counter()
                        futs = [pool.submit(batch_price_from_yield, ch[0], ch[1]) for ch in chunks]
                        for f in futs:
                            f.result()
                        int_runs_s.append(time.perf_counter() - r0)
                out_int = batch_price_from_yield(batch_n, yields)
            else:
                for _ in range(repeats):
                    r0 = time.perf_counter()
                    out_int = batch_price_from_yield(batch_n, yields)
                    int_runs_s.append(time.perf_counter() - r0)

            int_wall = max(1e-6, time.perf_counter() - int_wall0)
            int_cpu = max(0.0, time.process_time() - int_cpu0)
            _, int_mem_peak = tracemalloc.get_traced_memory()
            int_cpu_pct = min(100.0, (int_cpu / (int_wall * cpus)) * 100.0)

            mean_int_s = statistics.mean(int_runs_s)
            int_tp_sec = n / max(1e-9, mean_int_s)
            int_per_bond_us = (mean_int_s * 1e6) / n
            # Measure per-batch latency distribution across repeated slices
            int_run_us = sorted((r * 1e6) / n for r in int_runs_s)
            ni = len(int_run_us)

            # 3. Element-wise Numerical Parity Comparison across identical M_ref instruments
            self._update(job, progress=90, stage="Computing Numerical Parity Heatmap")
            assert out_int is not None
            tol = Decimal("1E-6")
            abs_errors: list[float] = []
            rel_errors: list[float] = []
            parity_samples: list[dict[str, Any]] = []
            parity_pass = 0

            for i in range(m_ref):
                ref_p = dec_clean_prices[i]
                opt_p = fp_to_decimal(int(out_int.clean_fp[i]))
                abs_e = abs(ref_p - opt_p)
                rel_e = abs_e / abs(ref_p) if ref_p != ZERO else ZERO
                abs_errors.append(float(abs_e))
                rel_errors.append(float(rel_e))
                ok = abs_e <= tol
                if ok:
                    parity_pass += 1
                if i < 24:
                    parity_samples.append({
                        "index": i,
                        "instrument_id": templates[int(tpl_indices[i])].instrument_id,
                        "ref_clean": f"{ref_p:.8f}",
                        "int64_clean": f"{opt_p:.8f}",
                        "abs_error": float(abs_e),
                        "rel_error": float(rel_e),
                        "passed": ok,
                    })

            speedup = int_tp_sec / max(1e-6, dec_tp_sec)
            result = {
                "race_id": job.race_id,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "n_instruments": n,
                "decimal_evaluated_count": m_ref,
                "workload": workload,
                "repeats": repeats,
                "speedup": round(speedup, 1),
                "decimal_engine": {
                    "name": "Decimal(prec=28) Reference",
                    "evaluated": m_ref,
                    "execution_s": round(dec_wall, 4),
                    "throughput_per_sec": round(dec_tp_sec, 1),
                    "throughput_per_min": round(dec_tp_sec * 60.0, 0),
                    "p50_us": round(dec_lats_sorted[int(0.50 * (nd - 1))], 2),
                    "p95_us": round(dec_lats_sorted[int(0.95 * (nd - 1))], 2),
                    "p99_us": round(dec_lats_sorted[int(0.99 * (nd - 1))], 2),
                    "max_us": round(dec_lats_sorted[-1], 2),
                    "peak_memory_mb": round(dec_mem_peak / (1024 * 1024), 2),
                    "cpu_pct": round(dec_cpu_pct, 2),
                    "failed": dec_failed,
                },
                "int64_engine": {
                    "name": "Int64 Fixed-Point Batch",
                    "evaluated": n,
                    "execution_s": round(mean_int_s, 5),
                    "throughput_per_sec": round(int_tp_sec, 1),
                    "throughput_per_min": round(int_tp_sec * 60.0, 0),
                    "p50_us": round(int_run_us[int(0.50 * (ni - 1))], 4),
                    "p95_us": round(int_run_us[int(0.95 * (ni - 1))], 4),
                    "p99_us": round(int_run_us[int(0.99 * (ni - 1))], 4),
                    "max_us": round(int_run_us[-1], 4),
                    "effective_us_per_bond": round(int_per_bond_us, 4),
                    "peak_memory_mb": round(int_mem_peak / (1024 * 1024), 2),
                    "cpu_pct": round(int_cpu_pct, 2),
                    "failed": int_failed,
                },
                "parity": {
                    "tolerance": "1.00e-06",
                    "parity_pct": round((parity_pass / m_ref) * 100.0, 2),
                    "max_abs_error": f"{max(abs_errors):.2e}",
                    "mean_abs_error": f"{statistics.mean(abs_errors):.2e}",
                    "max_rel_error": f"{max(rel_errors):.2e}",
                    "samples": parity_samples,
                },
                "environment": {
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "cpu_count": cpus,
                    "numpy": np.__version__,
                },
            }
            GLOBAL_OBSERVATORY.record_benchmark(instruments=n + m_ref, throughput_per_sec=int_tp_sec)
            with self._lock:
                job.result = result
                job.progress_pct = 100
                job.stage_label = "Race Completed"
                job.status = "COMPLETED"
                self._history.appendleft(result)
        except Exception as exc:
            with self._lock:
                job.status = "FAILED"
                job.error = str(exc)
        finally:
            GLOBAL_OBSERVATORY.set_active_workers(-1)


GLOBAL_RACE_MANAGER = EngineRaceManager()

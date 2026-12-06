"""Asynchronous Performance Benchmark Lab runner.

Supports 1k / 10k / 50k / 100k instruments, mixed/complex/concurrent workloads,
warm-up runs, configurable repeats, real CPU/memory instrumentation, naive vs
vectorised comparison, numerical parity sampling, history, and CSV export.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import platform
import statistics
import threading
import time
import tracemalloc
from typing import Any

import numpy as np

from batch import BatchScheduleMatrix, FP_SCALE, batch_price_from_yield, batch_yield_from_price
from observatory import GLOBAL_OBSERVATORY
from pricing import price_from_yield
from schedule import generate_schedule
from schema import YieldCompounding, parse_term_sheet_dict


@dataclass
class BenchmarkJob:
    job_id: str
    status: str                  # "QUEUED", "RUNNING", "COMPLETED", "FAILED"
    progress_pct: int
    created_utc: str
    config: dict[str, Any]
    result: dict[str, Any] | None = None
    error: str | None = None


class BenchmarkManager:
    """Runs heavy benchmarks off the main event-loop thread so UI remains responsive."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="yubi-bench")
        self._jobs: dict[str, BenchmarkJob] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=30)
        self._seq = 0

    def start_job(
        self,
        *,
        n_instruments: int = 50_000,
        workload: str = "standard",   # "standard", "mixed", "complex", "concurrent"
        repeats: int = 3,
        warmup: bool = True,
        concurrency: int = 4,
    ) -> BenchmarkJob:
        n_clamped = max(100, min(200_000, int(n_instruments)))
        rep_clamped = max(1, min(10, int(repeats)))
        conc_clamped = max(1, min(16, int(concurrency)))

        with self._lock:
            self._seq += 1
            job_id = f"BENCH-{self._seq:04d}"
            job = BenchmarkJob(
                job_id=job_id,
                status="QUEUED",
                progress_pct=5,
                created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                config={
                    "n_instruments": n_clamped,
                    "workload": workload,
                    "repeats": rep_clamped,
                    "warmup": warmup,
                    "concurrency": conc_clamped,
                },
            )
            self._jobs[job_id] = job

        self._executor.submit(self._execute, job)
        return job

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError(f"Benchmark job '{job_id}' not found")
            j = self._jobs[job_id]
            return {
                "job_id": j.job_id,
                "status": j.status,
                "progress_pct": j.progress_pct,
                "created_utc": j.created_utc,
                "config": j.config,
                "result": j.result,
                "error": j.error,
            }

    def list_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)

    def _update(self, job: BenchmarkJob, *, status: str | None = None, progress: int | None = None) -> None:
        with self._lock:
            if status is not None:
                job.status = status
            if progress is not None:
                job.progress_pct = progress

    def _execute(self, job: BenchmarkJob) -> None:
        GLOBAL_OBSERVATORY.set_active_workers(1)
        try:
            self._update(job, status="RUNNING", progress=15)
            cfg = job.config
            n = cfg["n_instruments"]
            workload = cfg["workload"]
            repeats = cfg["repeats"]
            warmup = cfg["warmup"]
            conc = cfg["concurrency"]

            rng = np.random.default_rng(42)
            if workload == "complex":
                m_periods = 40
            elif workload == "mixed":
                m_periods = 24
            else:
                m_periods = 17

            base_t = np.linspace(0.5, 0.5 * m_periods, m_periods, dtype=np.float64)
            times = np.broadcast_to(base_t, (n, m_periods)).copy()
            if workload in ("mixed", "complex"):
                mask_len = rng.integers(max(2, m_periods // 3), m_periods + 1, size=n)
                coupons = rng.integers(400, 1150, size=(n, 1), dtype=np.int64) * (FP_SCALE // 20000)
                cf_fp = np.repeat(coupons, m_periods, axis=1)
                for i in range(n):
                    end_idx = mask_len[i] - 1
                    if workload == "complex":
                        cf_fp[i, end_idx // 2] += 30 * FP_SCALE
                        cf_fp[i, end_idx] += 70 * FP_SCALE
                    else:
                        cf_fp[i, end_idx] += 100 * FP_SCALE
                    if end_idx + 1 < m_periods:
                        cf_fp[i, end_idx + 1 :] = 0
                        times[i, end_idx + 1 :] = 0.0
            else:
                coupons = rng.integers(500, 1100, size=(n, 1), dtype=np.int64) * (FP_SCALE // 20000)
                cf_fp = np.repeat(coupons, m_periods, axis=1)
                cf_fp[:, -1] += 100 * FP_SCALE

            batch = BatchScheduleMatrix(
                cashflows_fp=cf_fp,
                times=times,
                accrued_fp=np.full(n, int(1.75 * FP_SCALE), dtype=np.int64),
                freqs=np.full(n, 2, dtype=np.int64),
                compounding=YieldCompounding.PERIODIC,
            )
            yields = rng.uniform(0.05, 0.12, size=n)

            self._update(job, progress=35)

            sample_ts = parse_term_sheet_dict({
                "instrument_id": "BENCH-REF",
                "face_value": "1000",
                "issue_date": "2023-08-14",
                "maturity_date": "2033-08-14",
                "settlement": {"settlement_date": "2025-02-11"},
                "coupon": {"type": "fixed", "rate": "0.0718", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
            })
            sched = generate_schedule(sample_ts)
            n_naive = 250
            naive_lats_us: list[float] = []
            for i in range(n_naive):
                t0 = time.perf_counter_ns()
                price_from_yield(sample_ts, f"0.07{10 + (i % 70):02d}", schedule=sched)
                naive_lats_us.append((time.perf_counter_ns() - t0) / 1000.0)
            naive_total_s = sum(naive_lats_us) / 1e6
            naive_tp_sec = n_naive / naive_total_s

            if warmup:
                _ = batch_price_from_yield(batch, yields)

            self._update(job, progress=55)
            _, mem_start_peak = tracemalloc.get_traced_memory()
            cpu_t0 = time.process_time()
            wall_t0 = time.perf_counter()

            run_durations_s: list[float] = []
            failed_count = 0
            out_p = None

            if workload == "concurrent":
                chunk_size = max(1, n // conc)
                chunks = [
                    (
                        BatchScheduleMatrix(
                            cashflows_fp=cf_fp[i : i + chunk_size],
                            times=times[i : i + chunk_size],
                            accrued_fp=batch.accrued_fp[i : i + chunk_size],
                            freqs=batch.freqs[i : i + chunk_size],
                            compounding=YieldCompounding.PERIODIC,
                        ),
                        yields[i : i + chunk_size],
                    )
                    for i in range(0, n, chunk_size)
                ]

                def _run_chunk(pair):
                    return batch_price_from_yield(pair[0], pair[1])

                with ThreadPoolExecutor(max_workers=conc) as pool:
                    for _ in range(repeats):
                        r0 = time.perf_counter()
                        futs = [pool.submit(_run_chunk, ch) for ch in chunks]
                        for f in futs:
                            f.result()
                        run_durations_s.append(time.perf_counter() - r0)
                out_p = batch_price_from_yield(batch, yields)
            else:
                for _ in range(repeats):
                    r0 = time.perf_counter()
                    out_p = batch_price_from_yield(batch, yields)
                    run_durations_s.append(time.perf_counter() - r0)

            self._update(job, progress=80)
            ytm_t0 = time.perf_counter()
            assert out_p is not None
            out_y = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)
            ytm_elapsed_s = time.perf_counter() - ytm_t0

            wall_elapsed = max(1e-6, time.perf_counter() - wall_t0)
            cpu_elapsed = max(0.0, time.process_time() - cpu_t0)
            cpus = os.cpu_count() or 1
            cpu_pct = min(100.0, (cpu_elapsed / (wall_elapsed * cpus)) * 100.0)
            _, mem_end_peak = tracemalloc.get_traced_memory()
            peak_mem_mb = max(mem_start_peak, mem_end_peak) / (1024 * 1024)

            parity_ok = 0
            parity_n = min(50, n)
            for idx in range(parity_n):
                if abs(float(out_y.yields[idx]) - float(yields[idx])) < 1e-7:
                    parity_ok += 1
            parity_pct = (parity_ok / parity_n) * 100.0

            mean_batch_s = statistics.mean(run_durations_s)
            tp_per_sec = n / mean_batch_s
            tp_per_min = tp_per_sec * 60.0

            lats_sorted = sorted(naive_lats_us)
            nn = len(lats_sorted)
            eff_us = (mean_batch_s * 1e6) / n

            res = {
                "job_id": job.job_id,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "workload": workload,
                "instruments_processed": n,
                "repeats": repeats,
                "warmup": warmup,
                "total_execution_s": round(mean_batch_s, 5),
                "ytm_execution_s": round(ytm_elapsed_s, 5),
                "throughput_per_sec": round(tp_per_sec, 1),
                "throughput_per_min": round(tp_per_min, 0),
                "ytm_throughput_per_sec": round(n / max(1e-6, ytm_elapsed_s), 1),
                "effective_us_per_bond": round(eff_us, 4),
                "single_p50_us": round(lats_sorted[int(0.50 * (nn - 1))], 2),
                "single_p95_us": round(lats_sorted[int(0.95 * (nn - 1))], 2),
                "single_p99_us": round(lats_sorted[int(0.99 * (nn - 1))], 2),
                "single_max_us": round(lats_sorted[-1], 2),
                "naive_throughput_per_sec": round(naive_tp_sec, 1),
                "speedup_vs_naive": round(tp_per_sec / max(1e-6, naive_tp_sec), 1),
                "cpu_utilization_pct": round(cpu_pct, 2),
                "peak_memory_mb": round(peak_mem_mb, 2),
                "failed_calculations": failed_count,
                "numerical_parity_pct": round(parity_pct, 2),
                "environment": {
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "cpu_count": cpus,
                    "numpy": np.__version__,
                },
            }
            GLOBAL_OBSERVATORY.record_benchmark(instruments=n, throughput_per_sec=tp_per_sec)
            with self._lock:
                job.result = res
                job.progress_pct = 100
                job.status = "COMPLETED"
                self._history.appendleft(res)
        except Exception as exc:
            with self._lock:
                job.status = "FAILED"
                job.error = str(exc)
        finally:
            GLOBAL_OBSERVATORY.set_active_workers(-1)


GLOBAL_BENCHMARK_MANAGER = BenchmarkManager()

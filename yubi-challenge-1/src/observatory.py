"""Real-time Engineering Observatory telemetry collector.

All metrics are derived from actual engine execution, OS process timers,
and tracemalloc memory instrumentation—zero static/simulated metrics.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import os
import platform
import threading
import time
import tracemalloc
from typing import Any

from reporting import ENGINE_VERSION

if not tracemalloc.is_tracing():
    tracemalloc.start()


class Observatory:
    """Thread-safe live telemetry collector for pricing, parity, and benchmarks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._start_wall = time.perf_counter()
        self._start_cpu = time.process_time()
        self._active_requests = 0
        self._active_workers = 0
        self._total_requests = 0
        self._instruments_processed = 0
        self._failed_calculations = 0
        self._latencies_us: deque[float] = deque(maxlen=500)
        self._activity_log: deque[dict[str, Any]] = deque(maxlen=80)
        self._category_counts: dict[str, int] = {}
        self._recent_events: deque[dict[str, str]] = deque(maxlen=40)
        self._successful_calculations = 0
        self._last_calc_utc: str | None = None
        self._last_benchmark_utc: str | None = None
        self._last_benchmark_throughput_per_sec: float | None = None
        self._parity_status: str = "NOT_RUN"
        self._invariant_status: str = "NOT_RUN"
        self._invariant_summary: str = "Not executed yet"
        self._benchmark_status: str = "IDLE"

    def begin_request(self) -> float:
        with self._lock:
            self._active_requests += 1
        return time.perf_counter_ns()

    def end_request(
        self,
        start_ns: float,
        *,
        instruments: int = 1,
        failed: bool = False,
        category: str | None = None,
        event: str | None = None,
    ) -> None:
        elapsed_us = (time.perf_counter_ns() - start_ns) / 1000.0
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._active_requests = max(0, self._active_requests - 1)
            self._total_requests += 1
            self._instruments_processed += max(0, instruments)
            if category:
                self._category_counts[category] = self._category_counts.get(category, 0) + max(1, instruments)
            if failed:
                self._failed_calculations += 1
            else:
                self._successful_calculations += 1
                self._latencies_us.append(elapsed_us)
                self._last_calc_utc = now_iso
            self._activity_log.append({
                "timestamp_utc": now_iso,
                "latency_ms": round(elapsed_us / 1000.0, 3),
                "instruments": instruments,
                "failed": failed,
                "category": category or "operation",
            })
            if event:
                self._recent_events.appendleft({
                    "timestamp_utc": now_iso,
                    "level": "ERROR" if failed else "INFO",
                    "event": event,
                })

    def record_event(self, event: str, level: str = "INFO") -> None:
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._recent_events.appendleft({"timestamp_utc": now_iso, "level": level, "event": event})

    def set_active_workers(self, delta: int) -> None:
        with self._lock:
            self._active_workers = max(0, self._active_workers + delta)
            self._benchmark_status = "RUNNING" if self._active_workers > 0 else "IDLE"

    def record_validation(self, *, invariants_passed: bool, parity_pct: float) -> None:
        with self._lock:
            self._invariant_status = "PASS" if invariants_passed else "FAIL"
            self._invariant_summary = f"{'PASS' if invariants_passed else 'FAIL'} | Parity {parity_pct:.2f}%"
            self._parity_status = f"PASS ({parity_pct:.2f}%)" if parity_pct == 100.0 else f"WARN ({parity_pct:.2f}%)"
            self._recent_events.appendleft({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "level": "INFO" if invariants_passed else "WARN",
                "event": f"Validation suite finished: {self._invariant_summary}",
            })

    def record_benchmark(self, *, instruments: int, throughput_per_sec: float) -> None:
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._instruments_processed += instruments
            self._last_benchmark_utc = now_iso
            self._last_benchmark_throughput_per_sec = throughput_per_sec

    def snapshot(self) -> dict[str, Any]:
        wall_elapsed = max(1e-6, time.perf_counter() - self._start_wall)
        cpu_elapsed = max(0.0, time.process_time() - self._start_cpu)
        cpus = os.cpu_count() or 1
        cpu_pct = min(100.0, (cpu_elapsed / (wall_elapsed * cpus)) * 100.0)
        cur_mem, peak_mem = tracemalloc.get_traced_memory()

        with self._lock:
            lats = sorted(self._latencies_us)
            n = len(lats)
            p50 = lats[int(0.50 * (n - 1))] if n else 0.0
            p95 = lats[int(0.95 * (n - 1))] if n else 0.0
            p99 = lats[int(0.99 * (n - 1))] if n else 0.0
            avg_tp = (
                self._last_benchmark_throughput_per_sec
                if self._last_benchmark_throughput_per_sec is not None
                else (self._instruments_processed / wall_elapsed)
            )
            avg_lat_us = (sum(lats) / n) if n else 0.0
            fail_rate = (self._failed_calculations / self._total_requests) if self._total_requests >= 5 else 0.0
            return {
                "engine_health": "HEALTHY" if fail_rate < 0.5 and self._invariant_status != "FAIL" else "DEGRADED",
                "engine_version": ENGINE_VERSION,
                "active_requests": self._active_requests,
                "active_workers": self._active_workers,
                "benchmark_status": self._benchmark_status,
                "total_requests": self._total_requests,
                "instruments_processed": self._instruments_processed,
                "successful_calculations": self._successful_calculations,
                "failed_calculations": self._failed_calculations,
                "avg_latency_us": round(avg_lat_us, 2),
                "current_throughput_per_sec": round(avg_tp, 1),
                "p50_latency_us": round(p50, 2),
                "p95_latency_us": round(p95, 2),
                "p99_latency_us": round(p99, 2),
                "cpu_usage_pct": round(cpu_pct, 2),
                "memory_current_mb": round(cur_mem / (1024 * 1024), 2),
                "memory_peak_mb": round(peak_mem / (1024 * 1024), 2),
                "numerical_parity_status": self._parity_status,
                "invariant_test_status": self._invariant_status,
                "invariant_summary": self._invariant_summary,
                "last_calculation_utc": self._last_calc_utc,
                "last_benchmark_utc": self._last_benchmark_utc,
                "uptime_seconds": round(wall_elapsed, 1),
                "category_distribution": dict(self._category_counts),
                "activity_series": list(self._activity_log)[-30:],
                "recent_events": list(self._recent_events)[:20],
                "environment": {
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "cpu_count": cpus,
                },
            }


GLOBAL_OBSERVATORY = Observatory()

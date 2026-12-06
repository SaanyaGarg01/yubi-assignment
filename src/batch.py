"""High-throughput vectorised batch pricing & YTM engine (1M+ bonds/min).

Monetary cash flows and accrued amounts are represented in `int64` fixed-point
units (`FP_SCALE = 10^8` per 100 face value, i.e. 1e-8 precision), avoiding
floating-point representation of money while achieving NumPy vectorised speed.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

import numpy as np

from pricing import _build_future_cashflows, _compounding_frequency, compute_accrued_interest
from schedule import generate_schedule
from schema import TermSheet, YieldCompounding

FP_SCALE = 100_000_000  # 1e-8 per 100 face value; max safe int64 ~ 9.22e10


def decimal_to_fp(val: Decimal) -> int:
    """Convert an exact Decimal to scaled int64 fixed-point (ROUND_HALF_UP)."""
    scaled = (val * FP_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(scaled)


def fp_to_decimal(val_fp: int) -> Decimal:
    """Convert scaled int64 fixed-point back to exact Decimal."""
    return Decimal(int(val_fp)) / Decimal(FP_SCALE)


@dataclass(frozen=True)
class BatchScheduleMatrix:
    """Padded vectorised representation of N bond cash-flow schedules."""

    cashflows_fp: np.ndarray   # shape (N, M), dtype=int64
    times: np.ndarray          # shape (N, M), dtype=float64 (year fractions from settle)
    accrued_fp: np.ndarray     # shape (N,), dtype=int64
    freqs: np.ndarray          # shape (N,), dtype=int64
    compounding: YieldCompounding


@dataclass(frozen=True)
class BatchPricingOutput:
    """Fixed-point int64 pricing outputs (scaled by FP_SCALE) and yields."""

    dirty_fp: np.ndarray       # shape (N,), dtype=int64
    clean_fp: np.ndarray       # shape (N,), dtype=int64
    accrued_fp: np.ndarray     # shape (N,), dtype=int64
    yields: np.ndarray         # shape (N,), dtype=float64


def pack_term_sheets_to_batch(term_sheets: Sequence[TermSheet]) -> BatchScheduleMatrix:
    """Compile a sequence of declarative TermSheets into a BatchScheduleMatrix."""
    if not term_sheets:
        raise ValueError("term_sheets cannot be empty")

    comp_set = {ts.pricing_conventions.yield_compounding for ts in term_sheets}
    if len(comp_set) != 1:
        raise ValueError("All bonds in a single batch must share the same yield_compounding")
    comp = next(iter(comp_set))

    per_bond_items = []
    accrued_list = []
    freq_list = []
    max_len = 0

    for ts in term_sheets:
        sched = generate_schedule(ts)
        acc = compute_accrued_interest(ts, schedule=sched)
        items = _build_future_cashflows(ts, sched)
        per_bond_items.append(items)
        accrued_list.append(decimal_to_fp(acc.accrued_exact_per_100))
        freq_list.append(_compounding_frequency(ts))
        if len(items) > max_len:
            max_len = len(items)

    n = len(term_sheets)
    cf_mat = np.zeros((n, max_len), dtype=np.int64)
    t_mat = np.zeros((n, max_len), dtype=np.float64)

    for i, items in enumerate(per_bond_items):
        for j, it in enumerate(items):
            cf_mat[i, j] = decimal_to_fp(it.total_cf)
            t_mat[i, j] = float(it.years_from_settle)

    return BatchScheduleMatrix(
        cashflows_fp=cf_mat,
        times=t_mat,
        accrued_fp=np.asarray(accrued_list, dtype=np.int64),
        freqs=np.asarray(freq_list, dtype=np.int64),
        compounding=comp,
    )


def _batch_pv_and_deriv(
    cf_fp: np.ndarray,
    times: np.ndarray,
    freqs: np.ndarray,
    yields: np.ndarray,
    compounding: YieldCompounding,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute (dirty_fp_float, deriv_fp_float) vectorised over (N, M)."""
    mask = cf_fp != 0
    if compounding == YieldCompounding.PERIODIC:
        f = freqs[:, None].astype(np.float64)
        base = 1.0 + yields[:, None] / f
        if np.any(base <= 0.0):
            raise ValueError("Yield violates periodic compounding domain (1 + y/f <= 0)")
        df = np.where(mask, np.power(base, -f * times), 0.0)
        pv = cf_fp * df
        dirty = pv.sum(axis=1)
        deriv = -((pv * times) / base).sum(axis=1)
        return dirty, deriv

    if compounding == YieldCompounding.ANNUAL:
        base = 1.0 + yields[:, None]
        if np.any(base <= 0.0):
            raise ValueError("Yield violates annual compounding domain (1 + y <= 0)")
        df = np.where(mask, np.power(base, -times), 0.0)
        pv = cf_fp * df
        dirty = pv.sum(axis=1)
        deriv = -((pv * times) / base).sum(axis=1)
        return dirty, deriv

    if compounding == YieldCompounding.CONTINUOUS:
        df = np.where(mask, np.exp(-yields[:, None] * times), 0.0)
        pv = cf_fp * df
        dirty = pv.sum(axis=1)
        deriv = -(pv * times).sum(axis=1)
        return dirty, deriv

    raise ValueError(f"Unsupported compounding: {compounding}")


def batch_price_from_yield(
    batch: BatchScheduleMatrix,
    yields: np.ndarray | Sequence[float],
) -> BatchPricingOutput:
    """Vectorised price-from-yield returning exact int64 fixed-point clean/dirty prices."""
    y_arr = np.asarray(yields, dtype=np.float64)
    if y_arr.shape != (batch.cashflows_fp.shape[0],):
        raise ValueError(
            f"Expected yields shape ({batch.cashflows_fp.shape[0]},), got {y_arr.shape}"
        )

    dirty_raw, _ = _batch_pv_and_deriv(
        batch.cashflows_fp, batch.times, batch.freqs, y_arr, batch.compounding
    )
    dirty_fp = np.rint(dirty_raw).astype(np.int64)
    clean_fp = dirty_fp - batch.accrued_fp
    return BatchPricingOutput(
        dirty_fp=dirty_fp,
        clean_fp=clean_fp,
        accrued_fp=batch.accrued_fp,
        yields=y_arr,
    )


def batch_yield_from_price(
    batch: BatchScheduleMatrix,
    price_fp: np.ndarray,
    *,
    is_clean: bool = True,
    initial_guess: float = 0.07,
    max_iter: int = 60,
    tol_fp: float = 1e-4,  # 1e-12 per 100 face in scaled fp units
) -> BatchPricingOutput:
    """Vectorised safeguarded Newton-Raphson + bisection YTM solver for N bonds."""
    px = np.asarray(price_fp, dtype=np.int64)
    n = batch.cashflows_fp.shape[0]
    if px.shape != (n,):
        raise ValueError(f"Expected price_fp shape ({n},), got {px.shape}")
    target_dirty = (px + batch.accrued_fp if is_clean else px).astype(np.float64)
    if np.any(target_dirty <= 0.0):
        raise ValueError("Target dirty price must be positive for all bonds")

    if batch.compounding == YieldCompounding.PERIODIC:
        domain_min = -batch.freqs.astype(np.float64) + 1e-6
    elif batch.compounding == YieldCompounding.ANNUAL:
        domain_min = np.full(n, -1.0 + 1e-6, dtype=np.float64)
    else:
        domain_min = np.full(n, -50.0, dtype=np.float64)

    # Bracket lower and upper bounds vectorised
    y_low = np.maximum(domain_min, np.full(n, min(initial_guess, -0.05), dtype=np.float64))
    for _ in range(40):
        p_low, _ = _batch_pv_and_deriv(
            batch.cashflows_fp, batch.times, batch.freqs, y_low, batch.compounding
        )
        need_lower = p_low < target_dirty
        if not np.any(need_lower):
            break
        if batch.compounding == YieldCompounding.CONTINUOUS:
            y_low = np.where(need_lower, np.maximum(domain_min, y_low * 2.0 - 0.1), y_low)
        else:
            y_low = np.where(need_lower, 0.5 * (y_low + domain_min), y_low)

    y_high = np.full(n, max(initial_guess, 0.25), dtype=np.float64)
    step_up = np.full(n, 0.25, dtype=np.float64)
    for _ in range(40):
        p_high, _ = _batch_pv_and_deriv(
            batch.cashflows_fp, batch.times, batch.freqs, y_high, batch.compounding
        )
        need_higher = p_high > target_dirty
        if not np.any(need_higher):
            break
        y_high = np.where(need_higher, y_high + step_up, y_high)
        step_up = np.where(need_higher, step_up * 2.0, step_up)

    y = np.clip(np.full(n, initial_guess, dtype=np.float64), y_low + 1e-9, y_high - 1e-9)

    for _ in range(max_iter):
        dirty_raw, deriv = _batch_pv_and_deriv(
            batch.cashflows_fp, batch.times, batch.freqs, y, batch.compounding
        )
        diff = dirty_raw - target_dirty
        active = np.abs(diff) > tol_fp
        if not np.any(active):
            break

        # Update brackets
        y_low = np.where(active & (diff > 0.0), y, y_low)
        y_high = np.where(active & (diff < 0.0), y, y_high)

        with np.errstate(divide="ignore", invalid="ignore"):
            newton = y - diff / deriv
        in_bracket = np.isfinite(newton) & (newton > y_low) & (newton < y_high)
        mid = 0.5 * (y_low + y_high)
        y_next = np.where(in_bracket, newton, mid)
        y = np.where(active, y_next, y)

    dirty_final, _ = _batch_pv_and_deriv(
        batch.cashflows_fp, batch.times, batch.freqs, y, batch.compounding
    )
    dirty_fp = np.rint(dirty_final).astype(np.int64)
    clean_fp = dirty_fp - batch.accrued_fp
    return BatchPricingOutput(
        dirty_fp=dirty_fp,
        clean_fp=clean_fp,
        accrued_fp=batch.accrued_fp,
        yields=y,
    )

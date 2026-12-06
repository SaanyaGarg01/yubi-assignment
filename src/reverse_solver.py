"""REVERSE PRICING SOLVER: Root-finding solver for unknown bond parameters.

Modes:
  1. price_to_ytm         (Target Price -> YTM)
  2. yield_to_price       (Target YTM -> Price)
  3. price_to_coupon      (Target Price -> Coupon Rate)
  4. price_to_spread      (Target Price -> Required Z-Spread over curve)
  5. accrued_to_settlement (Target Accrued -> Settlement Date / Days)

Implements traced Newton-Raphson, Brent's method, and Bisection with full
iteration convergence history and graceful non-convergence handling.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import time
from typing import Any, Callable

from curve import ZeroCurve
from pricing import (
    _build_future_cashflows,
    _pv_and_deriv,
    _compounding_frequency,
    compute_accrued_interest,
    price_from_yield,
)
from risk import _curve_pv_and_deriv, _settlement_offset_years
from rounding import HUNDRED, ONE, TEN_THOUSAND, ZERO, to_decimal, with_working_context
from schedule import generate_schedule
from schema import CouponType, TermSheet, YieldCompounding, parse_term_sheet_dict


def _run_bisection(
    fn: Callable[[float], float],
    lo: float,
    hi: float,
    tol: float,
    max_iter: int = 80,
) -> tuple[float, bool, list[dict[str, Any]]]:
    trace: list[dict[str, Any]] = []
    flo = fn(lo)
    fhi = fn(hi)
    if flo * fhi > 0:
        return 0.5 * (lo + hi), False, [{"iter": 0, "x": lo, "fx": flo, "abs_error": abs(flo)}]

    mid = 0.5 * (lo + hi)
    for it in range(1, max_iter + 1):
        mid = 0.5 * (lo + hi)
        fmid = fn(mid)
        trace.append({"iter": it, "x": round(mid, 10), "fx": fmid, "abs_error": abs(fmid)})
        if abs(fmid) <= tol or abs(hi - lo) <= 1e-13:
            return mid, True, trace
        if flo * fmid <= 0:
            hi, fhi = mid, fmid
        else:
            lo, flo = mid, fmid
    return mid, False, trace


def _run_brent(
    fn: Callable[[float], float],
    a: float,
    b: float,
    tol: float,
    max_iter: int = 80,
) -> tuple[float, bool, list[dict[str, Any]]]:
    """Brent's root-finding method (inverse quadratic interpolation + secant + bisection)."""
    fa = fn(a)
    fb = fn(b)
    trace: list[dict[str, Any]] = []
    if fa * fb > 0:
        return b, False, [{"iter": 0, "x": b, "fx": fb, "abs_error": abs(fb)}]

    if abs(fa) < abs(fb):
        a, b = b, a
        fa, fb = fb, fa
    c, fc = a, fa
    d = b - a
    mflag = True

    for it in range(1, max_iter + 1):
        if fa != fc and fb != fc:
            s = (
                (a * fb * fc) / ((fa - fb) * (fa - fc))
                + (b * fa * fc) / ((fb - fa) * (fb - fc))
                + (c * fa * fb) / ((fc - fa) * (fc - fb))
            )
        else:
            s = b - fb * (b - a) / (fb - fa) if fb != fa else 0.5 * (a + b)

        cond1 = not ((min((3 * a + b) / 4, b) < s < max((3 * a + b) / 4, b)))
        cond2 = mflag and abs(s - b) >= abs(b - c) / 2
        cond3 = (not mflag) and abs(s - b) >= abs(c - d) / 2
        cond4 = mflag and abs(b - c) < 1e-13
        cond5 = (not mflag) and abs(c - d) < 1e-13

        if cond1 or cond2 or cond3 or cond4 or cond5:
            s = 0.5 * (a + b)
            mflag = True
        else:
            mflag = False

        fs = fn(s)
        d = c
        c, fc = b, fb
        if fa * fs < 0:
            b, fb = s, fs
        else:
            a, fa = s, fs
        if abs(fa) < abs(fb):
            a, b = b, a
            fa, fb = fb, fa

        trace.append({"iter": it, "x": round(b, 10), "fx": fb, "abs_error": abs(fb)})
        if abs(fb) <= tol or abs(b - a) <= 1e-13:
            return b, True, trace
    return b, False, trace


def _run_newton(
    fn_df: Callable[[float], tuple[float, float]],
    x0: float,
    lo: float,
    hi: float,
    tol: float,
    max_iter: int = 60,
) -> tuple[float, bool, list[dict[str, Any]]]:
    """Safeguarded Newton-Raphson inside bracket [lo, hi]."""
    x = min(max(x0, lo), hi)
    flo, _ = fn_df(lo)
    fhi, _ = fn_df(hi)
    if flo * fhi > 0:
        fx0, _ = fn_df(x)
        return x, False, [{"iter": 0, "x": x, "fx": fx0, "abs_error": abs(fx0)}]

    trace: list[dict[str, Any]] = []
    for it in range(1, max_iter + 1):
        fx, dfx = fn_df(x)
        trace.append({"iter": it, "x": round(x, 10), "fx": fx, "abs_error": abs(fx)})
        if abs(fx) <= tol:
            return x, True, trace
        if fx * flo > 0:
            lo, flo = x, fx
        else:
            hi, fhi = x, fx

        cand = x - fx / dfx if abs(dfx) > 1e-15 else 0.5 * (lo + hi)
        if not (lo < cand < hi):
            cand = 0.5 * (lo + hi)
        x = cand
        if abs(hi - lo) <= 1e-13:
            fx_end, _ = fn_df(x)
            return x, abs(fx_end) <= tol * 100, trace
    return x, False, trace


def solve_reverse(
    term_sheet_dict: dict[str, Any],
    *,
    mode: str,
    method: str = "brent",  # "newton", "brent", "bisection"
    target_value: str,
    auxiliary_value: str | None = None,
    initial_guess: str = "0.075",
    tolerance: str = "1E-8",
    curve: ZeroCurve | None = None,
) -> dict[str, Any]:
    """Solve any of the 5 reverse pricing modes with full convergence trace."""
    t0 = time.perf_counter()
    ts = parse_term_sheet_dict(term_sheet_dict)
    tgt = to_decimal(target_value, "target_value")
    tol_d = to_decimal(tolerance, "tolerance")
    tol_f = float(tol_d)
    guess_f = float(to_decimal(initial_guess, "initial_guess"))
    sched = generate_schedule(ts)

    if mode == "yield_to_price":
        res = price_from_yield(ts, tgt, schedule=sched, curve=curve)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "mode": mode,
            "method": "direct_discounting",
            "initial_guess": str(tgt),
            "iterations": 1,
            "converged": True,
            "status_message": "Direct exact Decimal valuation",
            "solution": str(res.clean_price_rounded),
            "solution_display": f"Clean {res.clean_price_rounded} / Dirty {res.dirty_price_rounded} (Accrued {res.accrued_rounded})",
            "abs_residual": "0",
            "tolerance": str(tol_d),
            "execution_ms": dt_ms,
            "trace": [{"iter": 1, "x": float(res.clean_price_exact), "fx": 0.0, "abs_error": 0.0}],
        }

    if mode == "price_to_ytm":
        if tgt <= ZERO:
            raise ValueError("Target clean price must be positive")
        accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
        items = _build_future_cashflows(ts, sched, curve=curve)
        if not items:
            raise ValueError("No future cash flows remaining to solve YTM")
        target_dirty = tgt + accrued.accrued_exact_per_100
        comp = ts.pricing_conventions.yield_compounding
        freq = _compounding_frequency(ts)

        def eval_fn(y_f: float) -> float:
            p, _ = _pv_and_deriv(items, Decimal(f"{y_f:.12f}"), comp, freq)
            return float(p - target_dirty)

        def eval_df(y_f: float) -> tuple[float, float]:
            p, dp = _pv_and_deriv(items, Decimal(f"{y_f:.12f}"), comp, freq)
            return float(p - target_dirty), float(dp)

        lo = -float(freq) + 0.05 if comp == YieldCompounding.PERIODIC else -0.90
        hi = 2.0
        while eval_fn(lo) < 0 and lo > -float(freq) + 1e-4:
            lo = 0.5 * (lo - float(freq))
        while eval_fn(hi) > 0 and hi < 20.0:
            hi *= 2.0

        if method == "bisection":
            sol, ok, trace = _run_bisection(eval_fn, lo, hi, tol_f)
        elif method == "newton":
            sol, ok, trace = _run_newton(eval_df, guess_f, lo, hi, tol_f)
        else:
            sol, ok, trace = _run_brent(eval_fn, lo, hi, tol_f)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        res_err = abs(eval_fn(sol))
        return {
            "mode": mode,
            "method": method,
            "initial_guess": f"{guess_f * 100:.4f}%",
            "iterations": len(trace),
            "converged": ok,
            "status_message": "Converged to tolerance" if ok else "Bracket exhausted or max iterations reached",
            "solution": f"{sol:.10f}",
            "solution_display": f"{sol * 100:.6f}% YTM",
            "abs_residual": f"{res_err:.2e}",
            "tolerance": str(tol_d),
            "execution_ms": dt_ms,
            "trace": trace,
        }

    if mode == "price_to_coupon":
        if ts.coupon.type != CouponType.FIXED:
            raise ValueError("price_to_coupon requires a 'fixed' coupon TermSheet")
        y_fixed = to_decimal(auxiliary_value or initial_guess, "target_yield")

        def eval_c(c_f: float) -> float:
            ts_c = ts.model_copy(update={"coupon": ts.coupon.model_copy(update={"rate": Decimal(f"{c_f:.12f}")})})
            px = price_from_yield(ts_c, y_fixed, curve=curve).clean_price_exact
            return float(px - tgt)

        def eval_c_df(c_f: float) -> tuple[float, float]:
            eps = 1e-5
            f0 = eval_c(c_f)
            f1 = eval_c(c_f + eps)
            return f0, (f1 - f0) / eps

        lo, hi = 0.0, 0.50
        while eval_c(hi) < 0 and hi < 5.0:
            hi *= 2.0
        if method == "bisection":
            sol, ok, trace = _run_bisection(eval_c, lo, hi, tol_f)
        elif method == "newton":
            sol, ok, trace = _run_newton(eval_c_df, guess_f, lo, hi, tol_f)
        else:
            sol, ok, trace = _run_brent(eval_c, lo, hi, tol_f)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "mode": mode,
            "method": method,
            "initial_guess": f"{guess_f * 100:.4f}%",
            "iterations": len(trace),
            "converged": ok,
            "status_message": "Converged (exact affine coupon solve)" if ok else "Did not converge within bounds [0%, 500%]",
            "solution": f"{sol:.10f}",
            "solution_display": f"{sol * 100:.6f}% Coupon (at YTM {float(y_fixed)*100:.4f}%)",
            "abs_residual": f"{abs(eval_c(sol)):.2e}",
            "tolerance": str(tol_d),
            "execution_ms": dt_ms,
            "trace": trace,
        }

    if mode == "price_to_spread":
        if curve is None:
            raise ValueError("price_to_spread requires a benchmark ZeroCurve")
        accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
        items = _build_future_cashflows(ts, sched, curve=curve)
        target_dirty = tgt + accrued.accrued_exact_per_100
        settle_t = _settlement_offset_years(curve, sched)

        def eval_s(s_f: float) -> float:
            pv, _ = _curve_pv_and_deriv(items, curve, settle_t, Decimal(f"{s_f:.12f}"))
            return float(pv - target_dirty)

        def eval_s_df(s_f: float) -> tuple[float, float]:
            pv, dp = _curve_pv_and_deriv(items, curve, settle_t, Decimal(f"{s_f:.12f}"))
            return float(pv - target_dirty), float(dp)

        lo, hi = -0.25, 0.50
        while eval_s(lo) < 0 and lo > -0.95:
            lo -= 0.25
        while eval_s(hi) > 0 and hi < 5.0:
            hi *= 2.0
        if method == "bisection":
            sol, ok, trace = _run_bisection(eval_s, lo, hi, tol_f)
        elif method == "newton":
            sol, ok, trace = _run_newton(eval_s_df, 0.01, lo, hi, tol_f)
        else:
            sol, ok, trace = _run_brent(eval_s, lo, hi, tol_f)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "mode": mode,
            "method": method,
            "initial_guess": "100.00 bps",
            "iterations": len(trace),
            "converged": ok,
            "status_message": "Converged Z-spread over curve" if ok else "Failed to bracket Z-spread",
            "solution": f"{sol:.10f}",
            "solution_display": f"{sol * 10000:.2f} bps Z-Spread",
            "abs_residual": f"{abs(eval_s(sol)):.2e}",
            "tolerance": str(tol_d),
            "execution_ms": dt_ms,
            "trace": trace,
        }

    if mode == "accrued_to_settlement":
        if ts.coupon.type in (CouponType.ZERO, CouponType.TBILL):
            raise ValueError("Zero-coupon / T-Bill instruments always have 0 accrued interest")
        # Locate active or first period and scan calendar days to find closest settlement date
        base_settle = sched.settlement_date
        period = None
        for p in sched.periods:
            if p.accrual_start <= base_settle < p.accrual_end:
                period = p
                break
        if period is None:
            period = sched.periods[0]

        n_days = (period.accrual_end - period.accrual_start).days
        best_dt = period.accrual_start
        best_acc = ZERO
        best_err = Decimal("999999")
        trace = []
        for d_off in range(n_days + 1):
            cand_dt = period.accrual_start + timedelta(days=d_off)
            ts_cand = ts.model_copy(
                update={"settlement": ts.settlement.model_copy(update={"settlement_date": cand_dt, "trade_date": None})}
            )
            acc_cand = compute_accrued_interest(ts_cand, curve=curve).accrued_exact_per_100
            err = abs(acc_cand - tgt)
            if d_off % max(1, n_days // 15) == 0 or err < best_err:
                trace.append({"iter": d_off + 1, "x": d_off, "fx": float(acc_cand - tgt), "abs_error": float(err)})
            if err < best_err:
                best_err = err
                best_dt = cand_dt
                best_acc = acc_cand

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        days_into = (best_dt - period.accrual_start).days
        return {
            "mode": mode,
            "method": "calendar_day_search",
            "initial_guess": str(period.accrual_start),
            "iterations": n_days + 1,
            "converged": best_err <= Decimal("0.05"),
            "status_message": f"Closest discrete calendar date inside {period.accrual_start}..{period.accrual_end}",
            "solution": str(best_dt),
            "solution_display": f"Settle {best_dt} (Day {days_into}/{n_days}, Accrued={best_acc:.4f})",
            "abs_residual": f"{best_err:.6f}",
            "tolerance": "discrete calendar day",
            "execution_ms": dt_ms,
            "trace": trace[:30],
        }

    raise ValueError(f"Unsupported reverse solver mode '{mode}'")

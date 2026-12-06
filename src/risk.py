"""Fixed-income risk measures and spread analytics in exact Decimal arithmetic.

Includes:
- Macaulay duration, Modified duration, Convexity, DV01 / PV01
- Z-spread against a bootstrapped ZeroCurve
- G-spread against interpolated sovereign par yield
- Key-Rate Durations (KRD) with triangular tent perturbations summing to Effective Duration
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
from typing import Sequence

from curve import ZeroCurve
from daycount import year_fraction
from pricing import (
    _build_future_cashflows,
    _CashFlowItem,
    _compounding_frequency,
    compute_accrued_interest,
    price_from_yield,
    yield_from_price,
)
from rounding import HUNDRED, ONE, TEN_THOUSAND, ZERO, to_decimal, with_working_context
from schedule import BondSchedule, generate_schedule
from schema import CouponType, TermSheet, YieldCompounding

DEFAULT_KEY_TENORS: tuple[Decimal, ...] = (
    Decimal("0.5"),
    Decimal("1"),
    Decimal("2"),
    Decimal("3"),
    Decimal("5"),
    Decimal("7"),
    Decimal("10"),
    Decimal("15"),
    Decimal("20"),
    Decimal("30"),
)


@dataclass(frozen=True)
class RiskMetrics:
    """Analytical yield-based duration, convexity, and DV01/PV01."""

    ytm: Decimal
    dirty_price_exact: Decimal
    macaulay_duration: Decimal
    modified_duration: Decimal
    convexity: Decimal
    dv01_per_100: Decimal
    pv01_cash: Decimal


@dataclass(frozen=True)
class SpreadMetrics:
    """Z-spread and G-spread relative to a sovereign benchmark ZeroCurve."""

    bond_ytm: Decimal
    z_spread: Decimal
    z_spread_bps: Decimal
    g_spread: Decimal
    g_spread_bps: Decimal
    benchmark_yield: Decimal


@dataclass(frozen=True)
class KeyRateDurationResult:
    """Effective duration, effective convexity, and per-tenor Key-Rate Durations."""

    base_dirty_price: Decimal
    effective_duration: Decimal
    effective_convexity: Decimal
    key_rate_durations: tuple[tuple[Decimal, Decimal], ...]
    sum_of_krds: Decimal


@dataclass(frozen=True)
class OASResult:
    """Option-Adjusted Spread and effective risk metrics from Ho-Lee binomial lattice."""

    oas: Decimal
    oas_bps: Decimal
    z_spread_bps: Decimal
    option_value_per_100: Decimal
    effective_duration: Decimal
    effective_convexity: Decimal
    volatility_bps: Decimal
    tree_steps: int


def compute_risk_metrics(
    ts: TermSheet,
    ytm: Decimal | int | str | None = None,
    *,
    price_pct: Decimal | int | str | None = None,
    is_clean: bool = True,
    schedule: BondSchedule | None = None,
    curve: ZeroCurve | None = None,
) -> RiskMetrics:
    """Compute exact analytical Macaulay/Modified duration, convexity, and DV01/PV01."""
    if (ytm is None) == (price_pct is None):
        raise ValueError("Specify exactly one of `ytm` or `price_pct`")

    sched = schedule or generate_schedule(ts)
    if ytm is not None:
        res = price_from_yield(ts, ytm, schedule=sched, curve=curve)
    else:
        assert price_pct is not None
        res = yield_from_price(ts, price_pct, is_clean=is_clean, schedule=sched, curve=curve)

    dirty = res.dirty_price_exact
    if dirty <= ZERO:
        raise ValueError("Cannot compute duration/convexity when dirty price <= 0")

    y = res.ytm_exact
    comp = res.yield_compounding
    freq = Decimal(res.compounding_frequency)

    with with_working_context():
        if ts.coupon.type == CouponType.PERPETUAL:
            dy = min(Decimal("0.00001"), max(Decimal("1E-7"), abs(y) * Decimal("0.001")))
            p_up = price_from_yield(ts, y + dy, schedule=sched, curve=curve).dirty_price_exact
            p_dn = price_from_yield(ts, y - dy, schedule=sched, curve=curve).dirty_price_exact
            mod_dur = (p_dn - p_up) / (Decimal("2") * dirty * dy)
            convexity = (p_dn + p_up - Decimal("2") * dirty) / (dirty * dy * dy)
            if comp == YieldCompounding.PERIODIC:
                mac_dur = mod_dur * (ONE + y / freq)
            elif comp == YieldCompounding.ANNUAL:
                mac_dur = mod_dur * (ONE + y)
            else:
                mac_dur = mod_dur
            dv01_per_100 = mod_dur * dirty * Decimal("0.0001")
            pv01_cash = dv01_per_100 * ts.face_value / HUNDRED
            return RiskMetrics(
                ytm=y,
                dirty_price_exact=dirty,
                macaulay_duration=mac_dur,
                modified_duration=mod_dur,
                convexity=convexity,
                dv01_per_100=dv01_per_100,
                pv01_cash=pv01_cash,
            )

        weighted_t = ZERO
        conv_sum = ZERO

        if comp == YieldCompounding.PERIODIC:
            base = ONE + (y / freq)
            inv_freq = ONE / freq
            for row in res.cash_flows:
                t = row.years_from_settlement
                pv = row.pv_per_100
                weighted_t += t * pv
                conv_sum += pv * t * (t + inv_freq)
            mac_dur = weighted_t / dirty
            mod_dur = mac_dur / base
            convexity = conv_sum / (dirty * base * base)

        elif comp == YieldCompounding.ANNUAL:
            base = ONE + y
            for row in res.cash_flows:
                t = row.years_from_settlement
                pv = row.pv_per_100
                weighted_t += t * pv
                conv_sum += pv * t * (t + ONE)
            mac_dur = weighted_t / dirty
            mod_dur = mac_dur / base
            convexity = conv_sum / (dirty * base * base)

        elif comp == YieldCompounding.CONTINUOUS:
            for row in res.cash_flows:
                t = row.years_from_settlement
                pv = row.pv_per_100
                weighted_t += t * pv
                conv_sum += pv * t * t
            mac_dur = weighted_t / dirty
            mod_dur = mac_dur
            convexity = conv_sum / dirty
        else:
            raise ValueError(f"Unsupported yield compounding: {comp}")

        dv01_per_100 = mod_dur * dirty * Decimal("0.0001")
        pv01_cash = dv01_per_100 * ts.face_value / HUNDRED

    return RiskMetrics(
        ytm=y,
        dirty_price_exact=dirty,
        macaulay_duration=mac_dur,
        modified_duration=mod_dur,
        convexity=convexity,
        dv01_per_100=dv01_per_100,
        pv01_cash=pv01_cash,
    )


def _curve_pv_and_deriv(
    items: list[_CashFlowItem],
    curve: ZeroCurve,
    settle_t: Decimal,
    z_spread: Decimal,
) -> tuple[Decimal, Decimal]:
    """Value future cash flows on `curve` + continuous `z_spread`, returning (PV, dPV/dz)."""
    df_settle = curve.discount_factor(settle_t) if settle_t > ZERO else ONE
    pv_total = ZERO
    deriv = ZERO
    for it in items:
        t = it.years_from_settle
        df_c = curve.discount_factor(settle_t + t) / df_settle
        df_s = ONE if t == ZERO else (-(z_spread * t)).exp()
        pv = it.total_cf * df_c * df_s
        pv_total += pv
        deriv -= pv * t
    return pv_total, deriv


def _settlement_offset_years(curve: ZeroCurve, sched: BondSchedule) -> Decimal:
    if sched.settlement_date <= curve.reference_date:
        return ZERO
    return year_fraction(curve.reference_date, sched.settlement_date, curve.day_count)


def compute_z_spread(
    ts: TermSheet,
    price_pct: Decimal | int | str,
    curve: ZeroCurve,
    *,
    is_clean: bool = True,
    schedule: BondSchedule | None = None,
) -> Decimal:
    """Solve constant continuous Z-spread over `curve` matching the bond's market price."""
    px = to_decimal(price_pct, "price_pct")
    sched = schedule or generate_schedule(ts)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
    items = _build_future_cashflows(ts, sched, curve=curve)
    if not items:
        raise ValueError("Cannot solve Z-spread with no future cash flows")

    with with_working_context():
        target_dirty = px + accrued.accrued_exact_per_100 if is_clean else px
        if target_dirty <= ZERO:
            raise ValueError(f"Target dirty price must be positive, got {target_dirty}")
        settle_t = _settlement_offset_years(curve, sched)

        z_lo = Decimal("-0.25")
        z_hi = Decimal("0.25")
        f_lo, _ = _curve_pv_and_deriv(items, curve, settle_t, z_lo)
        f_lo -= target_dirty
        while f_lo < ZERO:
            z_lo -= Decimal("0.25")
            f_lo, _ = _curve_pv_and_deriv(items, curve, settle_t, z_lo)
            f_lo -= target_dirty

        f_hi, _ = _curve_pv_and_deriv(items, curve, settle_t, z_hi)
        f_hi -= target_dirty
        step = Decimal("0.50")
        for _ in range(40):
            if f_hi <= ZERO:
                break
            z_hi += step
            step *= Decimal("2")
            f_hi, _ = _curve_pv_and_deriv(items, curve, settle_t, z_hi)
            f_hi -= target_dirty

        z = ZERO if z_lo < ZERO < z_hi else (z_lo + z_hi) / Decimal("2")
        for _ in range(80):
            pv, deriv = _curve_pv_and_deriv(items, curve, settle_t, z)
            err = pv - target_dirty
            if abs(err) <= Decimal("1E-12") or (z_hi - z_lo) <= Decimal("1E-14"):
                return z
            if err > ZERO:
                z_lo, f_lo = z, err
            else:
                z_hi, f_hi = z, err

            if deriv != ZERO:
                cand = z - err / deriv
                if z_lo < cand < z_hi:
                    z = cand
                    continue
            z = (z_lo + z_hi) / Decimal("2")

        return (z_lo + z_hi) / Decimal("2")


def compute_g_spread(
    ts: TermSheet,
    ytm: Decimal | int | str,
    curve: ZeroCurve,
    *,
    benchmark_tenor_years: Decimal | int | str | None = None,
    schedule: BondSchedule | None = None,
) -> tuple[Decimal, Decimal]:
    """Compute G-spread = bond_ytm - interpolated sovereign par yield at maturity.

    Returns (g_spread, benchmark_par_yield).
    """
    y = to_decimal(ytm, "ytm")
    sched = schedule or generate_schedule(ts)
    with with_working_context():
        if benchmark_tenor_years is not None:
            t_mat = to_decimal(benchmark_tenor_years, "benchmark_tenor_years")
        elif ts.maturity_date is None:
            t_mat = Decimal("30")
        else:
            t_mat = year_fraction(sched.settlement_date, ts.maturity_date, curve.day_count)
        freq = _compounding_frequency(ts)
        bench_y = curve.par_yield(t_mat, frequency=freq)
        return y - bench_y, bench_y


def compute_i_spread(
    ts: TermSheet,
    ytm: Decimal | int | str,
    swap_curve: ZeroCurve,
    *,
    benchmark_tenor_years: Decimal | int | str | None = None,
    schedule: BondSchedule | None = None,
) -> tuple[Decimal, Decimal]:
    """Compute I-spread = bond_ytm - interpolated swap/OIS par rate at maturity."""
    return compute_g_spread(
        ts,
        ytm,
        swap_curve,
        benchmark_tenor_years=benchmark_tenor_years,
        schedule=schedule,
    )


def compute_spread_metrics(
    ts: TermSheet,
    price_pct: Decimal | int | str,
    curve: ZeroCurve,
    *,
    is_clean: bool = True,
    schedule: BondSchedule | None = None,
) -> SpreadMetrics:
    """Compute YTM, Z-spread, and G-spread from a market price and benchmark curve."""
    sched = schedule or generate_schedule(ts)
    priced = yield_from_price(ts, price_pct, is_clean=is_clean, schedule=sched, curve=curve)
    z_sp = compute_z_spread(ts, price_pct, curve, is_clean=is_clean, schedule=sched)
    g_sp, bench_y = compute_g_spread(ts, priced.ytm_exact, curve, schedule=sched)
    with with_working_context():
        return SpreadMetrics(
            bond_ytm=priced.ytm_exact,
            z_spread=z_sp,
            z_spread_bps=z_sp * TEN_THOUSAND,
            g_spread=g_sp,
            g_spread_bps=g_sp * TEN_THOUSAND,
            benchmark_yield=bench_y,
        )


def compute_key_rate_durations(
    ts: TermSheet,
    curve: ZeroCurve,
    *,
    z_spread: Decimal | int | str = ZERO,
    key_tenors: Sequence[Decimal | int | str] = DEFAULT_KEY_TENORS,
    bump_bps: Decimal | int | str = Decimal("1"),
    schedule: BondSchedule | None = None,
) -> KeyRateDurationResult:
    """Compute Effective Duration, Effective Convexity, and tent-bumped Key-Rate Durations."""
    zs = to_decimal(z_spread, "z_spread")
    dz = to_decimal(bump_bps, "bump_bps") / TEN_THOUSAND
    if dz <= ZERO:
        raise ValueError("bump_bps must be positive")

    sched = schedule or generate_schedule(ts)
    items = _build_future_cashflows(ts, sched, curve=curve)
    if not items:
        raise ValueError("Cannot compute key-rate durations with no future cash flows")

    settle_t = _settlement_offset_years(curve, sched)
    k_tenors = tuple(to_decimal(k, "key_tenor") for k in key_tenors)

    with with_working_context():
        p0, _ = _curve_pv_and_deriv(items, curve, settle_t, zs)
        if p0 <= ZERO:
            raise ValueError("Base PV must be positive")

        c_up = curve.with_parallel_shift(dz)
        c_dn = curve.with_parallel_shift(-dz)
        p_up, _ = _curve_pv_and_deriv(items, c_up, settle_t, zs)
        p_dn, _ = _curve_pv_and_deriv(items, c_dn, settle_t, zs)

        eff_dur = (p_dn - p_up) / (Decimal("2") * p0 * dz)
        eff_conv = (p_dn + p_up - Decimal("2") * p0) / (p0 * dz * dz)

        krds: list[tuple[Decimal, Decimal]] = []
        krd_sum = ZERO
        for idx, kt in enumerate(k_tenors):
            c_k_up = curve.with_key_rate_tent_bump(k_tenors, idx, dz)
            c_k_dn = curve.with_key_rate_tent_bump(k_tenors, idx, -dz)
            pk_up, _ = _curve_pv_and_deriv(items, c_k_up, settle_t, zs)
            pk_dn, _ = _curve_pv_and_deriv(items, c_k_dn, settle_t, zs)
            krd = (pk_dn - pk_up) / (Decimal("2") * p0 * dz)
            krds.append((kt, krd))
            krd_sum += krd

    return KeyRateDurationResult(
        base_dirty_price=p0,
        effective_duration=eff_dur,
        effective_convexity=eff_conv,
        key_rate_durations=tuple(krds),
        sum_of_krds=krd_sum,
    )


def _ho_lee_tree_price(
    items: list[_CashFlowItem],
    sched: BondSchedule,
    ts: TermSheet,
    curve: ZeroCurve,
    settle_t: Decimal,
    oas: float,
    sigma: float,
    n_steps: int,
) -> float:
    """Price callable/putable/option-free bond on a calibrated Ho-Lee binomial lattice."""
    t_last = float(items[-1].years_from_settle)
    if t_last <= 0.0:
        return sum(float(it.total_cf) for it in items)

    dt = t_last / n_steps
    sqrt_dt = math.sqrt(dt)
    df0 = float(curve.discount_factor(settle_t)) if settle_t > ZERO else 1.0

    # Target curve discount factors at step boundaries k = 1..n_steps
    target_dfs = [1.0]
    for k in range(1, n_steps + 1):
        tk = settle_t + Decimal(f"{(k * dt):.10f}")
        target_dfs.append(float(curve.discount_factor(tk)) / df0)

    # Forward induction of Arrow-Debreu state prices for exact closed-form drift theta_k
    thetas: list[float] = []
    q_state = [1.0]
    for k in range(n_steps):
        spread_terms = [
            q_state[j] * math.exp(-((2 * j - k) * sigma * sqrt_dt) * dt)
            for j in range(k + 1)
        ]
        a_k = sum(spread_terms)
        exp_neg_theta_dt = target_dfs[k + 1] / a_k if a_k > 0.0 else 1.0
        theta_k = -math.log(max(exp_neg_theta_dt, 1e-18)) / dt
        thetas.append(theta_k)

        q_next = [0.0] * (k + 2)
        for j in range(k + 1):
            r_kj = theta_k + (2 * j - k) * sigma * sqrt_dt
            step_df = math.exp(-r_kj * dt)
            prob_df = 0.5 * q_state[j] * step_df
            q_next[j] += prob_df
            q_next[j + 1] += prob_df
        q_state = q_next

    # Map cash flows & embedded call/put dirty exercise values onto steps
    cf_at_step = [0.0] * (n_steps + 1)
    for idx, it in enumerate(items):
        step_k = n_steps if idx == len(items) - 1 else max(0, min(n_steps, round(float(it.years_from_settle) / dt)))
        cf_at_step[step_k] += float(it.total_cf)

    call_at_step: dict[int, float] = {}
    for ev in sched.call_events:
        if ev.exercise_date > sched.settlement_date:
            t_ev = float(year_fraction(sched.settlement_date, ev.exercise_date, ts.coupon.day_count))
            if 0.0 < t_ev < t_last:
                sk = max(1, min(n_steps - 1, round(t_ev / dt)))
                # Compute remaining notional + stub accrued at exercise date
                rem_notional = 100.0
                acc_at_ex = 0.0
                for p in sched.periods:
                    if p.accrual_start <= ev.exercise_date <= p.accrual_end:
                        rem_notional = float(p.notional_start_pct)
                        if p.coupon_rate is not None:
                            dcf_ex = float(year_fraction(p.accrual_start, ev.exercise_date, ts.coupon.day_count))
                            acc_at_ex = rem_notional * float(p.coupon_rate) * dcf_ex
                        break
                call_dirty = rem_notional * float(ev.price_pct) / 100.0 + acc_at_ex
                call_at_step[sk] = min(call_at_step.get(sk, call_dirty), call_dirty)

    put_at_step: dict[int, float] = {}
    for ev in sched.put_events:
        if ev.exercise_date > sched.settlement_date:
            t_ev = float(year_fraction(sched.settlement_date, ev.exercise_date, ts.coupon.day_count))
            if 0.0 < t_ev < t_last:
                sk = max(1, min(n_steps - 1, round(t_ev / dt)))
                rem_notional = 100.0
                acc_at_ex = 0.0
                for p in sched.periods:
                    if p.accrual_start <= ev.exercise_date <= p.accrual_end:
                        rem_notional = float(p.notional_start_pct)
                        if p.coupon_rate is not None:
                            dcf_ex = float(year_fraction(p.accrual_start, ev.exercise_date, ts.coupon.day_count))
                            acc_at_ex = rem_notional * float(p.coupon_rate) * dcf_ex
                        break
                put_dirty = rem_notional * float(ev.price_pct) / 100.0 + acc_at_ex
                put_at_step[sk] = max(put_at_step.get(sk, put_dirty), put_dirty)

    # Backward induction
    values = [cf_at_step[n_steps]] * (n_steps + 1)
    for k in range(n_steps - 1, -1, -1):
        theta_k = thetas[k]
        next_vals = [0.0] * (k + 1)
        for j in range(k + 1):
            r_kj = theta_k + (2 * j - k) * sigma * sqrt_dt + oas
            disc = math.exp(-r_kj * dt)
            hold = 0.5 * (values[j] + values[j + 1]) * disc + cf_at_step[k]
            if k in call_at_step:
                # Callable value excludes coupon if call happens cleanly; note cf_at_step[k] already paid
                # Compare ex-cf hold vs clean/dirty call threshold
                hold = min(hold, call_at_step[k])
            if k in put_at_step:
                hold = max(hold, put_at_step[k])
            next_vals[j] = hold
        values = next_vals

    return values[0]


def compute_oas(
    ts: TermSheet,
    price_pct: Decimal | int | str,
    curve: ZeroCurve,
    *,
    volatility_bps: Decimal | int | str = Decimal("80"),
    is_clean: bool = True,
    steps_per_year: int = 4,
    schedule: BondSchedule | None = None,
) -> OASResult:
    """Compute Option-Adjusted Spread and OAS Effective Duration/Convexity on Ho-Lee tree."""
    px = to_decimal(price_pct, "price_pct")
    vol_bps_d = to_decimal(volatility_bps, "volatility_bps")
    if vol_bps_d < ZERO:
        raise ValueError("volatility_bps cannot be negative")

    sched = schedule or generate_schedule(ts)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
    items = _build_future_cashflows(ts, sched, curve=curve)
    if not items:
        raise ValueError("Cannot compute OAS with no future cash flows")

    target_dirty = float(px + accrued.accrued_exact_per_100 if is_clean else px)
    if target_dirty <= 0.0:
        raise ValueError("Target dirty price must be positive")

    settle_t = _settlement_offset_years(curve, sched)
    z_sp = compute_z_spread(ts, px, curve, is_clean=is_clean, schedule=sched)
    t_last = float(items[-1].years_from_settle)
    n_steps = max(4, min(120, round(t_last * steps_per_year)))
    sigma = float(vol_bps_d) / 10000.0

    # Solve OAS via bisection/secant
    s_lo, s_hi = -0.25, 0.50
    for _ in range(15):
        if _ho_lee_tree_price(items, sched, ts, curve, settle_t, s_lo, sigma, n_steps) >= target_dirty:
            break
        s_lo -= 0.25
    for _ in range(15):
        if _ho_lee_tree_price(items, sched, ts, curve, settle_t, s_hi, sigma, n_steps) <= target_dirty:
            break
        s_hi += 0.50

    oas_f = 0.0
    for _ in range(70):
        mid = 0.5 * (s_lo + s_hi)
        v_mid = _ho_lee_tree_price(items, sched, ts, curve, settle_t, mid, sigma, n_steps)
        if abs(v_mid - target_dirty) < 1e-10 or (s_hi - s_lo) < 1e-12:
            oas_f = mid
            break
        if v_mid > target_dirty:
            s_lo = mid
        else:
            s_hi = mid
        oas_f = mid

    # Option value = Option-free PV(curve + OAS) - Market Dirty Price
    with with_working_context():
        oas_dec = Decimal(f"{oas_f:.10f}")
        opt_free_pv, _ = _curve_pv_and_deriv(items, curve, settle_t, oas_dec)
        opt_val = opt_free_pv - Decimal(f"{target_dirty:.10f}")

        # Effective OAS Duration & Convexity (+/- 10 bps parallel curve shift)
        dy_shift = Decimal("0.0010")
        p_up = _ho_lee_tree_price(items, sched, ts, curve.with_parallel_shift(dy_shift), settle_t, oas_f, sigma, n_steps)
        p_dn = _ho_lee_tree_price(items, sched, ts, curve.with_parallel_shift(-dy_shift), settle_t, oas_f, sigma, n_steps)
        dy_f = 0.0010
        eff_dur = (p_dn - p_up) / (2.0 * target_dirty * dy_f)
        eff_conv = (p_dn + p_up - 2.0 * target_dirty) / (target_dirty * dy_f * dy_f)

        return OASResult(
            oas=oas_dec,
            oas_bps=oas_dec * TEN_THOUSAND,
            z_spread_bps=z_sp * TEN_THOUSAND,
            option_value_per_100=opt_val,
            effective_duration=Decimal(f"{eff_dur:.6f}"),
            effective_convexity=Decimal(f"{eff_conv:.6f}"),
            volatility_bps=vol_bps_d,
            tree_steps=n_steps,
        )

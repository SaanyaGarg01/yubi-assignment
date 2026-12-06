"""Zero-coupon yield curve bootstrapping, interpolation, Nelson-Siegel fitting,
forward curve extraction, and curve scenario perturbations in exact Decimal.

Supports:
- Bootstrapping from deposits/T-bills, zero rates, and multi-coupon par bonds
- Interpolation: LOG_LINEAR_DF, LINEAR_ZERO, LINEAR_DF, CUBIC_SPLINE (natural C^2)
- Nelson-Siegel parametric curve fitting & evaluation
- Instantaneous & period forward curves, bootstrap residuals, steepener/flattener twists
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
import math
from typing import Sequence

from daycount import DayCountConvention, year_fraction
from rounding import HUNDRED, ONE, TEN_THOUSAND, ZERO, to_decimal, with_working_context


class CurveInterpolation(str, Enum):
    LOG_LINEAR_DF = "log_linear_df"  # Piecewise-constant forward rates
    LINEAR_ZERO = "linear_zero"      # Linear interpolation on continuous zero rates
    LINEAR_DF = "linear_df"          # Linear interpolation on discount factors
    CUBIC_SPLINE = "cubic_spline"    # Natural C^2 cubic spline on zero rates


@dataclass(frozen=True)
class CurveInstrument:
    """Market quote used to bootstrap a ZeroCurve."""

    tenor_years: Decimal
    rate: Decimal
    instrument_type: str = "par_bond"  # "zero", "deposit", or "par_bond"
    frequency: int = 2                 # Coupon frequency for par_bond (e.g. 2 for G-Secs)

    def __post_init__(self) -> None:
        if self.tenor_years <= ZERO:
            raise ValueError(f"tenor_years must be positive, got {self.tenor_years}")
        if self.instrument_type not in ("zero", "deposit", "par_bond"):
            raise ValueError(f"Unsupported instrument_type: {self.instrument_type}")
        if self.instrument_type == "par_bond" and self.frequency <= 0:
            raise ValueError("par_bond requires positive coupon frequency")


@dataclass(frozen=True)
class NelsonSiegelParams:
    """Nelson-Siegel 4-factor parametric yield curve parameters."""

    beta0: Decimal  # Long-run level
    beta1: Decimal  # Short-end slope
    beta2: Decimal  # Curvature / hump
    tau: Decimal    # Decay scale (years)
    rmse_bps: Decimal = ZERO


def nelson_siegel_zero_rate(t: Decimal, params: NelsonSiegelParams) -> Decimal:
    """Evaluate continuous Nelson-Siegel zero rate at tenor t > 0."""
    if t <= ZERO:
        return params.beta0 + params.beta1
    with with_working_context():
        x = t / params.tau
        if x > Decimal("100"):
            factor1 = ZERO
            factor2 = ZERO
        else:
            ex = (-x).exp()
            factor1 = (ONE - ex) / x
            factor2 = factor1 - ex
        return params.beta0 + params.beta1 * factor1 + params.beta2 * factor2


def _solve_3x3(A: list[list[float]], b: list[float]) -> list[float]:
    """Deterministic Gaussian elimination with partial pivoting for 3x3 OLS."""
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        if abs(M[col][col]) < 1e-14:
            return [b[0], 0.0, 0.0]
        div = M[col][col]
        for j in range(col, 4):
            M[col][j] /= div
        for r in range(3):
            if r != col:
                f = M[r][col]
                for j in range(col, 4):
                    M[r][j] -= f * M[col][j]
    return [M[0][3], M[1][3], M[2][3]]


def fit_nelson_siegel(
    tenors: Sequence[Decimal | int | str],
    zero_rates: Sequence[Decimal | int | str],
) -> NelsonSiegelParams:
    """Deterministically fit Nelson-Siegel (beta0, beta1, beta2, tau) via tau search + OLS."""
    if len(tenors) != len(zero_rates) or len(tenors) < 3:
        raise ValueError("Nelson-Siegel fitting requires at least 3 (tenor, zero_rate) points")

    ts = [float(to_decimal(t, "tenor")) for t in tenors]
    zs = [float(to_decimal(z, "zero_rate")) for z in zero_rates]

    best_sse = float("inf")
    best_params = (zs[-1], zs[0] - zs[-1], 0.0, 2.0)

    tau_candidates = [0.25 + 0.15 * k for k in range(79)]
    for pass_num in range(2):
        for tau in tau_candidates:
            xtx = [[0.0, 0.0, 0.0] for _ in range(3)]
            xtz = [0.0, 0.0, 0.0]
            for t_i, z_i in zip(ts, zs):
                u = t_i / tau
                f1 = (1.0 - math.exp(-u)) / u if u > 1e-9 else 1.0
                f2 = f1 - math.exp(-u)
                row = [1.0, f1, f2]
                for r in range(3):
                    xtz[r] += row[r] * z_i
                    for c in range(3):
                        xtx[r][c] += row[r] * row[c]
            for d in range(3):
                xtx[d][d] += 1e-10
            b0, b1, b2 = _solve_3x3(xtx, xtz)
            sse = 0.0
            for t_i, z_i in zip(ts, zs):
                u = t_i / tau
                f1 = (1.0 - math.exp(-u)) / u if u > 1e-9 else 1.0
                f2 = f1 - math.exp(-u)
                pred = b0 + b1 * f1 + b2 * f2
                sse += (pred - z_i) ** 2
            if sse < best_sse:
                best_sse = sse
                best_params = (b0, b1, b2, tau)
        if pass_num == 0:
            center = best_params[3]
            tau_candidates = [max(0.15, center - 0.25 + 0.01 * k) for k in range(51)]

    rmse_bps = math.sqrt(best_sse / len(zs)) * 10000.0
    return NelsonSiegelParams(
        beta0=Decimal(f"{best_params[0]:.8f}"),
        beta1=Decimal(f"{best_params[1]:.8f}"),
        beta2=Decimal(f"{best_params[2]:.8f}"),
        tau=Decimal(f"{best_params[3]:.6f}"),
        rmse_bps=Decimal(f"{rmse_bps:.4f}"),
    )


def _natural_cubic_spline_coeffs(
    xs: tuple[Decimal, ...],
    ys: tuple[Decimal, ...],
) -> tuple[Decimal, ...]:
    """Compute second derivatives M_i at knots via exact Decimal Thomas algorithm."""
    n = len(xs)
    if n < 3:
        return tuple(ZERO for _ in range(n))

    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    m = n - 2
    a = [ZERO] * m
    b = [ZERO] * m
    c = [ZERO] * m
    d = [ZERO] * m

    six = Decimal("6")
    two = Decimal("2")
    for idx in range(m):
        i = idx + 1
        a[idx] = h[i - 1]
        b[idx] = two * (h[i - 1] + h[i])
        c[idx] = h[i]
        d[idx] = six * ((ys[i + 1] - ys[i]) / h[i] - (ys[i] - ys[i - 1]) / h[i - 1])

    for idx in range(1, m):
        w = a[idx] / b[idx - 1]
        b[idx] -= w * c[idx - 1]
        d[idx] -= w * d[idx - 1]

    M_mid = [ZERO] * m
    M_mid[-1] = d[-1] / b[-1]
    for idx in range(m - 2, -1, -1):
        M_mid[idx] = (d[idx] - c[idx] * M_mid[idx + 1]) / b[idx]

    return (ZERO, *M_mid, ZERO)


@dataclass(frozen=True)
class ZeroCurve:
    """Bootstrapped deterministic zero-coupon curve anchored at `reference_date`."""

    reference_date: date
    day_count: DayCountConvention
    tenors: tuple[Decimal, ...]          # Strictly increasing year fractions > 0
    zero_rates: tuple[Decimal, ...]      # Continuously compounded zero rates
    discount_factors: tuple[Decimal, ...]
    interpolation: CurveInterpolation = CurveInterpolation.LOG_LINEAR_DF
    parallel_shift: Decimal = ZERO
    point_shifts: tuple[tuple[Decimal, Decimal], ...] = ()
    spline_m: tuple[Decimal, ...] = ()

    @classmethod
    def from_nelson_siegel(
        cls,
        reference_date: date,
        params: NelsonSiegelParams,
        *,
        tenors: Sequence[Decimal | int | str] = (
            "0.25", "0.5", "1", "2", "3", "5", "7", "10", "15", "20", "30"
        ),
        day_count: DayCountConvention = DayCountConvention.ACT_365F,
    ) -> ZeroCurve:
        """Materialize a ZeroCurve from Nelson-Siegel parametric factors."""
        with with_working_context():
            ts = tuple(to_decimal(t, "tenor") for t in tenors)
            zs = tuple(nelson_siegel_zero_rate(t, params) for t in ts)
            dfs = tuple((-(z * t)).exp() for t, z in zip(ts, zs))
            spl = _natural_cubic_spline_coeffs(ts, zs)
        return cls(
            reference_date=reference_date,
            day_count=day_count,
            tenors=ts,
            zero_rates=zs,
            discount_factors=dfs,
            interpolation=CurveInterpolation.CUBIC_SPLINE,
            spline_m=spl,
        )

    def _time_from_date(self, target: date) -> Decimal:
        if target <= self.reference_date:
            return ZERO
        return year_fraction(self.reference_date, target, self.day_count)

    def _base_zero_rate(self, t: Decimal) -> Decimal:
        """Interpolate continuous zero rate at t > 0 before shifts."""
        if t <= ZERO or t <= self.tenors[0]:
            return self.zero_rates[0]
        if t >= self.tenors[-1]:
            return self.zero_rates[-1]

        idx = 0
        for i in range(len(self.tenors) - 1):
            if self.tenors[i] <= t <= self.tenors[i + 1]:
                idx = i
                break

        t0, t1 = self.tenors[idx], self.tenors[idx + 1]
        z0, z1 = self.zero_rates[idx], self.zero_rates[idx + 1]
        if t1 == t0:
            return z0
        h = t1 - t0
        w = (t - t0) / h

        if self.interpolation == CurveInterpolation.LINEAR_ZERO:
            return z0 + w * (z1 - z0)

        if self.interpolation == CurveInterpolation.LINEAR_DF:
            df0, df1 = self.discount_factors[idx], self.discount_factors[idx + 1]
            df = df0 + w * (df1 - df0)
            return -(df.ln()) / t

        if self.interpolation == CurveInterpolation.CUBIC_SPLINE and len(self.spline_m) == len(self.tenors):
            m0, m1 = self.spline_m[idx], self.spline_m[idx + 1]
            a = (t1 - t) / h
            b = (t - t0) / h
            six = Decimal("6")
            return (
                (m0 * (t1 - t) ** 3) / (six * h)
                + (m1 * (t - t0) ** 3) / (six * h)
                + (z0 - m0 * h * h / six) * a
                + (z1 - m1 * h * h / six) * b
            )

        zt0 = z0 * t0
        zt1 = z1 * t1
        zt = zt0 + w * (zt1 - zt0)
        return zt / t

    def _shift_at(self, t: Decimal) -> Decimal:
        shift = self.parallel_shift
        if not self.point_shifts:
            return shift
        pts = self.point_shifts
        if t <= pts[0][0]:
            return shift + pts[0][1]
        if t >= pts[-1][0]:
            return shift + pts[-1][1]
        for i in range(len(pts) - 1):
            t0, s0 = pts[i]
            t1, s1 = pts[i + 1]
            if t0 <= t <= t1:
                w = (t - t0) / (t1 - t0) if t1 > t0 else ZERO
                return shift + s0 + w * (s1 - s0)
        return shift

    def zero_rate(self, t_or_date: Decimal | int | str | date) -> Decimal:
        """Continuously compounded zero rate at time `t` or date."""
        with with_working_context():
            t = (
                self._time_from_date(t_or_date)
                if isinstance(t_or_date, date)
                else to_decimal(t_or_date, "t")
            )
            return self._base_zero_rate(t) + self._shift_at(t)

    def discount_factor(self, t_or_date: Decimal | int | str | date) -> Decimal:
        """Exact discount factor DF(t) = exp(-z(t) * t)."""
        with with_working_context():
            t = (
                self._time_from_date(t_or_date)
                if isinstance(t_or_date, date)
                else to_decimal(t_or_date, "t")
            )
            if t <= ZERO:
                return ONE
            z = self._base_zero_rate(t) + self._shift_at(t)
            return (-(z * t)).exp()

    def forward_rate(
        self,
        start: date,
        end: date,
        day_count: DayCountConvention | None = None,
    ) -> Decimal:
        """Simple forward rate L(start, end) implied by the curve."""
        if end <= start:
            raise ValueError(f"end ({end}) must be after start ({start})")
        dc = day_count or self.day_count
        with with_working_context():
            df1 = self.discount_factor(start)
            df2 = self.discount_factor(end)
            tau = year_fraction(start, end, dc)
            return (df1 / df2 - ONE) / tau

    def period_forward_rate(self, t1: Decimal | int | str, t2: Decimal | int | str) -> Decimal:
        """Continuously compounded forward rate f(t1, t2) between year fractions t1 < t2."""
        a = to_decimal(t1, "t1")
        b = to_decimal(t2, "t2")
        if b <= a:
            raise ValueError("t2 must be strictly greater than t1")
        with with_working_context():
            z1 = self.zero_rate(a) if a > ZERO else ZERO
            z2 = self.zero_rate(b)
            return (z2 * b - z1 * a) / (b - a)

    def instantaneous_forward_rate(self, t: Decimal | int | str) -> Decimal:
        """Approximate instantaneous forward rate f(t) = d/dt(z(t)*t)."""
        tv = to_decimal(t, "t")
        dt = Decimal("0.005")
        t1 = max(Decimal("0.001"), tv - dt)
        t2 = tv + dt
        return self.period_forward_rate(t1, t2)

    def par_yield(self, maturity_years: Decimal | int | str, frequency: int = 2) -> Decimal:
        """Implied par bond yield (periodic compounding at `frequency`) for `maturity_years`."""
        T = to_decimal(maturity_years, "maturity_years")
        if T <= ZERO:
            raise ValueError("maturity_years must be positive")
        if frequency <= 0:
            raise ValueError("frequency must be positive")

        with with_working_context():
            dt = ONE / Decimal(frequency)
            pay_times: list[Decimal] = []
            cur = T
            while cur > ZERO:
                pay_times.append(cur)
                cur -= dt
            pay_times.reverse()

            annuity = ZERO
            prev_t = ZERO
            for pt in pay_times:
                acc = pt - prev_t
                annuity += acc * self.discount_factor(pt)
                prev_t = pt
            df_mat = self.discount_factor(T)
            return (ONE - df_mat) / annuity

    def with_parallel_shift(self, shift_decimal: Decimal | int | str) -> ZeroCurve:
        """Return a new ZeroCurve shifted in parallel by `shift_decimal`."""
        s = to_decimal(shift_decimal, "shift_decimal")
        return ZeroCurve(
            reference_date=self.reference_date,
            day_count=self.day_count,
            tenors=self.tenors,
            zero_rates=self.zero_rates,
            discount_factors=self.discount_factors,
            interpolation=self.interpolation,
            parallel_shift=self.parallel_shift + s,
            point_shifts=self.point_shifts,
            spline_m=self.spline_m,
        )

    def with_steepener_twist(
        self,
        short_shift_bps: Decimal | int | str,
        long_shift_bps: Decimal | int | str,
        *,
        short_anchor: Decimal = Decimal("2"),
        long_anchor: Decimal = Decimal("10"),
    ) -> ZeroCurve:
        """Apply a linear steepening/flattening twist anchored at (short_anchor, long_anchor)."""
        s_short = to_decimal(short_shift_bps, "short_shift_bps") / TEN_THOUSAND
        s_long = to_decimal(long_shift_bps, "long_shift_bps") / TEN_THOUSAND
        pts = ((short_anchor, s_short), (long_anchor, s_long))
        return ZeroCurve(
            reference_date=self.reference_date,
            day_count=self.day_count,
            tenors=self.tenors,
            zero_rates=self.zero_rates,
            discount_factors=self.discount_factors,
            interpolation=self.interpolation,
            parallel_shift=self.parallel_shift,
            point_shifts=pts,
            spline_m=self.spline_m,
        )

    def with_key_rate_tent_bump(
        self,
        key_tenors: Sequence[Decimal | int | str],
        bump_index: int,
        bump_decimal: Decimal | int | str,
    ) -> ZeroCurve:
        """Return a ZeroCurve perturbed by a triangular tent at `key_tenors[bump_index]`."""
        k_tenors = [to_decimal(k, "key_tenor") for k in key_tenors]
        if not (0 <= bump_index < len(k_tenors)):
            raise IndexError(f"bump_index {bump_index} out of range for {len(k_tenors)} key tenors")
        b = to_decimal(bump_decimal, "bump_decimal")
        pts = tuple((kt, b if i == bump_index else ZERO) for i, kt in enumerate(k_tenors))
        return ZeroCurve(
            reference_date=self.reference_date,
            day_count=self.day_count,
            tenors=self.tenors,
            zero_rates=self.zero_rates,
            discount_factors=self.discount_factors,
            interpolation=self.interpolation,
            parallel_shift=self.parallel_shift,
            point_shifts=pts,
            spline_m=self.spline_m,
        )


def compute_bootstrap_residuals(
    curve: ZeroCurve,
    instruments: Sequence[CurveInstrument],
) -> list[dict[str, str | float]]:
    """Measure model vs. market quote residuals (in bps) across all calibration instruments."""
    out: list[dict[str, str | float]] = []
    with with_working_context():
        for inst in sorted(instruments, key=lambda x: x.tenor_years):
            t = inst.tenor_years
            if inst.instrument_type == "zero":
                model_rate = curve.zero_rate(t)
            elif inst.instrument_type == "deposit":
                df = curve.discount_factor(t)
                model_rate = (ONE / df - ONE) / t
            else:
                model_rate = curve.par_yield(t, frequency=inst.frequency)
            res_bps = (model_rate - inst.rate) * TEN_THOUSAND
            out.append({
                "tenor_years": float(t),
                "instrument_type": inst.instrument_type,
                "market_rate_pct": float(inst.rate * HUNDRED),
                "model_rate_pct": float(model_rate * HUNDRED),
                "residual_bps": float(res_bps),
            })
    return out


def bootstrap_zero_curve(
    reference_date: date,
    instruments: Sequence[CurveInstrument],
    *,
    day_count: DayCountConvention = DayCountConvention.ACT_365F,
    interpolation: CurveInterpolation = CurveInterpolation.LOG_LINEAR_DF,
) -> ZeroCurve:
    """Bootstrap a ZeroCurve chronologically from deposits, zero quotes, and par bonds."""
    if not instruments:
        raise ValueError("Cannot bootstrap ZeroCurve from empty instruments list")

    sorted_inst = sorted(instruments, key=lambda ins: ins.tenor_years)
    for i in range(1, len(sorted_inst)):
        if sorted_inst[i].tenor_years <= sorted_inst[i - 1].tenor_years:
            raise ValueError(
                f"Duplicate tenor_years {sorted_inst[i].tenor_years} in curve instruments"
            )

    tenors: list[Decimal] = []
    zeros: list[Decimal] = []
    dfs: list[Decimal] = []

    with with_working_context():
        for inst in sorted_inst:
            t = inst.tenor_years
            r = inst.rate

            if inst.instrument_type == "zero":
                z = r
                df = (-(z * t)).exp()
            elif inst.instrument_type == "deposit":
                denom = ONE + r * t
                if denom <= ZERO:
                    raise ValueError(f"Invalid deposit rate {r} at tenor {t}")
                df = ONE / denom
                z = -(df.ln()) / t
            else:
                dt = ONE / Decimal(inst.frequency)
                pay_times: list[Decimal] = []
                cur = t
                while cur > ZERO:
                    pay_times.append(cur)
                    cur -= dt
                pay_times.reverse()

                cfs: list[tuple[Decimal, Decimal]] = []
                prev = ZERO
                for idx, pt in enumerate(pay_times):
                    acc = pt - prev
                    cf = r * acc
                    if idx == len(pay_times) - 1:
                        cf += ONE
                    cfs.append((pt, cf))
                    prev = pt

                boot_interp = (
                    CurveInterpolation.LINEAR_ZERO
                    if interpolation == CurveInterpolation.CUBIC_SPLINE
                    else interpolation
                )

                def _par_error(z_cand: Decimal) -> Decimal:
                    trial = ZeroCurve(
                        reference_date=reference_date,
                        day_count=day_count,
                        tenors=tuple(tenors + [t]),
                        zero_rates=tuple(zeros + [z_cand]),
                        discount_factors=tuple(dfs + [(-(z_cand * t)).exp()]),
                        interpolation=boot_interp,
                    )
                    pv = sum((cf * trial.discount_factor(pt) for pt, cf in cfs), ZERO)
                    return pv - ONE

                z_lo = Decimal("-0.25")
                z_hi = Decimal("1.50")
                f_lo = _par_error(z_lo)
                f_hi = _par_error(z_hi)
                while f_lo < ZERO:
                    z_lo -= Decimal("0.25")
                    f_lo = _par_error(z_lo)
                while f_hi > ZERO:
                    z_hi += Decimal("0.50")
                    f_hi = _par_error(z_hi)

                z = r if z_lo < r < z_hi else (z_lo + z_hi) / Decimal("2")
                for it_idx in range(100):
                    err = _par_error(z)
                    if abs(err) <= Decimal("1E-14") or (z_hi - z_lo) <= Decimal("1E-14"):
                        break
                    if err > ZERO:
                        z_lo, f_lo = z, err
                    else:
                        z_hi, f_hi = z, err
                    if it_idx % 2 == 0 and f_hi != f_lo:
                        sec = z_hi - f_hi * (z_hi - z_lo) / (f_hi - f_lo)
                        z = sec if z_lo < sec < z_hi else (z_lo + z_hi) / Decimal("2")
                    else:
                        z = (z_lo + z_hi) / Decimal("2")
                df = (-(z * t)).exp()

            tenors.append(t)
            zeros.append(z)
            dfs.append(df)

        spl = (
            _natural_cubic_spline_coeffs(tuple(tenors), tuple(zeros))
            if interpolation == CurveInterpolation.CUBIC_SPLINE
            else ()
        )

        # Global refinement for CUBIC_SPLINE so intermediate coupons use the final C^2 spline
        if interpolation == CurveInterpolation.CUBIC_SPLINE and len(tenors) >= 3:
            for _ in range(25):
                max_res = ZERO
                spl_curve = ZeroCurve(
                    reference_date=reference_date,
                    day_count=day_count,
                    tenors=tuple(tenors),
                    zero_rates=tuple(zeros),
                    discount_factors=tuple(dfs),
                    interpolation=CurveInterpolation.CUBIC_SPLINE,
                    spline_m=spl,
                )
                for idx_inst, inst in enumerate(sorted_inst):
                    if inst.instrument_type == "par_bond":
                        model_p = spl_curve.par_yield(inst.tenor_years, frequency=inst.frequency)
                        diff = model_p - inst.rate
                        if abs(diff) > max_res:
                            max_res = abs(diff)
                        zeros[idx_inst] -= diff
                        dfs[idx_inst] = (-(zeros[idx_inst] * tenors[idx_inst])).exp()
                spl = _natural_cubic_spline_coeffs(tuple(tenors), tuple(zeros))
                if max_res <= Decimal("1E-13"):
                    break

    return ZeroCurve(
        reference_date=reference_date,
        day_count=day_count,
        tenors=tuple(tenors),
        zero_rates=tuple(zeros),
        discount_factors=tuple(dfs),
        interpolation=interpolation,
        spline_m=spl,
    )

"""Single-bond deterministic Decimal pricing engine, accrued interest, YTM solver,
yield-to-worst for embedded options, and line-by-line `--explain` audit trace.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from daycount import DayCountConvention, year_fraction
from rounding import (
    HUNDRED,
    ONE,
    RoundingProfile,
    ZERO,
    get_rounding_profile,
    quantize_dp,
    reconcile_clean_dirty,
    to_decimal,
    with_working_context,
)
from schedule import BondSchedule, SchedulePeriod, generate_schedule
from schema import CouponType, TermSheet, YieldCompounding

if TYPE_CHECKING:
    from curve import ZeroCurve

_PRICE_TOL = Decimal("1E-12")
_YIELD_TOL = Decimal("1E-14")
_MAX_ITER = 100


@dataclass(frozen=True)
class CashFlowAuditRow:
    """Line-by-line cash-flow valuation entry for trader explainability."""

    period_index: int
    accrual_start: date
    accrual_end: date
    payment_date: date
    actual_accrual_days: int
    day_count_fraction: Decimal
    coupon_rate: Decimal
    coupon_cf_per_100: Decimal
    principal_cf_per_100: Decimal
    total_cf_per_100: Decimal
    years_from_settlement: Decimal
    discount_rate: Decimal
    discount_factor: Decimal
    pv_per_100: Decimal
    is_ex_coupon: bool


@dataclass(frozen=True)
class AccruedResult:
    """Exact and rounded accrued interest details."""

    accrued_exact_per_100: Decimal
    accrued_rounded_per_100: Decimal
    is_ex_coupon: bool
    current_period_index: int | None


@dataclass(frozen=True)
class PricingResult:
    """Complete deterministic valuation result for a single bond."""

    instrument_id: str
    settlement_date: date
    yield_compounding: YieldCompounding
    compounding_frequency: int
    rounding_profile: str
    ytm_exact: Decimal
    ytm_rounded: Decimal
    clean_price_exact: Decimal
    dirty_price_exact: Decimal
    accrued_exact: Decimal
    clean_price_rounded: Decimal
    dirty_price_rounded: Decimal
    accrued_rounded: Decimal
    settlement_cash_amount: Decimal
    is_ex_coupon: bool
    cash_flows: tuple[CashFlowAuditRow, ...]


@dataclass(frozen=True)
class YieldToWorstResult:
    """Yield-to-maturity, yield-to-call/put candidates, and yield-to-worst."""

    ytm: Decimal
    yield_to_worst: Decimal
    worst_date: date
    worst_type: str  # "maturity", "call", or "put"
    call_yields: tuple[tuple[date, Decimal], ...]
    put_yields: tuple[tuple[date, Decimal], ...]


def _compounding_frequency(ts: TermSheet) -> int:
    f = ts.coupon.frequency.periods_per_year
    return f if f > 0 else 1


def _resolve_period_coupon_cf(
    ts: TermSheet,
    p: SchedulePeriod,
    curve: ZeroCurve | None = None,
) -> tuple[Decimal, Decimal]:
    """Return (coupon_rate, coupon_cf_per_100) for period `p`, projecting floating via `curve` if needed."""
    if p.coupon_rate is not None and p.coupon_per_100 is not None:
        return p.coupon_rate, p.coupon_per_100

    if ts.coupon.type != CouponType.FLOATING or ts.coupon.floating is None:
        raise ValueError(f"Period {p.period_index} missing coupon rate")

    if curve is None:
        raise ValueError(
            f"Floating period {p.period_index} (fixing {p.fixing_date}) has no fixing "
            "and no ZeroCurve was provided for forward projection"
        )

    fl = ts.coupon.floating
    fwd_rate = curve.forward_rate(p.accrual_start, p.accrual_end, ts.coupon.day_count)
    with with_working_context():
        eff = fwd_rate + (fl.spread_bps / Decimal("10000"))
        if fl.floor_rate is not None and eff < fl.floor_rate:
            eff = fl.floor_rate
        if fl.cap_rate is not None and eff > fl.cap_rate:
            eff = fl.cap_rate
        cf = p.notional_start_pct * eff * p.day_count_fraction
        return eff, cf


def compute_accrued_interest(
    ts: TermSheet,
    schedule: BondSchedule | None = None,
    curve: ZeroCurve | None = None,
) -> AccruedResult:
    """Compute exact & rounded accrued interest per 100 face value on settlement_date."""
    sched = schedule or generate_schedule(ts)
    profile = get_rounding_profile(ts.pricing_conventions.rounding_profile)
    settle = sched.settlement_date

    if (
        ts.coupon.type in (CouponType.ZERO, CouponType.TBILL)
        or settle <= ts.issue_date
        or (ts.maturity_date is not None and settle >= ts.maturity_date)
    ):
        return AccruedResult(
            accrued_exact_per_100=ZERO,
            accrued_rounded_per_100=quantize_dp(ZERO, profile.accrued_dp, profile.rounding_mode),
            is_ex_coupon=False,
            current_period_index=None,
        )

    freq = _compounding_frequency(ts)
    active: SchedulePeriod | None = None
    for p in sched.periods:
        if p.accrual_start <= settle < p.accrual_end:
            active = p
            break

    # Edge case: unadjusted accrual_end < payment_date (holiday shift) and settle fell in between
    if active is None:
        for p in sched.periods:
            if p.accrual_start <= settle < p.payment_date:
                active = p
                break

    if active is None:
        return AccruedResult(
            accrued_exact_per_100=ZERO,
            accrued_rounded_per_100=quantize_dp(ZERO, profile.accrued_dp, profile.rounding_mode),
            is_ex_coupon=False,
            current_period_index=None,
        )

    is_ex = (
        active.ex_coupon_date is not None
        and settle >= active.ex_coupon_date
        and settle < active.payment_date
    )
    c_rate, _ = _resolve_period_coupon_cf(ts, active, curve=curve)

    with with_working_context(profile.rounding_mode):
        if settle == active.accrual_start and not is_ex:
            accrued_exact = ZERO
        elif is_ex:
            if settle < active.accrual_end:
                rem_dcf = year_fraction(
                    settle,
                    active.accrual_end,
                    ts.coupon.day_count,
                    ref_start=active.accrual_start,
                    ref_end=active.accrual_end,
                    frequency_per_year=freq,
                    termination_date=ts.maturity_date,
                    stub_direction="forward" if active.stub_direction == "forward" else "backward",
                    end_of_month=ts.schedule_conventions.end_of_month,
                )
                accrued_exact = -(active.notional_start_pct * c_rate * rem_dcf)
            else:
                accrued_exact = ZERO
        else:
            acc_dcf = year_fraction(
                active.accrual_start,
                settle,
                ts.coupon.day_count,
                ref_start=active.accrual_start,
                ref_end=active.accrual_end,
                frequency_per_year=freq,
                termination_date=ts.maturity_date,
                stub_direction="forward" if active.stub_direction == "forward" else "backward",
                end_of_month=ts.schedule_conventions.end_of_month,
            )
            accrued_exact = active.notional_start_pct * c_rate * acc_dcf

    accrued_rounded = quantize_dp(accrued_exact, profile.accrued_dp, profile.rounding_mode)
    return AccruedResult(
        accrued_exact_per_100=accrued_exact,
        accrued_rounded_per_100=accrued_rounded,
        is_ex_coupon=is_ex,
        current_period_index=active.period_index,
    )


@dataclass(frozen=True)
class _CashFlowItem:
    period: SchedulePeriod
    coupon_rate: Decimal
    coupon_cf: Decimal
    principal_cf: Decimal
    total_cf: Decimal
    years_from_settle: Decimal
    is_ex_coupon: bool


def _build_future_cashflows(
    ts: TermSheet,
    sched: BondSchedule,
    curve: ZeroCurve | None = None,
) -> list[_CashFlowItem]:
    """Build future cash flows and additive day-count times from settlement_date."""
    settle = sched.settlement_date
    freq = ts.coupon.frequency.periods_per_year
    freq_arg = freq if freq > 0 else None
    eom = ts.schedule_conventions.end_of_month

    items: list[_CashFlowItem] = []
    cum_years = ZERO
    started = False

    with with_working_context():
        if settle < ts.issue_date:
            cum_years = year_fraction(
                settle,
                ts.issue_date,
                ts.coupon.day_count,
                ref_start=sched.periods[0].accrual_start,
                ref_end=sched.periods[0].accrual_end,
                frequency_per_year=freq_arg,
                termination_date=ts.maturity_date,
                end_of_month=eom,
            )
            started = True

        for p in sched.periods:
            if p.payment_date <= settle:
                continue

            if not started:
                if settle >= p.accrual_end:
                    # Settling between unadjusted accrual_end and holiday-shifted payment_date
                    dt_years = ZERO
                else:
                    dt_years = year_fraction(
                        settle,
                        p.accrual_end,
                        ts.coupon.day_count,
                        ref_start=p.accrual_start,
                        ref_end=p.accrual_end,
                        frequency_per_year=freq_arg,
                        termination_date=ts.maturity_date,
                        stub_direction="forward" if p.stub_direction == "forward" else "backward",
                        end_of_month=eom,
                    )
                cum_years = dt_years
                started = True
            else:
                cum_years += p.day_count_fraction

            c_rate, c_cf = _resolve_period_coupon_cf(ts, p, curve=curve)
            is_ex = (
                p.ex_coupon_date is not None
                and settle >= p.ex_coupon_date
                and settle < p.payment_date
            )
            eff_coupon = ZERO if is_ex else c_cf
            eff_principal = p.principal_per_100
            total_cf = eff_coupon + eff_principal

            if total_cf == ZERO and not is_ex:
                continue

            items.append(
                _CashFlowItem(
                    period=p,
                    coupon_rate=c_rate,
                    coupon_cf=eff_coupon,
                    principal_cf=eff_principal,
                    total_cf=total_cf,
                    years_from_settle=cum_years,
                    is_ex_coupon=is_ex,
                )
            )

    return items


def _discount_factor(
    ytm: Decimal,
    t: Decimal,
    compounding: YieldCompounding,
    freq: int,
) -> Decimal:
    if t == ZERO:
        return ONE
    if compounding == YieldCompounding.PERIODIC:
        base = ONE + (ytm / Decimal(freq))
        if base <= ZERO:
            raise ValueError(f"Yield {ytm} violates periodic compounding domain (1 + y/f <= 0)")
        return base ** (-(Decimal(freq) * t))
    if compounding == YieldCompounding.ANNUAL:
        base = ONE + ytm
        if base <= ZERO:
            raise ValueError(f"Yield {ytm} violates annual compounding domain (1 + y <= 0)")
        return base ** (-t)
    if compounding == YieldCompounding.CONTINUOUS:
        return (-(ytm * t)).exp()
    raise ValueError(f"Unsupported yield compounding: {compounding}")


def _pv_and_deriv(
    items: list[_CashFlowItem],
    ytm: Decimal,
    compounding: YieldCompounding,
    freq: int,
) -> tuple[Decimal, Decimal]:
    """Evaluate exact dirty price and dP/dy."""
    dirty = ZERO
    deriv = ZERO
    freq_d = Decimal(freq)

    if compounding == YieldCompounding.PERIODIC:
        base = ONE + (ytm / freq_d)
        if base <= ZERO:
            raise ValueError(f"Yield {ytm} outside domain")
        for it in items:
            t = it.years_from_settle
            df = ONE if t == ZERO else base ** (-(freq_d * t))
            pv = it.total_cf * df
            dirty += pv
            if t > ZERO:
                deriv -= pv * t / base
        return dirty, deriv

    if compounding == YieldCompounding.ANNUAL:
        base = ONE + ytm
        if base <= ZERO:
            raise ValueError(f"Yield {ytm} outside domain")
        for it in items:
            t = it.years_from_settle
            df = ONE if t == ZERO else base ** (-t)
            pv = it.total_cf * df
            dirty += pv
            if t > ZERO:
                deriv -= pv * t / base
        return dirty, deriv

    if compounding == YieldCompounding.CONTINUOUS:
        for it in items:
            t = it.years_from_settle
            df = ONE if t == ZERO else (-(ytm * t)).exp()
            pv = it.total_cf * df
            dirty += pv
            if t > ZERO:
                deriv -= pv * t
        return dirty, deriv

    raise ValueError(f"Unsupported yield compounding: {compounding}")


def _perpetuity_tail_value(
    coupon_per_period: Decimal,
    ytm: Decimal,
    comp: YieldCompounding,
    freq: int,
) -> Decimal:
    """Closed-form PV of infinite coupon stream immediately after a coupon payment."""
    if ytm <= ZERO:
        raise ValueError(f"Perpetual bond yield must be strictly positive (y > 0), got {ytm}")
    freq_d = Decimal(freq)
    if comp == YieldCompounding.PERIODIC:
        return coupon_per_period / (ytm / freq_d)
    if comp == YieldCompounding.ANNUAL:
        eff_per = ((ONE + ytm) ** (ONE / freq_d)) - ONE
        return coupon_per_period / eff_per
    if comp == YieldCompounding.CONTINUOUS:
        eff_per = (ytm / freq_d).exp() - ONE
        return coupon_per_period / eff_per
    raise ValueError(f"Unsupported yield compounding: {comp}")


def _perpetuity_dirty_price(
    items: list[_CashFlowItem],
    ytm: Decimal,
    comp: YieldCompounding,
    freq: int,
) -> Decimal:
    """Exact closed-form dirty price for a perpetual bond (next coupon + infinite tail)."""
    if not items:
        raise ValueError("Perpetual bond requires at least one future coupon period")
    first = items[0]
    t_next = first.years_from_settle
    # Regular periodic coupon (fallback to first period coupon if regular)
    c_per = items[1].coupon_cf if len(items) > 1 else first.coupon_cf
    tail_after_first = _perpetuity_tail_value(c_per, ytm, comp, freq)
    df_first = _discount_factor(ytm, t_next, comp, freq)
    return (first.coupon_cf + tail_after_first) * df_first


def _solve_perpetuity_ytm(
    items: list[_CashFlowItem],
    target_dirty: Decimal,
    comp: YieldCompounding,
    freq: int,
) -> Decimal:
    """Solve YTM for a perpetual bond using bracketed bisection/secant."""
    if target_dirty <= ZERO:
        raise ValueError(f"Target dirty price must be positive, got {target_dirty}")
    y_lo = Decimal("1E-6")
    y_hi = Decimal("0.20")
    while _perpetuity_dirty_price(items, y_lo, comp, freq) < target_dirty:
        y_lo /= Decimal("2")
        if y_lo < Decimal("1E-12"):
            raise ValueError("Target dirty price exceeds maximum perpetuity value")
    while _perpetuity_dirty_price(items, y_hi, comp, freq) > target_dirty:
        y_hi *= Decimal("2")
        if y_hi > Decimal("100"):
            raise ValueError("Target dirty price implies extreme perpetuity yield > 10000%")

    for idx in range(100):
        mid = (y_lo + y_hi) / Decimal("2")
        p_mid = _perpetuity_dirty_price(items, mid, comp, freq)
        err = p_mid - target_dirty
        if abs(err) <= _PRICE_TOL or (y_hi - y_lo) <= _YIELD_TOL:
            return mid
        if err > ZERO:
            y_lo = mid
        else:
            y_hi = mid
    return (y_lo + y_hi) / Decimal("2")


def _finalize_result(
    ts: TermSheet,
    sched: BondSchedule,
    accrued: AccruedResult,
    items: list[_CashFlowItem],
    ytm_exact: Decimal,
    profile: RoundingProfile,
) -> PricingResult:
    comp = ts.pricing_conventions.yield_compounding
    freq = _compounding_frequency(ts)

    with with_working_context(profile.rounding_mode):
        rows: list[CashFlowAuditRow] = []
        dirty_exact = ZERO
        for it in items:
            df = _discount_factor(ytm_exact, it.years_from_settle, comp, freq)
            pv = it.total_cf * df
            dirty_exact += pv
            rows.append(
                CashFlowAuditRow(
                    period_index=it.period.period_index,
                    accrual_start=it.period.accrual_start,
                    accrual_end=it.period.accrual_end,
                    payment_date=it.period.payment_date,
                    actual_accrual_days=(it.period.accrual_end - it.period.accrual_start).days,
                    day_count_fraction=it.period.day_count_fraction,
                    coupon_rate=it.coupon_rate,
                    coupon_cf_per_100=it.coupon_cf,
                    principal_cf_per_100=it.principal_cf,
                    total_cf_per_100=it.total_cf,
                    years_from_settlement=it.years_from_settle,
                    discount_rate=ytm_exact,
                    discount_factor=df,
                    pv_per_100=pv,
                    is_ex_coupon=it.is_ex_coupon,
                )
            )

        if ts.coupon.type == CouponType.PERPETUAL:
            dirty_exact = _perpetuity_dirty_price(items, ytm_exact, comp, freq)

        clean_exact = dirty_exact - accrued.accrued_exact_per_100
        clean_out, accrued_out, dirty_out = reconcile_clean_dirty(
            dirty_exact, accrued.accrued_exact_per_100, profile
        )
        ytm_out = quantize_dp(ytm_exact, profile.rate_dp, profile.rounding_mode)
        cash_amt = quantize_dp(
            (ts.face_value * dirty_out) / HUNDRED,
            profile.cash_dp,
            profile.rounding_mode,
        )

    return PricingResult(
        instrument_id=ts.instrument_id,
        settlement_date=sched.settlement_date,
        yield_compounding=comp,
        compounding_frequency=freq,
        rounding_profile=profile.name.value,
        ytm_exact=ytm_exact,
        ytm_rounded=ytm_out,
        clean_price_exact=clean_exact,
        dirty_price_exact=dirty_exact,
        accrued_exact=accrued.accrued_exact_per_100,
        clean_price_rounded=clean_out,
        dirty_price_rounded=dirty_out,
        accrued_rounded=accrued_out,
        settlement_cash_amount=cash_amt,
        is_ex_coupon=accrued.is_ex_coupon,
        cash_flows=tuple(rows),
    )


def price_from_yield(
    ts: TermSheet,
    ytm: Decimal | int | str,
    *,
    schedule: BondSchedule | None = None,
    curve: ZeroCurve | None = None,
) -> PricingResult:
    """Price a bond deterministically from its yield to maturity."""
    y = to_decimal(ytm, "ytm")
    sched = schedule or generate_schedule(ts)
    profile = get_rounding_profile(ts.pricing_conventions.rounding_profile)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
    items = _build_future_cashflows(ts, sched, curve=curve)
    return _finalize_result(ts, sched, accrued, items, y, profile)


def _solve_ytm_items(
    items: list[_CashFlowItem],
    target_dirty: Decimal,
    comp: YieldCompounding,
    freq: int,
    initial_guess: Decimal,
) -> Decimal:
    """Safeguarded Newton-Raphson with bracketed Illinois/bisection fallback."""
    if not items:
        raise ValueError("Cannot solve YTM when there are no remaining future cash flows")
    if target_dirty <= ZERO:
        raise ValueError(f"Target dirty price must be positive, got {target_dirty}")

    # Domain lower bound: y > -freq for periodic, y > -1 for annual, unbounded for continuous
    if comp == YieldCompounding.PERIODIC:
        domain_min = -Decimal(freq) + Decimal("1E-6")
    elif comp == YieldCompounding.ANNUAL:
        domain_min = Decimal("-1") + Decimal("1E-6")
    else:
        domain_min = Decimal("-50")

    def f(y: Decimal) -> tuple[Decimal, Decimal]:
        p, dp = _pv_and_deriv(items, y, comp, freq)
        return p - target_dirty, dp

    # Check if all cash flows are at t == 0
    if all(it.years_from_settle == ZERO for it in items):
        raise ValueError("All cash flows occur at t=0; YTM is undefined")

    # 1. Bracket the root: f(y_low) >= 0 >= f(y_high)
    y_low = max(domain_min, min(initial_guess, ZERO))
    f_low, _ = f(y_low)
    step_down = Decimal("0.05")
    while f_low < ZERO:
        if y_low <= domain_min:
            raise ValueError(
                f"Target dirty price {target_dirty} exceeds maximum possible PV within domain"
            )
        if comp == YieldCompounding.CONTINUOUS:
            y_low = max(domain_min, y_low - step_down)
            step_down *= Decimal("2")
        else:
            # Halve distance toward domain_min
            y_low = (y_low + domain_min) / Decimal("2")
            if y_low - domain_min < Decimal("1E-7"):
                y_low = domain_min
        f_low, _ = f(y_low)
        if abs(f_low) <= _PRICE_TOL:
            return y_low

    y_high = max(y_low + Decimal("0.01"), initial_guess)
    f_high, _ = f(y_high)
    step_up = Decimal("0.20")
    for _ in range(80):
        if f_high <= ZERO:
            break
        y_high += step_up
        step_up *= Decimal("2")
        f_high, _ = f(y_high)
    else:
        raise ValueError(
            f"Unable to bracket upper yield for target dirty price {target_dirty}"
        )

    if abs(f_high) <= _PRICE_TOL:
        return y_high

    # 2. Safeguarded Newton-Raphson + Illinois/Bisection fallback
    y = min(max(initial_guess, y_low), y_high)
    if y == y_low or y == y_high:
        y = (y_low + y_high) / Decimal("2")

    prev_abs_f = abs(f_low) + abs(f_high)
    for it_idx in range(_MAX_ITER):
        f_val, df_val = f(y)
        if abs(f_val) <= _PRICE_TOL or (y_high - y_low) <= _YIELD_TOL:
            return y

        # Tighten bracket
        if f_val > ZERO:
            y_low, f_low = y, f_val
        else:
            y_high, f_high = y, f_val

        # Try Newton step
        use_fallback = True
        y_next = y
        if df_val != ZERO:
            cand = y - (f_val / df_val)
            if y_low < cand < y_high:
                y_next = cand
                use_fallback = False

        if use_fallback or (it_idx > 12 and abs(f_val) > prev_abs_f * Decimal("0.9")):
            # Alternate secant/Illinois and bisection for guaranteed contraction
            if it_idx % 2 == 0 and f_high != f_low:
                sec = y_high - f_high * (y_high - y_low) / (f_high - f_low)
                if y_low < sec < y_high:
                    y_next = sec
                else:
                    y_next = (y_low + y_high) / Decimal("2")
            else:
                y_next = (y_low + y_high) / Decimal("2")

        prev_abs_f = abs(f_val)
        y = y_next

    return (y_low + y_high) / Decimal("2")


def yield_from_price(
    ts: TermSheet,
    price_pct: Decimal | int | str,
    *,
    is_clean: bool = True,
    schedule: BondSchedule | None = None,
    curve: ZeroCurve | None = None,
) -> PricingResult:
    """Solve YTM from a clean or dirty price per 100 face value."""
    px = to_decimal(price_pct, "price_pct")
    sched = schedule or generate_schedule(ts)
    profile = get_rounding_profile(ts.pricing_conventions.rounding_profile)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
    items = _build_future_cashflows(ts, sched, curve=curve)

    with with_working_context(profile.rounding_mode):
        target_dirty = px + accrued.accrued_exact_per_100 if is_clean else px
        if ts.coupon.type == CouponType.PERPETUAL:
            ytm_exact = _solve_perpetuity_ytm(
                items,
                target_dirty,
                ts.pricing_conventions.yield_compounding,
                _compounding_frequency(ts),
            )
        else:
            guess = ts.coupon.rate if ts.coupon.rate > ZERO else Decimal("0.07")
            ytm_exact = _solve_ytm_items(
                items,
                target_dirty,
                ts.pricing_conventions.yield_compounding,
                _compounding_frequency(ts),
                guess,
            )

    return _finalize_result(ts, sched, accrued, items, ytm_exact, profile)


def yield_to_worst(
    ts: TermSheet,
    price_pct: Decimal | int | str,
    *,
    is_clean: bool = True,
    schedule: BondSchedule | None = None,
    curve: ZeroCurve | None = None,
) -> YieldToWorstResult:
    """Compute YTM plus Yield-to-Call, Yield-to-Put, and Yield-to-Worst for callable/putable bonds."""
    sched = schedule or generate_schedule(ts)
    base_res = yield_from_price(ts, price_pct, is_clean=is_clean, schedule=sched, curve=curve)
    accrued = compute_accrued_interest(ts, schedule=sched, curve=curve)
    px = to_decimal(price_pct, "price_pct")
    profile = get_rounding_profile(ts.pricing_conventions.rounding_profile)

    with with_working_context(profile.rounding_mode):
        target_dirty = px + accrued.accrued_exact_per_100 if is_clean else px
        comp = ts.pricing_conventions.yield_compounding
        freq = _compounding_frequency(ts)
        guess = base_res.ytm_exact

        def _exercise_yield(ex_date: date, ex_price_pct: Decimal) -> Decimal:
            # Truncate schedule at exercise date and redeem outstanding notional at ex_price_pct
            sub_items: list[_CashFlowItem] = []
            full_items = _build_future_cashflows(ts, sched, curve=curve)
            for it in full_items:
                if it.period.payment_date < ex_date:
                    sub_items.append(it)
                elif it.period.payment_date == ex_date:
                    redemption = it.period.notional_start_pct * ex_price_pct / HUNDRED
                    sub_items.append(
                        _CashFlowItem(
                            period=it.period,
                            coupon_rate=it.coupon_rate,
                            coupon_cf=it.coupon_cf,
                            principal_cf=redemption,
                            total_cf=it.coupon_cf + redemption,
                            years_from_settle=it.years_from_settle,
                            is_ex_coupon=it.is_ex_coupon,
                        )
                    )
                    break
                else:
                    # Exercise occurs inside this period: accrue stub coupon up to ex_date + redemption
                    start_ref = max(sched.settlement_date, it.period.accrual_start)
                    # Total time from settlement to ex_date
                    prev_t = (
                        sub_items[-1].years_from_settle
                        if sub_items
                        else max(ZERO, it.years_from_settle - it.period.day_count_fraction)
                    )
                    dt_ex = year_fraction(
                        start_ref,
                        ex_date,
                        ts.coupon.day_count,
                        ref_start=it.period.accrual_start,
                        ref_end=it.period.accrual_end,
                        frequency_per_year=ts.coupon.frequency.periods_per_year or None,
                        termination_date=ex_date,
                        end_of_month=ts.schedule_conventions.end_of_month,
                    )
                    stub_acc_dcf = year_fraction(
                        it.period.accrual_start,
                        ex_date,
                        ts.coupon.day_count,
                        ref_start=it.period.accrual_start,
                        ref_end=it.period.accrual_end,
                        frequency_per_year=ts.coupon.frequency.periods_per_year or None,
                        termination_date=ex_date,
                        end_of_month=ts.schedule_conventions.end_of_month,
                    )
                    stub_coupon = it.period.notional_start_pct * it.coupon_rate * stub_acc_dcf
                    redemption = it.period.notional_start_pct * ex_price_pct / HUNDRED
                    sub_items.append(
                        _CashFlowItem(
                            period=it.period,
                            coupon_rate=it.coupon_rate,
                            coupon_cf=stub_coupon,
                            principal_cf=redemption,
                            total_cf=stub_coupon + redemption,
                            years_from_settle=prev_t + dt_ex,
                            is_ex_coupon=False,
                        )
                    )
                    break
            return _solve_ytm_items(sub_items, target_dirty, comp, freq, guess)

        call_yields: list[tuple[date, Decimal]] = []
        for ev in sched.call_events:
            if ev.exercise_date > sched.settlement_date:
                call_yields.append((ev.exercise_date, _exercise_yield(ev.exercise_date, ev.price_pct)))

        put_yields: list[tuple[date, Decimal]] = []
        for ev in sched.put_events:
            if ev.exercise_date > sched.settlement_date:
                put_yields.append((ev.exercise_date, _exercise_yield(ev.exercise_date, ev.price_pct)))

        worst_y = base_res.ytm_exact
        worst_dt = ts.maturity_date
        worst_type = "maturity"
        for dt, y_val in call_yields:
            if y_val < worst_y:
                worst_y = y_val
                worst_dt = dt
                worst_type = "call"

    return YieldToWorstResult(
        ytm=base_res.ytm_exact,
        yield_to_worst=worst_y,
        worst_date=worst_dt,
        worst_type=worst_type,
        call_yields=tuple(call_yields),
        put_yields=tuple(put_yields),
    )


def format_explain_report(res: PricingResult) -> str:
    """Format a line-by-line trader audit report for `--explain` mode."""
    lines = [
        f"=== Bond Pricing Audit Trace: {res.instrument_id} ===",
        f"Settlement Date   : {res.settlement_date}",
        f"Compounding       : {res.yield_compounding.value} (freq={res.compounding_frequency})",
        f"Rounding Profile  : {res.rounding_profile}",
        f"YTM               : {res.ytm_rounded} ({(res.ytm_exact * HUNDRED):.6f}%)",
        f"Ex-Coupon         : {res.is_ex_coupon}",
        "",
        (
            f"{'Idx':>3}  {'Accrual':<21}  {'PayDate':<10}  {'DCF':>10}  "
            f"{'Coupon':>10}  {'Principal':>10}  {'t(yr)':>9}  {'DF':>11}  {'PV':>11}"
        ),
        "-" * 109,
    ]
    for r in res.cash_flows:
        acc_str = f"{r.accrual_start}..{r.accrual_end}"
        ex_mark = "*" if r.is_ex_coupon else " "
        lines.append(
            f"{r.period_index:>3}{ex_mark} {acc_str:<21}  {str(r.payment_date):<10}  "
            f"{r.day_count_fraction:>10.6f}  {r.coupon_cf_per_100:>10.4f}  "
            f"{r.principal_cf_per_100:>10.4f}  {r.years_from_settlement:>9.6f}  "
            f"{r.discount_factor:>11.8f}  {r.pv_per_100:>11.6f}"
        )
    lines.extend([
        "-" * 109,
        f"Sum of Cash-Flow PVs (Dirty Exact)  : {res.dirty_price_exact:.10f}",
        f"Accrued Interest (Exact)            : {res.accrued_exact:.10f}",
        f"Clean Price (Exact)                 : {res.clean_price_exact:.10f}",
        f"Reported (Clean / Accrued / Dirty)  : "
        f"{res.clean_price_rounded} / {res.accrued_rounded} / {res.dirty_price_rounded}",
        f"Settlement Consideration (Face-adj) : {res.settlement_cash_amount}",
    ])
    return "\n".join(lines)

"""Cash-flow schedule generator for fixed, zero, floating, step-up/down, bullet,
amortising, stub, ex-coupon, record-date, and callable/putable structures.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from calendars import BusinessDayConvention, HolidayCalendar, add_months, get_calendar
from daycount import DayCountConvention, year_fraction
from rounding import HUNDRED, TEN_THOUSAND, ZERO, with_working_context
from schema import (
    AccrualConvention,
    CouponType,
    Frequency,
    GenerationRule,
    RedemptionType,
    StubType,
    TermSheet,
)


@dataclass(frozen=True)
class SchedulePeriod:
    """Single accrual/payment period in a bond's cash-flow schedule."""

    period_index: int
    unadjusted_start: date
    unadjusted_end: date
    accrual_start: date
    accrual_end: date
    payment_date: date
    ex_coupon_date: date | None
    record_date: date | None
    is_stub: bool
    stub_direction: str              # "none", "backward" (first stub), "forward" (last stub)
    notional_start_pct: Decimal      # Remaining principal % at period start (starts at 100)
    principal_repaid_pct: Decimal    # Principal % repaid at period end (0 for non-amort coupon)
    coupon_rate: Decimal | None      # Effective annual decimal rate (None if unfixed floating)
    fixing_date: date | None         # Floating rate fixing date, if applicable
    day_count_fraction: Decimal      # Exact Decimal DCF for the full period
    coupon_per_100: Decimal | None   # Coupon cash flow per 100 face (None if unfixed floating)
    principal_per_100: Decimal       # Principal cash flow per 100 face


@dataclass(frozen=True)
class OptionEvent:
    """Adjusted embedded call or put exercise event."""

    option_type: str                 # "call" or "put"
    unadjusted_date: date
    exercise_date: date
    price_pct: Decimal
    notice_days: int


@dataclass(frozen=True)
class BondSchedule:
    """Complete deterministic schedule generated from a TermSheet."""

    instrument_id: str
    settlement_date: date
    calendar: HolidayCalendar
    periods: tuple[SchedulePeriod, ...]
    call_events: tuple[OptionEvent, ...]
    put_events: tuple[OptionEvent, ...]


def resolve_settlement_date(ts: TermSheet, cal: HolidayCalendar) -> date:
    """Resolve settlement date from explicit date or trade_date + T+N business days."""
    if ts.settlement.settlement_date is not None:
        return ts.settlement.settlement_date
    assert ts.settlement.trade_date is not None
    if ts.settlement.settlement_days == 0:
        return cal.adjust(ts.settlement.trade_date, BusinessDayConvention.FOLLOWING)
    return cal.add_business_days(ts.settlement.trade_date, ts.settlement.settlement_days)


def _generate_unadjusted_dates(ts: TermSheet) -> tuple[list[date], bool, bool]:
    """Generate sorted unadjusted boundary dates plus (has_first_stub, has_last_stub)."""
    issue = ts.issue_date
    maturity = ts.maturity_date

    if ts.coupon.type in (CouponType.ZERO, CouponType.TBILL) or ts.coupon.frequency == Frequency.NONE:
        assert maturity is not None
        return [issue, maturity], False, False

    if ts.coupon.type == CouponType.PERPETUAL:
        months = ts.coupon.frequency.months_per_period
        eom = ts.schedule_conventions.end_of_month
        # Generate illustrative schedule covering at least 30 years past settlement (or explicit maturity_date)
        ref_settle = ts.settlement.settlement_date or ts.settlement.trade_date or issue
        horizon = ts.maturity_date or add_months(max(issue, ref_settle), 360, eom)
        dates = [issue]
        k = 1
        while True:
            nxt = add_months(issue, k * months, eom)
            dates.append(nxt)
            if nxt >= horizon:
                break
            k += 1
        return dates, False, False

    assert maturity is not None

    months = ts.coupon.frequency.months_per_period
    sc = ts.schedule_conventions
    eom = sc.end_of_month

    # Explicit first and/or penultimate dates
    if sc.first_coupon_date is not None and sc.penultimate_coupon_date is not None:
        inner = _step_backward_between(sc.first_coupon_date, sc.penultimate_coupon_date, months, eom)
        dates = sorted({issue, sc.first_coupon_date, *inner, sc.penultimate_coupon_date, maturity})
        has_first = sc.first_coupon_date != add_months(
            dates[2] if len(dates) > 2 else maturity, -months, eom
        )
        has_last = sc.penultimate_coupon_date != add_months(maturity, -months, eom)
        return dates, has_first, has_last

    if sc.first_coupon_date is not None:
        fc = sc.first_coupon_date
        if fc == maturity:
            return [issue, maturity], True, False
        # Step forward from first_coupon_date to maturity
        dates = [issue, fc]
        k = 1
        while True:
            nxt = add_months(fc, k * months, eom)
            if nxt >= maturity:
                break
            dates.append(nxt)
            k += 1
        dates.append(maturity)
        # Check if first stub is irregular relative to regular cycle backward from fc+months
        expected_issue = add_months(fc, -months, eom)
        has_first = issue != expected_issue
        has_last = len(dates) >= 3 and dates[-1] != add_months(dates[-2], months, eom)
        if has_last and sc.stub_type == StubType.LONG_LAST and len(dates) >= 4:
            dates.pop(-2)
        return dates, has_first, has_last

    if sc.penultimate_coupon_date is not None:
        pc = sc.penultimate_coupon_date
        if pc == issue:
            return [issue, maturity], False, True
        rev = [maturity, pc]
        k = 1
        while True:
            prv = add_months(pc, -k * months, eom)
            if prv <= issue:
                break
            rev.append(prv)
            k += 1
        rev.append(issue)
        dates = list(reversed(rev))
        has_first = len(dates) >= 3 and dates[0] != add_months(dates[1], -months, eom)
        has_last = maturity != add_months(pc, months, eom)
        if has_first and sc.stub_type == StubType.LONG_FIRST and len(dates) >= 4:
            dates.pop(1)
        return dates, has_first, has_last

    # Standard generation without explicit stub dates
    if sc.generation_rule == GenerationRule.BACKWARD:
        rev = [maturity]
        k = 1
        while True:
            prv = add_months(maturity, -k * months, eom)
            if prv <= issue:
                break
            rev.append(prv)
            k += 1
        rev.append(issue)
        dates = list(reversed(rev))
        has_first = dates[0] != add_months(dates[1], -months, eom)
        if has_first and sc.stub_type == StubType.LONG_FIRST and len(dates) >= 3:
            dates.pop(1)
        return dates, has_first, False

    # Forward generation
    dates = [issue]
    k = 1
    while True:
        nxt = add_months(issue, k * months, eom)
        if nxt >= maturity:
            break
        dates.append(nxt)
        k += 1
    dates.append(maturity)
    has_last = dates[-1] != add_months(dates[-2], months, eom)
    if has_last and sc.stub_type == StubType.LONG_LAST and len(dates) >= 3:
        dates.pop(-2)
    return dates, False, has_last


def _step_backward_between(start: date, end: date, months: int, eom: bool) -> list[date]:
    if end <= start:
        return []
    pts: list[date] = []
    k = 1
    while True:
        prv = add_months(end, -k * months, eom)
        if prv <= start:
            break
        pts.append(prv)
        k += 1
    return list(reversed(pts))


def _resolve_step_rate(ts: TermSheet, period_start: date) -> Decimal:
    rate = ts.coupon.rate
    for step in ts.coupon.step_schedule:
        if step.effective_date <= period_start:
            rate = step.rate
        else:
            break
    return rate


def _resolve_floating_rate(
    ts: TermSheet,
    fixing_date: date,
    accrual_start: date,
) -> Decimal | None:
    fl = ts.coupon.floating
    assert fl is not None
    # Priority: explicit forward fixing map -> current_fixing (if current/past period) -> None
    index_rate: Decimal | None = fl.forward_fixings.get(fixing_date)
    if index_rate is None:
        index_rate = fl.forward_fixings.get(accrual_start)
    if index_rate is None:
        index_rate = fl.current_fixing
    if index_rate is None:
        return None

    with with_working_context():
        eff = index_rate + (fl.spread_bps / TEN_THOUSAND)
        if fl.floor_rate is not None and eff < fl.floor_rate:
            eff = fl.floor_rate
        if fl.cap_rate is not None and eff > fl.cap_rate:
            eff = fl.cap_rate
        return eff


def generate_schedule(ts: TermSheet) -> BondSchedule:
    """Generate the complete deterministic cash-flow & option schedule for `ts`."""
    sc = ts.schedule_conventions
    cal = get_calendar(sc.calendar, custom_holidays=sc.custom_holidays)
    settlement_date = resolve_settlement_date(ts, cal)

    unadj_dates, has_first_stub, has_last_stub = _generate_unadjusted_dates(ts)

    # Map amortisation events onto dates; inject any off-cycle amortisation dates into boundaries
    amort_map: dict[date, Decimal] = {}
    if ts.coupon.type == CouponType.PERPETUAL:
        amort_map = {}
    elif ts.redemption.type == RedemptionType.AMORTISING:
        for ev in ts.redemption.amortisation_schedule:
            amort_map[ev.date] = amort_map.get(ev.date, ZERO) + ev.principal_pct
        extra_dates = set(amort_map.keys()) - set(unadj_dates)
        if extra_dates:
            unadj_dates = sorted(set(unadj_dates) | extra_dates)
    else:
        assert ts.maturity_date is not None
        amort_map[ts.maturity_date] = HUNDRED

    fixing_cal = (
        get_calendar(ts.coupon.floating.fixing_calendar, custom_holidays=sc.custom_holidays)
        if ts.coupon.floating and ts.coupon.floating.fixing_calendar
        else cal
    )

    periods: list[SchedulePeriod] = []
    remaining_notional = HUNDRED
    freq_per_year = ts.coupon.frequency.periods_per_year
    num_periods = len(unadj_dates) - 1

    with with_working_context():
        for idx in range(num_periods):
            u_start = unadj_dates[idx]
            u_end = unadj_dates[idx + 1]

            pay_date = cal.adjust(u_end, sc.business_day_convention)
            if sc.accrual_convention == AccrualConvention.ADJUSTED:
                acc_start = u_start if idx == 0 else cal.adjust(u_start, sc.business_day_convention)
                acc_end = cal.adjust(u_end, sc.business_day_convention)
            else:
                acc_start = u_start
                acc_end = u_end

            is_stub = (idx == 0 and has_first_stub) or (idx == num_periods - 1 and has_last_stub)
            if idx == 0 and has_first_stub:
                stub_dir = "backward"
            elif idx == num_periods - 1 and has_last_stub:
                stub_dir = "forward"
            else:
                stub_dir = "none"

            # Ex-coupon and record dates
            ex_coupon_dt: date | None = None
            if sc.ex_coupon_days > 0 and ts.coupon.type not in (CouponType.ZERO, CouponType.TBILL):
                if sc.ex_coupon_business_days:
                    ex_coupon_dt = cal.add_business_days(pay_date, -sc.ex_coupon_days)
                else:
                    ex_coupon_dt = pay_date - timedelta(days=sc.ex_coupon_days)

            record_dt: date | None = None
            if sc.record_date_days > 0 and ts.coupon.type not in (CouponType.ZERO, CouponType.TBILL):
                raw_rec = pay_date - timedelta(days=sc.record_date_days)
                record_dt = cal.adjust(raw_rec, BusinessDayConvention.PRECEDING)

            # Coupon rate & fixing date
            fixing_dt: date | None = None
            if ts.coupon.type in (CouponType.ZERO, CouponType.TBILL):
                c_rate: Decimal | None = ZERO
            elif ts.coupon.type in (CouponType.FIXED, CouponType.PERPETUAL):
                c_rate = ts.coupon.rate
                c_rate = ts.coupon.rate
            elif ts.coupon.type in (CouponType.STEP_UP, CouponType.STEP_DOWN):
                c_rate = _resolve_step_rate(ts, u_start)
            elif ts.coupon.type == CouponType.FLOATING:
                assert ts.coupon.floating is not None
                fixing_dt = fixing_cal.add_business_days(
                    acc_start, -ts.coupon.floating.fixing_lag_days
                )
                c_rate = _resolve_floating_rate(ts, fixing_dt, acc_start)
            else:
                raise ValueError(f"Unsupported coupon type: {ts.coupon.type}")

            dcf = year_fraction(
                acc_start,
                acc_end,
                ts.coupon.day_count,
                ref_start=acc_start,
                ref_end=acc_end,
                frequency_per_year=freq_per_year if freq_per_year > 0 else None,
                termination_date=ts.maturity_date,
                stub_direction="forward" if stub_dir == "forward" else "backward",
                end_of_month=sc.end_of_month,
            )

            notional_start = remaining_notional
            principal_repaid = amort_map.get(u_end, ZERO)
            remaining_notional = remaining_notional - principal_repaid

            coupon_cf: Decimal | None = None
            if c_rate is not None:
                coupon_cf = notional_start * c_rate * dcf

            principal_cf = (principal_repaid * ts.redemption.redemption_price_pct) / HUNDRED

            periods.append(
                SchedulePeriod(
                    period_index=idx,
                    unadjusted_start=u_start,
                    unadjusted_end=u_end,
                    accrual_start=acc_start,
                    accrual_end=acc_end,
                    payment_date=pay_date,
                    ex_coupon_date=ex_coupon_dt,
                    record_date=record_dt,
                    is_stub=is_stub,
                    stub_direction=stub_dir,
                    notional_start_pct=notional_start,
                    principal_repaid_pct=principal_repaid,
                    coupon_rate=c_rate,
                    fixing_date=fixing_dt,
                    day_count_fraction=dcf,
                    coupon_per_100=coupon_cf,
                    principal_per_100=principal_cf,
                )
            )

    call_events = tuple(
        OptionEvent(
            option_type="call",
            unadjusted_date=opt.date,
            exercise_date=cal.adjust(opt.date, sc.business_day_convention),
            price_pct=opt.price_pct,
            notice_days=opt.notice_days,
        )
        for opt in ts.embedded_options.call_schedule
    )
    put_events = tuple(
        OptionEvent(
            option_type="put",
            unadjusted_date=opt.date,
            exercise_date=cal.adjust(opt.date, sc.business_day_convention),
            price_pct=opt.price_pct,
            notice_days=opt.notice_days,
        )
        for opt in ts.embedded_options.put_schedule
    )

    return BondSchedule(
        instrument_id=ts.instrument_id,
        settlement_date=settlement_date,
        calendar=cal,
        periods=tuple(periods),
        call_events=call_events,
        put_events=put_events,
    )

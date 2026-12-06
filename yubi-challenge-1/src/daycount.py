"""Exact Decimal day-count fraction implementations.

Supported conventions:
- 30/360_US     (Bond Basis / SIA 30/360)
- 30E/360       (Eurobond Basis / ISDA 2006 4.16(g))
- 30E/360_ISDA  (German / Indian G-Sec style / ISDA 2006 4.16(h))
- ACT/360       (Money market)
- ACT/365F      (Fixed 365, standard Indian corporate bond / CP / CD)
- ACT/ACT_ISDA  (Year-split actual/actual)
- ACT/ACT_ICMA  (Rule 251 with notional quasi-coupon period splitting for stubs)
"""

from __future__ import annotations

from calendar import isleap
from datetime import date
from decimal import Decimal
from enum import Enum

from calendars import add_months, is_end_of_month
from rounding import ZERO, with_working_context

_360 = Decimal(360)
_365 = Decimal(365)
_30 = Decimal(30)


class DayCountConvention(str, Enum):
    THIRTY_360_US = "30/360_US"
    THIRTY_E_360 = "30E/360"
    THIRTY_E_360_ISDA = "30E/360_ISDA"
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT_ISDA"
    ACT_ACT_ICMA = "ACT/ACT_ICMA"


def _is_last_day_of_feb(d: date) -> bool:
    return d.month == 2 and is_end_of_month(d)


def _thirty_360_fraction(y1: int, m1: int, d1: int, y2: int, m2: int, d2: int) -> Decimal:
    days = 360 * (y2 - y1) + 30 * (m2 - m1) + (d2 - d1)
    return Decimal(days) / _360


def _act_act_isda(start: date, end: date) -> Decimal:
    if start.year == end.year:
        denom = Decimal(366 if isleap(start.year) else 365)
        return Decimal((end - start).days) / denom

    total = ZERO
    cur_start = start
    for yr in range(start.year, end.year + 1):
        yr_end = date(yr + 1, 1, 1)
        seg_end = min(end, yr_end)
        if seg_end > cur_start:
            denom = Decimal(366 if isleap(yr) else 365)
            total += Decimal((seg_end - cur_start).days) / denom
        cur_start = yr_end
    return total


def _act_act_icma(
    start: date,
    end: date,
    ref_start: date | None,
    ref_end: date | None,
    frequency_per_year: int | None,
    stub_direction: str = "backward",
    end_of_month: bool = False,
) -> Decimal:
    if ref_start is None or ref_end is None or frequency_per_year is None:
        raise ValueError(
            "ACT/ACT_ICMA requires ref_start, ref_end, and frequency_per_year"
        )
    if frequency_per_year <= 0 or 12 % frequency_per_year != 0:
        raise ValueError(
            f"ACT/ACT_ICMA requires frequency_per_year dividing 12, got {frequency_per_year}"
        )
    if ref_end <= ref_start:
        raise ValueError(f"ref_end ({ref_end}) must be after ref_start ({ref_start})")

    months_per_period = 12 // frequency_per_year
    freq_dec = Decimal(frequency_per_year)

    # Check if [ref_start, ref_end] matches an exact regular notional period
    expected_from_end = add_months(ref_end, -months_per_period, end_of_month=end_of_month)
    expected_from_start = add_months(ref_start, months_per_period, end_of_month=end_of_month)
    is_regular = (ref_start == expected_from_end) or (ref_end == expected_from_start)

    if is_regular and start >= ref_start and end <= ref_end:
        denom = freq_dec * Decimal((ref_end - ref_start).days)
        return Decimal((end - start).days) / denom

    # Irregular / stub period: generate notional quasi-coupon intervals per ICMA Rule 251
    intervals: list[tuple[date, date]] = []
    if stub_direction == "forward":
        k = 0
        q_start = ref_start
        while q_start < max(end, ref_end):
            k += 1
            q_end = add_months(ref_start, k * months_per_period, end_of_month=end_of_month)
            intervals.append((q_start, q_end))
            q_start = q_end
    else:
        k = 0
        q_end = ref_end
        while q_end > min(start, ref_start):
            k += 1
            q_start = add_months(ref_end, -k * months_per_period, end_of_month=end_of_month)
            intervals.append((q_start, q_end))
            q_end = q_start
        intervals.reverse()

    total = ZERO
    for q_start, q_end in intervals:
        ov_start = max(start, q_start)
        ov_end = min(end, q_end)
        if ov_end > ov_start:
            ov_days = Decimal((ov_end - ov_start).days)
            q_days = Decimal((q_end - q_start).days)
            total += ov_days / (freq_dec * q_days)
    return total


def year_fraction(
    start: date,
    end: date,
    convention: DayCountConvention | str,
    *,
    ref_start: date | None = None,
    ref_end: date | None = None,
    frequency_per_year: int | None = None,
    termination_date: date | None = None,
    stub_direction: str = "backward",
    end_of_month: bool = False,
) -> Decimal:
    """Compute exact Decimal year fraction between `start` and `end`."""
    conv = (
        convention
        if isinstance(convention, DayCountConvention)
        else DayCountConvention(convention)
    )
    if end == start:
        return ZERO
    if end < start:
        raise ValueError(f"end date ({end}) cannot precede start date ({start})")

    with with_working_context():
        if conv == DayCountConvention.ACT_365F:
            return Decimal((end - start).days) / _365

        if conv == DayCountConvention.ACT_360:
            return Decimal((end - start).days) / _360

        if conv == DayCountConvention.THIRTY_360_US:
            d1, m1, y1 = start.day, start.month, start.year
            d2, m2, y2 = end.day, end.month, end.year
            if _is_last_day_of_feb(start) and _is_last_day_of_feb(end):
                d2 = 30
            if _is_last_day_of_feb(start):
                d1 = 30
            if d2 == 31 and d1 in (30, 31):
                d2 = 30
            if d1 == 31:
                d1 = 30
            return _thirty_360_fraction(y1, m1, d1, y2, m2, d2)

        if conv == DayCountConvention.THIRTY_E_360:
            d1 = 30 if start.day == 31 else start.day
            d2 = 30 if end.day == 31 else end.day
            return _thirty_360_fraction(start.year, start.month, d1, end.year, end.month, d2)

        if conv == DayCountConvention.THIRTY_E_360_ISDA:
            d1 = 30 if (start.day == 31 or _is_last_day_of_feb(start)) else start.day
            is_end_feb = _is_last_day_of_feb(end)
            is_term = termination_date is not None and end == termination_date
            d2 = 30 if (end.day == 31 or (is_end_feb and not is_term)) else end.day
            return _thirty_360_fraction(start.year, start.month, d1, end.year, end.month, d2)

        if conv == DayCountConvention.ACT_ACT_ISDA:
            return _act_act_isda(start, end)

        if conv == DayCountConvention.ACT_ACT_ICMA:
            return _act_act_icma(
                start,
                end,
                ref_start=ref_start,
                ref_end=ref_end,
                frequency_per_year=frequency_per_year,
                stub_direction=stub_direction,
                end_of_month=end_of_month,
            )

    raise ValueError(f"Unsupported day-count convention: {conv}")

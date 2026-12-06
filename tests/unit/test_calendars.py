"""Unit tests for holiday calendars and business-day adjustment rules."""

from datetime import date

import pytest

from calendars import BusinessDayConvention, get_calendar, gregorian_easter


def test_easter_known_dates():
    assert gregorian_easter(2024) == date(2024, 3, 31)
    assert gregorian_easter(2025) == date(2025, 4, 20)
    assert gregorian_easter(2026) == date(2026, 4, 5)


def test_india_mumbai_holidays_and_weekends():
    cal = get_calendar("IN_MUMBAI")
    # Republic Day, Maharashtra Day, Independence Day, Gandhi Jayanti
    assert not cal.is_business_day(date(2025, 1, 26))
    assert not cal.is_business_day(date(2025, 5, 1))
    assert not cal.is_business_day(date(2025, 8, 15))
    assert not cal.is_business_day(date(2025, 10, 2))
    # Good Friday 2025 (April 18)
    assert not cal.is_business_day(date(2025, 4, 18))
    # Regular weekday
    assert cal.is_business_day(date(2025, 2, 10))
    # Saturday closed in IN_MUMBAI (CCIL / NDS-OM settlement)
    assert not cal.is_business_day(date(2025, 2, 1))


def test_india_rbi_2nd_and_4th_saturday_rule():
    cal = get_calendar("IN_RBI_BANK")
    # Feb 2025: Feb 1 (1st Sat -> open), Feb 8 (2nd Sat -> closed),
    # Feb 15 (3rd Sat -> open), Feb 22 (4th Sat -> closed)
    assert cal.is_business_day(date(2025, 2, 1))
    assert not cal.is_business_day(date(2025, 2, 8))
    assert cal.is_business_day(date(2025, 2, 15))
    assert not cal.is_business_day(date(2025, 2, 22))
    assert not cal.is_business_day(date(2025, 2, 2))  # Sunday


def test_business_day_conventions_month_boundary():
    cal = get_calendar("WEEKEND_ONLY")
    # May 31, 2025 is Saturday -> Following is Mon Jun 2, Mod Following is Fri May 30
    sat_month_end = date(2025, 5, 31)
    assert cal.adjust(sat_month_end, BusinessDayConvention.UNADJUSTED) == sat_month_end
    assert cal.adjust(sat_month_end, BusinessDayConvention.FOLLOWING) == date(2025, 6, 2)
    assert cal.adjust(sat_month_end, BusinessDayConvention.MODIFIED_FOLLOWING) == date(2025, 5, 30)
    assert cal.adjust(sat_month_end, BusinessDayConvention.PRECEDING) == date(2025, 5, 30)

    # June 1, 2025 is Sunday -> Preceding is Fri May 30, Mod Preceding is Mon Jun 2
    sun_month_start = date(2025, 6, 1)
    assert cal.adjust(sun_month_start, BusinessDayConvention.PRECEDING) == date(2025, 5, 30)
    assert cal.adjust(sun_month_start, BusinessDayConvention.MODIFIED_PRECEDING) == date(2025, 6, 2)


def test_custom_holidays_and_add_business_days():
    cal = get_calendar("IN_MUMBAI", custom_holidays=[date(2025, 2, 11)])
    # Mon Feb 10 + 1 business day skips custom holiday Tue Feb 11 -> Wed Feb 12
    assert cal.add_business_days(date(2025, 2, 10), 1) == date(2025, 2, 12)
    assert cal.add_business_days(date(2025, 2, 12), -1) == date(2025, 2, 10)
    assert cal.add_business_days(date(2025, 2, 10), 0) == date(2025, 2, 10)


def test_global_calendars():
    us = get_calendar("US_NY")
    assert not us.is_business_day(date(2025, 7, 4))
    assert not us.is_business_day(date(2025, 11, 27))  # Thanksgiving 2025

    uk = get_calendar("UK_LON")
    assert not uk.is_business_day(date(2025, 4, 21))   # Easter Monday 2025

    target = get_calendar("TARGET")
    assert not target.is_business_day(date(2025, 5, 1))
    assert not target.is_business_day(date(2025, 12, 26))

    with pytest.raises(ValueError, match="Unknown calendar"):
        get_calendar("NON_EXISTENT")

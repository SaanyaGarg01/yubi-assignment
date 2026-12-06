"""Unit tests for all 7 exact Decimal day-count conventions."""

from datetime import date
from decimal import Decimal

import pytest

from daycount import DayCountConvention, year_fraction


def test_act_365f_and_act_360():
    d1, d2 = date(2024, 1, 1), date(2024, 7, 1)  # 182 days (includes Feb 29, 2024)
    assert year_fraction(d1, d2, DayCountConvention.ACT_365F) == Decimal(182) / Decimal(365)
    assert year_fraction(d1, d2, DayCountConvention.ACT_360) == Decimal(182) / Decimal(360)
    assert year_fraction(d1, d1, DayCountConvention.ACT_365F) == Decimal(0)


def test_thirty_360_variants():
    # Jan 31 -> Mar 31: 30/360_US = 60/360; 30E/360 = 60/360
    d1, d2 = date(2025, 1, 31), date(2025, 3, 31)
    assert year_fraction(d1, d2, DayCountConvention.THIRTY_360_US) == Decimal(60) / Decimal(360)
    assert year_fraction(d1, d2, DayCountConvention.THIRTY_E_360) == Decimal(60) / Decimal(360)

    # Jan 30 -> Mar 31:
    # 30/360_US: d1=30 so d2=31 becomes 30 -> 60/360
    # 30E/360: d2=31 -> 30 -> 60/360
    assert year_fraction(date(2025, 1, 30), date(2025, 3, 31), DayCountConvention.THIRTY_360_US) == Decimal(60) / Decimal(360)

    # Jan 29 -> Mar 31:
    # 30/360_US: d1=29 (not 30/31), so d2 stays 31 -> 360*0 + 30*2 + (31-29) = 62/360!
    # 30E/360: d2=31 always becomes 30 -> 30*2 + (30-29) = 61/360!
    assert year_fraction(date(2025, 1, 29), date(2025, 3, 31), DayCountConvention.THIRTY_360_US) == Decimal(62) / Decimal(360)
    assert year_fraction(date(2025, 1, 29), date(2025, 3, 31), DayCountConvention.THIRTY_E_360) == Decimal(61) / Decimal(360)

    # Feb 28 -> Mar 31 (non-leap 2025):
    # 30/360_US: d1 is last day of Feb -> d1=30; then d1==30 so d2=31 -> 30 -> 30/360
    # 30E/360: d1 stays 28, d2=30 -> 32/360
    # 30E/360_ISDA (not termination): d1 is last day of Feb -> 30, d2=31 -> 30 -> 30/360
    assert year_fraction(date(2025, 2, 28), date(2025, 3, 31), DayCountConvention.THIRTY_360_US) == Decimal(30) / Decimal(360)
    assert year_fraction(date(2025, 2, 28), date(2025, 3, 31), DayCountConvention.THIRTY_E_360) == Decimal(32) / Decimal(360)
    assert year_fraction(date(2025, 2, 28), date(2025, 3, 31), DayCountConvention.THIRTY_E_360_ISDA) == Decimal(30) / Decimal(360)


def test_thirty_e_360_isda_termination_feb_rule():
    # When end == termination_date and end is last day of Feb, 30E/360_ISDA does NOT adjust d2 to 30
    d1, d2 = date(2024, 8, 31), date(2025, 2, 28)
    non_term = year_fraction(d1, d2, DayCountConvention.THIRTY_E_360_ISDA)
    at_term = year_fraction(d1, d2, DayCountConvention.THIRTY_E_360_ISDA, termination_date=d2)
    assert non_term == Decimal(180) / Decimal(360)
    assert at_term == Decimal(178) / Decimal(360)


def test_act_act_isda_leap_and_non_leap_split():
    # Full leap year 2024 -> exact 1.0
    assert year_fraction(date(2024, 1, 1), date(2025, 1, 1), DayCountConvention.ACT_ACT_ISDA) == Decimal(1)
    # Cross-year split: 2024-07-01 to 2025-07-01 -> 184/366 + 181/365
    expected = Decimal(184) / Decimal(366) + Decimal(181) / Decimal(365)
    got = year_fraction(date(2024, 7, 1), date(2025, 7, 1), DayCountConvention.ACT_ACT_ISDA)
    assert got == expected


def test_act_act_icma_regular_and_stubs():
    # Regular semi-annual period: 2025-01-15 to 2025-07-15 (181 days) -> full period = 0.5
    dcf_reg = year_fraction(
        date(2025, 1, 15),
        date(2025, 7, 15),
        DayCountConvention.ACT_ACT_ICMA,
        ref_start=date(2025, 1, 15),
        ref_end=date(2025, 7, 15),
        frequency_per_year=2,
    )
    assert dcf_reg == Decimal("0.5")

    # Partial accrued within regular period: 60 days out of 181 -> 60 / (2 * 181)
    dcf_acc = year_fraction(
        date(2025, 1, 15),
        date(2025, 3, 16),
        DayCountConvention.ACT_ACT_ICMA,
        ref_start=date(2025, 1, 15),
        ref_end=date(2025, 7, 15),
        frequency_per_year=2,
    )
    assert dcf_acc == Decimal(60) / Decimal(2 * 181)

    # Short first stub (backward): issue 2025-04-01, first coupon 2025-07-15
    # Notional period backward from 2025-07-15 is [2025-01-15, 2025-07-15] (181 days)
    # Stub days = (2025-07-15 - 2025-04-01) = 105 days -> 105 / (2 * 181)
    dcf_short_stub = year_fraction(
        date(2025, 4, 1),
        date(2025, 7, 15),
        DayCountConvention.ACT_ACT_ICMA,
        ref_start=date(2025, 4, 1),
        ref_end=date(2025, 7, 15),
        frequency_per_year=2,
        stub_direction="backward",
    )
    assert dcf_short_stub == Decimal(105) / Decimal(2 * 181)

    # Long first stub (backward): issue 2024-11-01, first coupon 2025-07-15
    # Notional periods backward from 2025-07-15:
    # P1: [2024-07-15, 2025-01-15] (184 days), overlap [2024-11-01, 2025-01-15] = 75 days
    # P2: [2025-01-15, 2025-07-15] (181 days), overlap = 181 days -> 0.5
    dcf_long_stub = year_fraction(
        date(2024, 11, 1),
        date(2025, 7, 15),
        DayCountConvention.ACT_ACT_ICMA,
        ref_start=date(2024, 11, 1),
        ref_end=date(2025, 7, 15),
        frequency_per_year=2,
        stub_direction="backward",
    )
    expected_long = Decimal(75) / Decimal(2 * 184) + Decimal("0.5")
    assert dcf_long_stub == expected_long


def test_daycount_invalid_order_raises():
    with pytest.raises(ValueError, match="cannot precede"):
        year_fraction(date(2025, 5, 1), date(2025, 4, 1), DayCountConvention.ACT_365F)

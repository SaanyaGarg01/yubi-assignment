"""Edge-case suite for calendars, day-counts, and schedules."""

from datetime import date
from decimal import Decimal

from schedule import generate_schedule
from schema import parse_term_sheet_dict


def test_feb_29_eom_preservation_no_drift_over_12_years():
    # Issue 2024-02-29 (leap day), maturity 2036-02-29 (leap day), semi-annual EOM
    ts = parse_term_sheet_dict({
        "instrument_id": "EOM-LEAP-12Y",
        "issue_date": "2024-02-29",
        "maturity_date": "2036-02-29",
        "settlement": {"settlement_date": "2024-02-29"},
        "coupon": {
            "type": "fixed",
            "rate": "0.07",
            "frequency": "semi_annual",
            "day_count": "ACT/ACT_ICMA",
        },
        "schedule_conventions": {
            "calendar": "WEEKEND_ONLY",
            "end_of_month": True,
        },
    })
    sched = generate_schedule(ts)
    assert len(sched.periods) == 24
    # Must snap back to Aug 31 (not Aug 29!) and Feb 29 on leap years 2028, 2032, 2036
    assert sched.periods[0].unadjusted_end == date(2024, 8, 31)
    assert sched.periods[1].unadjusted_end == date(2025, 2, 28)
    assert sched.periods[7].unadjusted_end == date(2028, 2, 29)
    assert sched.periods[15].unadjusted_end == date(2032, 2, 29)
    assert sched.periods[-1].unadjusted_end == date(2036, 2, 29)
    for p in sched.periods:
        assert p.is_stub is False
        assert p.day_count_fraction == Decimal("0.5")


def test_100_year_ultra_long_bond_invariants():
    ts = parse_term_sheet_dict({
        "instrument_id": "CENTURY-BOND",
        "issue_date": "2025-01-15",
        "maturity_date": "2125-01-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {
            "type": "fixed",
            "rate": "0.065",
            "frequency": "semi_annual",
            "day_count": "30/360_US",
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": "modified_following",
            "accrual_convention": "unadjusted",
        },
    })
    sched = generate_schedule(ts)
    assert len(sched.periods) == 200
    # Schedule dates strictly monotone & payment dates all valid business days
    for i, p in enumerate(sched.periods):
        assert p.accrual_start < p.accrual_end
        assert sched.calendar.is_business_day(p.payment_date)
        if i > 0:
            assert sched.periods[i - 1].payment_date < p.payment_date


def test_zero_coupon_bond_single_period():
    ts = parse_term_sheet_dict({
        "instrument_id": "ZCB-2030",
        "issue_date": "2025-01-15",
        "maturity_date": "2030-01-15",
        "settlement": {"settlement_date": "2025-01-16"},
        "coupon": {
            "type": "zero",
            "rate": "0",
            "frequency": "none",
            "day_count": "ACT/365F",
        },
        "redemption": {"type": "bullet", "redemption_price_pct": "100"},
    })
    sched = generate_schedule(ts)
    assert len(sched.periods) == 1
    p = sched.periods[0]
    assert p.coupon_per_100 == Decimal("0")
    assert p.principal_per_100 == Decimal("100")


def test_embedded_call_and_put_dates_adjusted():
    ts = parse_term_sheet_dict({
        "instrument_id": "CALL-PUT-NCD",
        "issue_date": "2024-01-15",
        "maturity_date": "2029-01-15",
        "settlement": {"settlement_date": "2024-01-15"},
        "coupon": {
            "type": "fixed",
            "rate": "0.085",
            "frequency": "annual",
            "day_count": "ACT/365F",
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": "modified_following",
        },
        "embedded_options": {
            "call_schedule": [{"date": "2026-01-26", "price_pct": "101.0", "notice_days": 30}],
            "put_schedule": [{"date": "2027-08-15", "price_pct": "99.5", "notice_days": 30}],
        },
    })
    sched = generate_schedule(ts)
    # 2026-01-26 (Republic Day, Mon) -> Tue 2026-01-27
    assert sched.call_events[0].exercise_date == date(2026, 1, 27)
    # 2027-08-15 (Sunday + Independence Day) -> Mon 2027-08-16
    assert sched.put_events[0].exercise_date == date(2027, 8, 16)

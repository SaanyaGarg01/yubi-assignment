"""Unit tests for cash-flow schedule generation across Indian & global conventions."""

from datetime import date
from decimal import Decimal

from schedule import generate_schedule
from schema import parse_term_sheet_dict


def test_indian_gsec_unadjusted_accrual_schedule():
    # 7.18% GS 2033-style: semi-annual, 30E/360_ISDA, unadjusted accrual, Mod Following payment
    ts = parse_term_sheet_dict({
        "instrument_id": "IN0020230085",
        "issuer_type": "sovereign",
        "currency": "INR",
        "face_value": "100",
        "issue_date": "2023-08-14",
        "maturity_date": "2025-08-14",
        "settlement": {"trade_date": "2024-02-13", "settlement_days": 1},
        "coupon": {
            "type": "fixed",
            "rate": "0.0718",
            "frequency": "semi_annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": "modified_following",
            "accrual_convention": "unadjusted",
            "record_date_days": 15,
        },
    })
    sched = generate_schedule(ts)
    assert sched.settlement_date == date(2024, 2, 14)
    assert len(sched.periods) == 4
    # Aug 14, 2025 is Thursday (open); Feb 14, 2024 is Wednesday; Aug 14, 2024 is Wed; Feb 14, 2025 is Fri
    for p in sched.periods:
        assert p.day_count_fraction == Decimal("0.5")
        assert p.coupon_per_100 == Decimal("3.59")
        assert sched.calendar.is_business_day(p.payment_date)
    assert sched.periods[-1].principal_per_100 == Decimal("100")


def test_holiday_shifts_payment_but_keeps_unadjusted_accrual():
    # Coupon falls on Aug 15 (Independence Day) -> payment shifts to Mon Aug 18 (2025-08-15 is Fri!)
    ts = parse_term_sheet_dict({
        "instrument_id": "HOLIDAY-COUPON",
        "face_value": "1000",
        "issue_date": "2024-08-15",
        "maturity_date": "2026-08-15",
        "settlement": {"settlement_date": "2025-01-10"},
        "coupon": {
            "type": "fixed",
            "rate": "0.08",
            "frequency": "annual",
            "day_count": "30E/360_ISDA",
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "business_day_convention": "following",
            "accrual_convention": "unadjusted",
        },
    })
    sched = generate_schedule(ts)
    p0 = sched.periods[0]
    assert p0.unadjusted_end == date(2025, 8, 15)
    assert p0.accrual_end == date(2025, 8, 15)
    assert p0.payment_date == date(2025, 8, 18)  # Fri Aug 15 holiday + Sat + Sun -> Mon Aug 18
    assert p0.day_count_fraction == Decimal("1")


def test_step_up_amortising_and_ex_coupon_record_dates():
    ts = parse_term_sheet_dict({
        "instrument_id": "PTC-AMORT-STEP",
        "face_value": "10000",
        "issue_date": "2024-01-15",
        "maturity_date": "2026-01-15",
        "settlement": {"settlement_date": "2024-06-01"},
        "coupon": {
            "type": "step_up",
            "rate": "0.08",
            "frequency": "annual",
            "day_count": "ACT/365F",
            "step_schedule": [
                {"effective_date": "2025-01-15", "rate": "0.09"},
            ],
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "ex_coupon_days": 7,
            "record_date_days": 15,
        },
        "redemption": {
            "type": "amortising",
            "amortisation_schedule": [
                {"date": "2025-01-15", "principal_pct": "40"},
                {"date": "2026-01-15", "principal_pct": "60"},
            ],
        },
    })
    sched = generate_schedule(ts)
    assert len(sched.periods) == 2
    p0, p1 = sched.periods
    assert p0.notional_start_pct == Decimal("100")
    assert p0.principal_repaid_pct == Decimal("40")
    assert p0.coupon_rate == Decimal("0.08")
    assert p0.ex_coupon_date is not None and p0.ex_coupon_date < p0.payment_date
    assert p0.record_date is not None and p0.record_date < p0.payment_date

    assert p1.notional_start_pct == Decimal("60")
    assert p1.principal_repaid_pct == Decimal("60")
    assert p1.coupon_rate == Decimal("0.09")
    assert p1.coupon_per_100 == Decimal("60") * Decimal("0.09") * Decimal(365) / Decimal(365)


def test_floating_rate_floor_cap_and_fixing_lag():
    ts = parse_term_sheet_dict({
        "instrument_id": "FRB-MIBOR-01",
        "face_value": "1000",
        "issue_date": "2025-01-15",
        "maturity_date": "2025-07-15",
        "settlement": {"settlement_date": "2025-01-15"},
        "coupon": {
            "type": "floating",
            "rate": "0",
            "frequency": "quarterly",
            "day_count": "ACT/365F",
            "floating": {
                "index_name": "MIBOR_ON",
                "spread_bps": "150",
                "floor_rate": "0.075",
                "cap_rate": "0.090",
                "fixing_lag_days": 2,
                "forward_fixings": {
                    "2025-01-13": "0.055",  # +150 bps = 7.00% -> floored at 7.50%
                    "2025-04-09": "0.085",  # +150 bps = 10.00% -> capped at 9.00%
                },
            },
        },
        "schedule_conventions": {
            "calendar": "IN_MUMBAI",
            "accrual_convention": "adjusted",
        },
    })
    sched = generate_schedule(ts)
    assert len(sched.periods) == 2
    assert sched.periods[0].fixing_date == date(2025, 1, 13)
    assert sched.periods[0].coupon_rate == Decimal("0.075")
    # 2025-04-15 minus 2 Mumbai bdays (skips Apr 14 Ambedkar Jayanti, Apr 12-13 wknd, Apr 10 Mahavir Jayanti) -> Apr 9
    assert sched.periods[1].fixing_date == date(2025, 4, 9)
    assert sched.periods[1].coupon_rate == Decimal("0.090")


def test_stubs_short_long_first_and_last():
    # Backward short first stub: issue 2024-03-01, maturity 2025-06-30, semi-annual
    base = {
        "instrument_id": "STUB-TEST",
        "issue_date": "2024-03-01",
        "maturity_date": "2025-06-30",
        "settlement": {"settlement_date": "2024-03-01"},
        "coupon": {
            "type": "fixed",
            "rate": "0.08",
            "frequency": "semi_annual",
            "day_count": "ACT/ACT_ICMA",
        },
        "schedule_conventions": {
            "calendar": "WEEKEND_ONLY",
            "generation_rule": "backward",
            "stub_type": "short_first",
            "end_of_month": True,
        },
    }
    sched_short = generate_schedule(parse_term_sheet_dict(base))
    assert [p.unadjusted_end for p in sched_short.periods] == [
        date(2024, 6, 30),
        date(2024, 12, 31),
        date(2025, 6, 30),
    ]
    assert sched_short.periods[0].is_stub is True
    assert sched_short.periods[1].is_stub is False

    # Long first stub merges first two periods
    long_first = {**base, "schedule_conventions": {**base["schedule_conventions"], "stub_type": "long_first"}}
    sched_long = generate_schedule(parse_term_sheet_dict(long_first))
    assert [p.unadjusted_end for p in sched_long.periods] == [
        date(2024, 12, 31),
        date(2025, 6, 30),
    ]
    assert sched_long.periods[0].is_stub is True

    # Forward short last stub
    fwd_short = {
        **base,
        "schedule_conventions": {
            "calendar": "WEEKEND_ONLY",
            "generation_rule": "forward",
            "stub_type": "short_last",
            "end_of_month": False,
        },
    }
    sched_fwd = generate_schedule(parse_term_sheet_dict(fwd_short))
    assert [p.unadjusted_end for p in sched_fwd.periods] == [
        date(2024, 9, 1),
        date(2025, 3, 1),
        date(2025, 6, 30),
    ]
    assert sched_fwd.periods[-1].is_stub is True

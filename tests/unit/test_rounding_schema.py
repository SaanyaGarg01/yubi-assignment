"""Unit tests for deterministic rounding policies and TermSheet DSL schema."""

from datetime import date
from decimal import Decimal
import json

import pytest

from rounding import (
    RoundingProfileName,
    get_rounding_profile,
    quantize_dp,
    reconcile_clean_dirty,
    to_decimal,
)
from schema import TermSheetValidationError, load_term_sheet, parse_term_sheet_dict


def _base_term_sheet() -> dict:
    return {
        "instrument_id": "IN0020230085",
        "issuer_type": "sovereign",
        "currency": "INR",
        "face_value": "1000.00",
        "issue_date": "2023-06-12",
        "maturity_date": "2033-06-12",
        "settlement": {"trade_date": "2025-02-10", "settlement_days": 1},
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
        },
    }


def test_to_decimal_rejects_float_and_bool():
    with pytest.raises(TypeError, match="Float rejected"):
        to_decimal(0.0718, "rate")
    with pytest.raises(TypeError, match="bool"):
        to_decimal(True, "flag")
    assert to_decimal("0.0718") == Decimal("0.0718")
    assert to_decimal(100) == Decimal("100")


def test_reconcile_clean_dirty_preserves_identity_on_ulp_boundary():
    profile = get_rounding_profile(RoundingProfileName.INDIA_FIMMDA)
    # Independent rounding would yield: clean=100.1234, accrued=1.2345, dirty=101.3580 (mismatch!)
    dirty_exact = Decimal("101.35798")
    accrued_exact = Decimal("1.23454")
    clean_out, accrued_out, dirty_out = reconcile_clean_dirty(dirty_exact, accrued_exact, profile)
    assert clean_out + accrued_out == dirty_out
    assert accrued_out == Decimal("1.2345")
    assert dirty_out == Decimal("101.3580")
    assert clean_out == Decimal("100.1235")


def test_exact_profile_does_not_quantize():
    profile = get_rounding_profile(RoundingProfileName.EXACT)
    val = Decimal("99.123456789012345")
    assert quantize_dp(val, profile.quote_dp, profile.rounding_mode) == val


def test_valid_term_sheet_parses():
    ts = parse_term_sheet_dict(_base_term_sheet())
    assert ts.instrument_id == "IN0020230085"
    assert ts.face_value == Decimal("1000.00")
    assert ts.coupon.rate == Decimal("0.0718")


def test_term_sheet_rejects_invalid_fields():
    # Maturity before issue
    bad = _base_term_sheet()
    bad["maturity_date"] = "2020-01-01"
    with pytest.raises(TermSheetValidationError, match="maturity_date"):
        parse_term_sheet_dict(bad)

    # Unknown calendar
    bad = _base_term_sheet()
    bad["schedule_conventions"]["calendar"] = "MARS_CAL"
    with pytest.raises(TermSheetValidationError, match="Unknown calendar"):
        parse_term_sheet_dict(bad)

    # Zero coupon with non-zero rate
    bad = _base_term_sheet()
    bad["coupon"] = {"type": "zero", "rate": "0.05", "frequency": "none", "day_count": "ACT/365F"}
    with pytest.raises(TermSheetValidationError, match="Zero-coupon"):
        parse_term_sheet_dict(bad)

    # Floating floor > cap
    bad = _base_term_sheet()
    bad["coupon"] = {
        "type": "floating",
        "rate": "0",
        "frequency": "quarterly",
        "day_count": "ACT/365F",
        "floating": {
            "index_name": "MIBOR_OIS",
            "spread_bps": "150",
            "floor_rate": "0.09",
            "cap_rate": "0.07",
        },
    }
    with pytest.raises(TermSheetValidationError, match="floor_rate"):
        parse_term_sheet_dict(bad)

    # Amortisation schedule not summing to 100
    bad = _base_term_sheet()
    bad["redemption"] = {
        "type": "amortising",
        "amortisation_schedule": [
            {"date": "2028-06-12", "principal_pct": "40"},
            {"date": "2033-06-12", "principal_pct": "50"},
        ],
    }
    with pytest.raises(TermSheetValidationError, match="sum to 100"):
        parse_term_sheet_dict(bad)


def test_load_term_sheet_json_and_yaml_no_float_drift(tmp_path):
    json_path = tmp_path / "bond.json"
    data = _base_term_sheet()
    # Unquoted JSON float literal must be parsed as exact Decimal via parse_float=Decimal
    raw_json = json.dumps(data).replace('"0.0718"', "0.0718")
    json_path.write_text(raw_json, encoding="utf-8")
    ts_json = load_term_sheet(json_path)
    assert ts_json.coupon.rate == Decimal("0.0718")

    yaml_path = tmp_path / "bond.yaml"
    yaml_path.write_text(
        "instrument_id: NCD-01\n"
        "currency: INR\n"
        "face_value: 1000.00\n"
        "issue_date: 2024-01-15\n"
        "maturity_date: 2027-01-15\n"
        "settlement:\n"
        "  settlement_date: 2025-01-15\n"
        "coupon:\n"
        "  type: fixed\n"
        "  rate: 0.0845\n"
        "  frequency: annual\n"
        "  day_count: ACT/365F\n",
        encoding="utf-8",
    )
    ts_yaml = load_term_sheet(yaml_path)
    assert ts_yaml.coupon.rate == Decimal("0.0845")
    assert ts_yaml.issue_date == date(2024, 1, 15)

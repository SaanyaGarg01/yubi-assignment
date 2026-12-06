"""Determinism tests: identical inputs must produce bit-identical SHA-256 outputs."""

from dataclasses import asdict
import hashlib
import json

from pricing import price_from_yield, yield_from_price
from schema import parse_term_sheet_dict


def _hash_result(obj) -> str:
    payload = json.dumps(asdict(obj), default=str, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_repeated_pricing_runs_are_bit_identical():
    ts_dict = {
        "instrument_id": "DET-GSEC-01",
        "face_value": "1000",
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
    hashes_p = set()
    hashes_y = set()
    for _ in range(10):
        ts = parse_term_sheet_dict(ts_dict)
        p_res = price_from_yield(ts, "0.07345")
        y_res = yield_from_price(ts, "99.1234", is_clean=True)
        hashes_p.add(_hash_result(p_res))
        hashes_y.add(_hash_result(y_res))

    assert len(hashes_p) == 1
    assert len(hashes_y) == 1

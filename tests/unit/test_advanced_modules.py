"""Unit tests for the 6 advanced quantitative modules:
- Bond X-Ray (`xray.py`)
- Quant Red-Team (`red_team.py`)
- Engine Race Arena (`engine_race.py`)
- Reverse Pricing Solver (`reverse_solver.py`)
- Valuation Time Machine (`time_machine.py`)
- Quant Challenge Arena (`challenges.py`)
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import time

import pytest

from challenges import list_challenges, run_challenge
from curve import CurveInstrument, CurveInterpolation, bootstrap_zero_curve
from engine_race import GLOBAL_RACE_MANAGER
from red_team import list_attacks, run_red_team_suite
from reverse_solver import solve_reverse
from time_machine import GLOBAL_TIME_MACHINE
from xray import build_bond_xray


def _sample_term_sheet() -> dict:
    return {
        "instrument_id": "IN0020230085",
        "issuer_type": "sovereign",
        "currency": "INR",
        "face_value": "1000.00",
        "issue_date": "2023-08-14",
        "maturity_date": "2033-08-14",
        "settlement": {"settlement_date": "2025-02-11"},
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
        "pricing_conventions": {
            "yield_compounding": "periodic",
            "rounding_profile": "INDIA_FIMMDA",
        },
    }


def _sample_curve():
    instruments = [
        CurveInstrument(Decimal("0.25"), Decimal("0.0650"), "deposit"),
        CurveInstrument(Decimal("1.0"), Decimal("0.0675"), "par_bond"),
        CurveInstrument(Decimal("5.0"), Decimal("0.0705"), "par_bond"),
        CurveInstrument(Decimal("10.0"), Decimal("0.0720"), "par_bond"),
    ]
    return bootstrap_zero_curve(date(2025, 2, 11), instruments, interpolation=CurveInterpolation.LOG_LINEAR_DF)


def test_bond_xray_pipeline_and_replay():
    ts = _sample_term_sheet()
    xray_y = build_bond_xray(ts, ytm="0.0715")
    assert len(xray_y["stages"]) == 9
    assert all(s["status"] == "PASS" for s in xray_y["stages"])
    assert len(xray_y["dependency_tree"]["nodes"]) >= 8
    assert len(xray_y["dependency_tree"]["edges"]) >= 10
    assert len(xray_y["periods"]) > 0
    assert "formula_cf" in xray_y["periods"][0]
    assert "formula_pv" in xray_y["periods"][0]

    # Replay from clean price must reproduce exact YTM & hashes deterministically
    xray_p = build_bond_xray(ts, clean_price=xray_y["summary"]["clean_price"])
    assert abs(Decimal(xray_p["summary"]["ytm_pct"]) - Decimal("7.1500")) < Decimal("0.01")
    xray_y2 = build_bond_xray(ts, ytm="0.0715")
    assert xray_y["input_hash"] == xray_y2["input_hash"]
    assert xray_y["output_hash"] == xray_y2["output_hash"]

    with pytest.raises(ValueError):
        build_bond_xray(ts)


def test_quant_red_team_suite():
    attacks = list_attacks()
    assert len(attacks) >= 20
    cats = {a["category"] for a in attacks}
    assert {"DATE_ATTACKS", "NUMERICAL_ATTACKS", "INSTRUMENT_ATTACKS", "PERFORMANCE_ATTACKS"} <= cats

    report = run_red_team_suite(category="ALL", seed=42, custom_count=4)
    assert report["total_executed"] >= len(attacks) + 4
    assert report["invariant_violations"] == 0
    assert report["failed"] == 0


def test_engine_race_manager():
    job = GLOBAL_RACE_MANAGER.start_race(n_instruments=1000, workload="standard", repeats=2)
    deadline = time.time() + 15.0
    state = GLOBAL_RACE_MANAGER.get_race(job.race_id)
    while state["status"] in ("QUEUED", "RUNNING") and time.time() < deadline:
        time.sleep(0.05)
        state = GLOBAL_RACE_MANAGER.get_race(job.race_id)

    assert state["status"] == "COMPLETED"
    res = state["result"]
    assert res["n_instruments"] == 1000
    assert res["decimal_engine"]["throughput_per_sec"] > 0
    assert res["int64_engine"]["throughput_per_sec"] > res["decimal_engine"]["throughput_per_sec"]
    assert res["parity"]["parity_pct"] == 100.0
    assert len(GLOBAL_RACE_MANAGER.list_history()) >= 1


def test_reverse_solver_all_modes():
    ts = _sample_term_sheet()
    curve = _sample_curve()

    # 1. yield_to_price -> 2. price_to_ytm round-trip across brent & newton
    r_yp = solve_reverse(ts, mode="yield_to_price", method="brent", target_value="0.0715")
    assert r_yp["converged"] is True
    clean_str = r_yp["solution"]

    for meth in ("brent", "newton", "bisection"):
        r_py = solve_reverse(ts, mode="price_to_ytm", method=meth, target_value=clean_str)
        assert r_py["converged"] is True
        assert abs(float(r_py["solution"]) - 0.0715) < 1e-5
        assert len(r_py["trace"]) >= 1

    # 3. price_to_coupon
    r_pc = solve_reverse(
        ts, mode="price_to_coupon", method="brent", target_value="100.0", auxiliary_value="0.0718"
    )
    assert r_pc["converged"] is True
    assert abs(float(r_pc["solution"]) - 0.0718) < 1e-3

    # 4. price_to_spread
    r_ps = solve_reverse(ts, mode="price_to_spread", method="brent", target_value=clean_str, curve=curve)
    assert r_ps["converged"] is True
    assert len(r_ps["trace"]) >= 1

    # 5. accrued_to_settlement
    r_acc = solve_reverse(ts, mode="accrued_to_settlement", target_value="1.75")
    assert r_acc["converged"] is True
    assert len(r_acc["solution"]) == 10  # ISO date


def test_time_machine_list_compare_and_replay():
    snaps = GLOBAL_TIME_MACHINE.list_snapshots()
    assert len(snaps) >= 3
    newest = snaps[0]
    oldest = snaps[-1]

    diff = GLOBAL_TIME_MACHINE.compare_snapshots(oldest["snapshot_id"], newest["snapshot_id"])
    assert len(diff["input_changes"]) >= 1
    assert "clean_price" in diff["output_deltas"]

    # Older engine version must honestly report unavailable under mode='original'
    rep_orig = GLOBAL_TIME_MACHINE.replay_snapshot(oldest["snapshot_id"], mode="original")
    assert rep_orig["reproduced_exact"] is False

    # Current engine replay succeeds and current snapshot reproduces exact hash
    rep_cur = GLOBAL_TIME_MACHINE.replay_snapshot(newest["snapshot_id"], mode="current")
    assert rep_cur["reproduced_exact"] is True


def test_challenge_arena_all_four():
    chals = list_challenges()
    assert len(chals) == 6
    for c in chals:
        res = run_challenge(c["challenge_id"])
        assert res["passed"] is True, f"Challenge {c['challenge_id']} failed: {res['logs']}"

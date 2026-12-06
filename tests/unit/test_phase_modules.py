"""Unit & invariant tests for Phases 2-11 modules:
- Convention Impact Analyzer (`conventions.py`)
- Quant Autopsy (`autopsy.py`)
- Numerical Drift Observatory (`drift_observatory.py`)
- Bond Digital Twin (`digital_twin.py`)
- Market Regime Intelligence (`regimes.py`)
- Smart Bond Comparison (`comparison.py`)
- Smart Trade Ticket OMS (`trade_ticket.py`)
- Price Movement Attribution (`attribution.py`)
- Quant Challenge Arena 6/6 (`challenges.py`)
"""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest

from attribution import attribute_price_movement
from autopsy import GLOBAL_AUTOPSY_STORE
from challenges import list_challenges, run_challenge
from comparison import compare_instruments
from conventions import analyze_convention_impact
from digital_twin import build_bond_digital_twin
from drift_observatory import run_drift_observatory
from regimes import list_regimes, simulate_market_regime
from trade_ticket import GLOBAL_ORDER_OMS


def _base_bond() -> dict:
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


def test_convention_impact_analyzer():
    out = analyze_convention_impact(_base_bond(), ytm="0.0715")
    assert out["baseline"]["day_count"] == "30E/360_ISDA"
    assert len(out["comparisons"]) >= 6
    assert len(out["waterfall"]) == 6
    # Changing day count / frequency under identical yield must change price/accrued
    assert any(Decimal(c["clean_diff"]) != Decimal("0") for c in out["comparisons"])


def test_quant_autopsy_capture_replay_and_compare():
    rec = GLOBAL_AUTOPSY_STORE.capture_failure(
        instrument_id="BAD-MAT-01",
        calculation_stage="TERM_SHEET_VALIDATION",
        input_snapshot={"term_sheet": {**_base_bond(), "maturity_date": "2020-01-01"}, "ytm": "0.0715"},
        error=ValueError("maturity_date must be after issue_date"),
        failed_invariant="Invalid Dates Rejected",
    )
    assert rec.failure_id.startswith("FAIL-")
    assert len(GLOBAL_AUTOPSY_STORE.list_failures()) >= 1
    rep = GLOBAL_AUTOPSY_STORE.replay_failure(rec.failure_id)
    assert rep["inputs_modified"] is False
    assert rep["replay_outcome"] == "REPRODUCED_FAILURE"
    cmp = GLOBAL_AUTOPSY_STORE.compare_engines_on_failure(rec.failure_id)
    assert cmp["decimal_engine"]["status"] == "REJECTED"


def test_numerical_drift_observatory():
    res = run_drift_observatory(tolerance="1E-6")
    assert res["instruments_checked"] >= 6
    assert res["tolerance_violations"] == 0
    assert "Sovereign Fixed" in res["heatmap"]


def test_bond_digital_twin_lifecycle_and_scenarios():
    dt = build_bond_digital_twin(_base_bond(), valuation_date="2028-02-11", assumed_ytm="0.0715", spread_shock_bps=50.0)
    assert dt["selected_valuation_date"] == "2028-02-11"
    assert dt["hypothetical_scenario"]["is_hypothetical"] is True
    assert Decimal(dt["hypothetical_scenario"]["scenario_clean_price"]) < Decimal(dt["contractual_metrics"]["clean_price"])
    assert len(dt["remaining_cash_flows"]) < 18


def test_market_regime_intelligence():
    assert len(list_regimes()) == 8
    sim = simulate_market_regime(_base_bond(), base_ytm="0.0715", regime_id="inflation_shock")
    assert sim["is_simulated_regime"] is True
    assert Decimal(sim["regime_impact"]["price_change"]) < Decimal("0")


def test_smart_bond_comparison():
    b1 = {"label": "GSec 10Y", "ytm": "0.0715", "term_sheet": _base_bond()}
    b2 = {
        "label": "Short ZCB 3Y",
        "ytm": "0.0735",
        "term_sheet": {
            **_base_bond(),
            "instrument_id": "ZCB-3Y",
            "maturity_date": "2028-02-11",
            "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
        },
    }
    cmp = compare_instruments([b1, b2])
    assert len(cmp["instruments"]) == 2
    assert "ranking_methodology_note" in cmp


def test_smart_trade_ticket_idempotency_and_concurrency():
    ts = _base_bond()
    o1 = GLOBAL_ORDER_OMS.submit_order(
        idempotency_key="IDEMP-TEST-001",
        side="BUY",
        term_sheet_dict=ts,
        quantity_crore="50",
        limit_price="100.18",
        target_ytm="0.0715",
    )
    assert o1["status"] == "APPROVED"
    assert o1["duplicate_prevented"] is False

    # Concurrent duplicate submissions must return exact same order_id and duplicate_prevented=True
    results = []
    def worker():
        results.append(
            GLOBAL_ORDER_OMS.submit_order(
                idempotency_key="IDEMP-TEST-001",
                side="BUY",
                term_sheet_dict=ts,
                quantity_crore="50",
                limit_price="100.18",
                target_ytm="0.0715",
            )
        )
    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(r["order_id"] == o1["order_id"] and r["duplicate_prevented"] is True for r in results)

    # Hard reject on >5% deviation & review on high DV01
    o_rej = GLOBAL_ORDER_OMS.submit_order(
        idempotency_key="IDEMP-TEST-REJ",
        side="SELL",
        term_sheet_dict=ts,
        quantity_crore="10",
        limit_price="120.00",
        target_ytm="0.0715",
    )
    assert o_rej["status"] == "REJECTED"


def test_price_movement_attribution_reconciles():
    att = attribute_price_movement(
        _base_bond(),
        settlement_t0="2025-01-13",
        ytm_t0="0.0732",
        settlement_t1="2025-02-11",
        ytm_t1="0.0715",
        benchmark_shift_bps=-12.0,
        rolldown_bps=-2.0,
    )
    assert att["reconciles_within_tol"] is True
    assert len(att["factors"]) == 6


def test_challenge_arena_six_challenges():
    chals = list_challenges()
    assert len(chals) == 6
    for c in chals:
        r = run_challenge(c["challenge_id"])
        assert r["passed"] is True

"""Phase 4 unit tests: ConstantElasticityModel, Portfolio, Validation, MarketData, Reporting, Observatory, Benchmark."""

from datetime import date
from decimal import Decimal
import time

from benchmark_service import GLOBAL_BENCHMARK_MANAGER
from demand import ConstantElasticityModel
from market_data import GLOBAL_MARKET_DATA, MarketDataStore, validate_curve_instruments
from observatory import GLOBAL_OBSERVATORY
from portfolio import analyze_portfolio, parse_portfolio_csv
from reporting import AuditHistoryStore, dicts_to_csv, generate_pdf_report
from validation import run_adversarial_suite, run_invariant_suite, run_numerical_parity_suite


def test_constant_elasticity_power_law_and_scenarios():
    model = ConstantElasticityModel(
        base_demand_crore="500",
        reference_price_pct="100",
        elasticity_epsilon="2.5",
        liquidity_factor="1.1",
        stress_factor="0.95",
    )
    ev = model.evaluate("98.5", target_crore="550")
    assert ev.is_modeled_estimate is True
    assert ev.regime == "elastic"
    assert ev.modeled_demand_crore > Decimal("500")
    assert ev.market_clearing_price_pct is not None

    # Compare across multiple elasticities
    comp = model.compare_elasticities("98.5", ["0.5", "1.0", "2.5", "5.0"], target_crore="550")
    assert [c.regime for c in comp] == ["inelastic", "unitary", "elastic", "elastic"]


def test_portfolio_csv_import_ladder_concentration_and_stress():
    csv_text = (
        "label,instrument_id,issuer_type,sector,credit_rating,issue_date,maturity_date,coupon_rate,ytm,notional_crore\n"
        "GSec 2033,IN-GS33,sovereign,Sovereign,SOV,2023-08-14,2033-08-14,0.0718,0.0715,200\n"
        "HDFC NCD,INE001A,corporate,Financials,AAA,2024-01-15,2027-01-15,0.0790,0.0805,150\n"
        "Infra Bond,INE002B,corporate,Infrastructure,AA+,2024-06-01,2036-06-01,0.0835,0.0850,100\n"
    )
    positions = parse_portfolio_csv(csv_text)
    assert len(positions) == 3

    res = analyze_portfolio(positions)
    assert float(res["total_mv_crore"]) > 400.0
    assert float(res["total_pv01_lakhs"]) > 0.0
    assert len(res["maturity_ladder"]) == 5
    assert len(res["sector_concentration"]) == 3
    assert len(res["stress_scenarios"]) == 7


def test_validation_invariants_adversarial_and_parity():
    invs = run_invariant_suite()
    assert len(invs) == 10
    assert all(c["passed"] for c in invs), f"Failed invariants: {[c for c in invs if not c['passed']]}"

    adv = run_adversarial_suite()
    assert len(adv) == 11
    assert all(c["passed"] for c in adv), f"Failed adversarial: {[c for c in adv if not c['passed']]}"

    parity = run_numerical_parity_suite()
    assert parity["parity_pct"] == 100.0
    assert parity["passed_cases"] == parity["total_cases"]


def test_market_data_validation_and_import():
    store = MarketDataStore()
    datasets = store.list_datasets()
    assert len(datasets) >= 3
    assert all(d["is_demo_data"] is True for d in datasets)

    status, issues, cleaned = validate_curve_instruments(
        [
            {"tenor_years": "1", "rate": "0.065", "instrument_type": "par_bond"},
            {"tenor_years": "1", "rate": "0.066", "instrument_type": "par_bond"},  # duplicate
            {"tenor_years": "5", "rate": ""},  # missing
        ],
        reference_date=date(2025, 2, 11),
    )
    assert status == "WARNINGS"
    assert len(cleaned) == 1
    assert len(issues) >= 2

    rec = store.import_csv_or_json(
        dataset_id="custom_test",
        name="Custom CSV Curve",
        curve_type="custom",
        reference_date=date(2026, 1, 1),
        source="UnitTest CSV",
        raw_text="tenor_years,rate,instrument_type,frequency\n0.5,0.065,deposit,2\n2,0.069,par_bond,2\n",
        fmt="csv",
    )
    assert rec.is_demo_data is False
    assert rec.validation_status == "VALIDATED"


def test_reporting_audit_csv_and_pdf():
    audit = AuditHistoryStore(maxlen=10)
    rec = audit.record(
        instrument_id="IN0020230085",
        valuation_date="2025-02-11",
        rounding_profile="INDIA_FIMMDA",
        determinism_hash="abcdef1234567890",
        input_snapshot={"ytm": "0.0715"},
        output_summary={"clean": "100.1877"},
    )
    assert rec.audit_id == "AUD-00001"
    assert audit.get_record("AUD-00001").instrument_id == "IN0020230085"

    csv_out = dicts_to_csv([{"a": 1, "b": "x"}])
    assert "a,b" in csv_out

    pdf_bytes = generate_pdf_report("Yubi Test Valuation Report", ["Line 1: Clean = 100.1877", "Line 2: YTM = 7.15%"])
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_bytes


def test_async_benchmark_and_observatory():
    t0 = GLOBAL_OBSERVATORY.begin_request()
    GLOBAL_OBSERVATORY.end_request(t0, instruments=1)

    job = GLOBAL_BENCHMARK_MANAGER.start_job(n_instruments=1000, workload="mixed", repeats=2, warmup=True)
    for _ in range(50):
        st = GLOBAL_BENCHMARK_MANAGER.get_job(job.job_id)
        if st["status"] in ("COMPLETED", "FAILED"):
            break
        time.sleep(0.05)
    assert st["status"] == "COMPLETED", f"Benchmark failed: {st.get('error')}"
    assert st["result"]["instruments_processed"] == 1000
    assert st["result"]["numerical_parity_pct"] == 100.0
    snap = GLOBAL_OBSERVATORY.snapshot()
    assert snap["engine_health"] == "HEALTHY"
    assert snap["instruments_processed"] >= 1000

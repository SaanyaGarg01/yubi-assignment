"""Integration tests for Typer CLI and all institutional FastAPI endpoints."""

from pathlib import Path
import time

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from api import app
from cli import app as cli_app

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
runner = CliRunner()
client = TestClient(app)


def test_cli_price_explain_risk_demand_and_demo():
    gsec = str(_DATA_DIR / "gsec_2033.json")
    curve = str(_DATA_DIR / "india_sovereign_curve.json")
    book = str(_DATA_DIR / "ebp_order_book.json")

    r_price = runner.invoke(cli_app, ["price", gsec, "--yield", "0.0715", "--explain"])
    assert r_price.exit_code == 0
    assert "Bond Pricing Audit Trace" in r_price.stdout

    r_risk = runner.invoke(cli_app, ["risk", gsec, "--yield", "0.0715", "--curve", curve])
    assert r_risk.exit_code == 0
    assert "Effective Duration" in r_risk.stdout

    r_dem = runner.invoke(cli_app, ["demand", gsec, "--book", book, "--target-crore", "500"])
    assert r_dem.exit_code == 0
    assert "Clearing Coupon" in r_dem.stdout

    r_demo = runner.invoke(cli_app, ["demo"])
    assert r_demo.exit_code == 0
    assert "bonds/min" in r_demo.stdout


def test_all_api_workspaces_end_to_end():
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    presets = client.get("/api/presets").json()
    expected_keys = {"gsec_2033", "ncd_amort", "frb_mibor", "zcb_5y", "tbill_182d", "perp_at1", "century_100y"}
    assert set(presets["bonds"].keys()) == expected_keys
    curve_data = presets["curve"]
    book_data = presets["order_book"]

    portfolio_items = []
    last_audit_id = None
    for key, b_obj in presets["bonds"].items():
        p_resp = client.post(
            "/api/price",
            json={
                "term_sheet": b_obj["term_sheet"],
                "ytm": b_obj["default_ytm"],
                "curve_instruments": curve_data["instruments"],
                "curve_reference_date": curve_data["reference_date"],
            },
        )
        assert p_resp.status_code == 200, f"{key} failed: {p_resp.text}"
        pdata = p_resp.json()
        last_audit_id = pdata["audit_id"]
        assert "explanation" in pdata
        assert len(pdata["cash_flows"]) > 0
        if key != "perp_at1":
            assert pdata["spreads"]["i_spread_bps"] is not None
            assert pdata["oas"]["oas_bps"] is not None
        if key == "ncd_amort":
            assert pdata["yield_to_worst"] is not None

        portfolio_items.append({
            "label": b_obj["label"],
            "term_sheet": b_obj["term_sheet"],
            "ytm": b_obj["default_ytm"],
            "weight_crore": "100",
        })

    c_resp = client.post(
        "/api/curves/build",
        json={"dataset_id": "in_gsec_current", "interpolation": "cubic_spline", "compare_dataset_id": "in_mibor_ois"},
    )
    assert c_resp.status_code == 200
    cdata = c_resp.json()
    assert len(cdata["curve_grid"]) == 11
    assert cdata["compare_grid"] is not None
    assert float(cdata["nelson_siegel"]["rmse_bps"]) < 10.0

    imp_resp = client.post(
        "/api/market-data/import",
        json={
            "dataset_id": "api_custom_01",
            "name": "API Custom",
            "curve_type": "custom",
            "reference_date": "2025-02-11",
            "source": "TestClient",
            "fmt": "csv",
            "raw_text": "tenor_years,rate,instrument_type,frequency\n0.5,0.065,deposit,2\n5,0.072,par_bond,2\n",
        },
    )
    assert imp_resp.status_code == 200
    assert client.get("/api/market-data").status_code == 200

    scen_resp = client.post(
        "/api/scenario",
        json={
            "term_sheet": presets["bonds"]["gsec_2033"]["term_sheet"],
            "base_ytm": "0.0715",
            "scenario_type": "bull_steepener",
            "notional_crore": "100",
            "curve_instruments": curve_data["instruments"],
            "curve_reference_date": curve_data["reference_date"],
        },
    )
    assert scen_resp.status_code == 200
    sdata = scen_resp.json()
    assert len(sdata["shock_table"]) == 7
    assert len(sdata["heatmap"]) == 5

    d1 = client.post(
        "/api/demand",
        json={
            "term_sheet": presets["bonds"]["gsec_2033"]["term_sheet"],
            "model_type": "ebp_logistic",
            "bids": book_data["bids"],
            "target_crore": "500",
        },
    )
    assert d1.status_code == 200 and d1.json()["recommended_coupon_pct"] is not None

    d2 = client.post(
        "/api/demand",
        json={
            "term_sheet": presets["bonds"]["gsec_2033"]["term_sheet"],
            "model_type": "constant_elasticity",
            "base_demand_crore": "500",
            "reference_price_pct": "100.0",
            "current_price_pct": "98.5",
            "elasticity_epsilon": "2.5",
            "target_crore": "520",
        },
    )
    assert d2.status_code == 200
    assert d2.json()["is_modeled_estimate"] is True
    assert len(d2.json()["scenario_comparison"]) == 5

    p_resp = client.post("/api/portfolio", json={"items": portfolio_items})
    assert p_resp.status_code == 200
    assert len(p_resp.json()["rows"]) == 7

    csv_resp = client.post(
        "/api/portfolio/import-csv",
        json={
            "csv_text": "label,instrument_id,issue_date,maturity_date,coupon_rate,ytm,notional_crore\nGSec,GS33,2023-08-14,2033-08-14,0.0718,0.0715,100\n"
        },
    )
    assert csv_resp.status_code == 200

    v_resp = client.post("/api/validation/run")
    assert v_resp.status_code == 200
    vdata = v_resp.json()
    assert vdata["invariants_passed"] == 10
    assert vdata["adversarial_passed"] == 11
    assert vdata["parity"]["parity_pct"] == 100.0

    obs = client.get("/api/observatory").json()
    assert obs["engine_health"] == "HEALTHY"
    assert obs["invariant_test_status"] == "PASS"

    b_start = client.post("/api/benchmarks/start", json={"n_instruments": 1000, "workload": "standard", "repeats": 1})
    assert b_start.status_code == 200
    jid = b_start.json()["job_id"]
    for _ in range(50):
        jst = client.get(f"/api/benchmarks/{jid}").json()
        if jst["status"] == "COMPLETED":
            break
        time.sleep(0.05)
    assert jst["status"] == "COMPLETED"
    assert len(client.get("/api/benchmarks/history").json()["history"]) >= 1

    assert client.get("/api/audit/history").status_code == 200
    rep = client.post(f"/api/audit/replay/{last_audit_id}")
    assert rep.status_code == 200 and rep.json()["bit_identical"] is True

    csv_exp = client.post("/api/reports/export", json={"report_type": "valuation", "format": "csv", "rows": [{"a": 1}]})
    assert csv_exp.status_code == 200 and "a" in csv_exp.text
    pdf_exp = client.post("/api/reports/export", json={"report_type": "valuation", "format": "pdf", "summary_lines": ["Clean: 100.1877"]})
    assert pdf_exp.status_code == 200 and pdf_exp.content.startswith(b"%PDF-1.4")


def test_api_advanced_modules():
    client = TestClient(app)
    presets = client.get("/api/presets").json()
    gsec = presets["bonds"]["gsec_2033"]["term_sheet"]
    curve_inst = presets["curve"]["instruments"]
    curve_ref = presets["curve"]["reference_date"]

    # 1. Bond X-Ray
    xr = client.post(
        "/api/xray",
        json={"term_sheet": gsec, "ytm": "0.0715", "curve_instruments": curve_inst, "curve_reference_date": curve_ref},
    )
    assert xr.status_code == 200
    xdat = xr.json()
    assert len(xdat["stages"]) == 9
    assert len(xdat["periods"]) > 0

    # 2. Quant Red-Team
    assert len(client.get("/api/red-team/attacks").json()["attacks"]) >= 20
    rt = client.post("/api/red-team/run", json={"category": "ALL", "seed": 42, "custom_count": 3})
    assert rt.status_code == 200
    assert rt.json()["invariant_violations"] == 0

    # 3. Engine Race Arena
    r_start = client.post("/api/race/start", json={"n_instruments": 1000, "workload": "standard", "repeats": 2})
    assert r_start.status_code == 200
    rid = r_start.json()["race_id"]
    for _ in range(80):
        rst = client.get(f"/api/race/{rid}").json()
        if rst["status"] == "COMPLETED":
            break
        time.sleep(0.05)
    assert rst["status"] == "COMPLETED"
    assert rst["result"]["parity"]["parity_pct"] == 100.0
    assert len(client.get("/api/race/history").json()["history"]) >= 1

    # 4. Reverse Solver
    rs = client.post(
        "/api/reverse-solve",
        json={"term_sheet": gsec, "mode": "price_to_ytm", "method": "brent", "target_value": "100.20"},
    )
    assert rs.status_code == 200
    assert rs.json()["converged"] is True

    # 5. Valuation Time Machine
    snaps = client.get("/api/time-machine/snapshots").json()["snapshots"]
    assert len(snaps) >= 3
    cmp_resp = client.post(
        "/api/time-machine/compare",
        json={"snapshot_a": snaps[-1]["snapshot_id"], "snapshot_b": snaps[0]["snapshot_id"]},
    )
    assert cmp_resp.status_code == 200
    rep_resp = client.post(
        "/api/time-machine/replay",
        json={"snapshot_id": snaps[0]["snapshot_id"], "mode": "current"},
    )
    assert rep_resp.status_code == 200
    assert rep_resp.json()["reproduced_exact"] is True

    # 6. Challenge Arena
    chals = client.get("/api/challenges").json()["challenges"]
    assert len(chals) == 6
    c_run = client.post(f"/api/challenges/{chals[0]['challenge_id']}/run")
    assert c_run.status_code == 200
    assert c_run.json()["passed"] is True


def test_api_institutional_platform_endpoints():
    client = TestClient(app)
    presets = client.get("/api/presets").json()
    gsec = presets["bonds"]["gsec_2033"]["term_sheet"]
    corp = presets["bonds"]["zcb_5y"]["term_sheet"]

    # Command Center
    cc = client.get("/api/command-center")
    assert cc.status_code == 200
    assert "observatory" in cc.json()

    # Convention Impact Analyzer
    conv = client.post("/api/conventions/analyze", json={"term_sheet": gsec, "ytm": "0.0715"})
    assert conv.status_code == 200
    assert len(conv.json()["waterfall"]) == 6

    # Quant Autopsy (automated capture via bad /api/price + explicit trigger)
    bad = client.post("/api/price", json={"term_sheet": {**gsec, "maturity_date": "2020-01-01"}, "ytm": "0.07"})
    assert bad.status_code == 400
    trig = client.post("/api/autopsy/trigger-diagnostic", json={"scenario": "invalid_maturity"})
    assert trig.status_code == 200 and trig.json()["captured"] is True
    fid = trig.json()["failure_id"]
    assert client.post(f"/api/autopsy/{fid}/replay").json()["inputs_modified"] is False
    assert client.post(f"/api/autopsy/{fid}/compare").status_code == 200

    # Numerical Drift Observatory
    drift = client.get("/api/drift/run?tolerance=1E-6")
    assert drift.status_code == 200 and drift.json()["tolerance_violations"] == 0

    # Bond Digital Twin
    dt = client.post("/api/digital-twin", json={"term_sheet": gsec, "valuation_date": "2027-02-11", "assumed_ytm": "0.0715", "spread_shock_bps": 25})
    assert dt.status_code == 200 and dt.json()["hypothetical_scenario"]["is_hypothetical"] is True

    # Market Regime Intelligence
    assert len(client.get("/api/regimes").json()["regimes"]) == 8
    reg = client.post("/api/regimes/simulate", json={"term_sheet": gsec, "regime_id": "inflation_shock"})
    assert reg.status_code == 200 and reg.json()["is_simulated_regime"] is True

    # Smart Bond Comparison
    cmp = client.post("/api/compare", json={"items": [{"label": "GS", "ytm": "0.0715", "term_sheet": gsec}, {"label": "NCD", "ytm": "0.0805", "term_sheet": corp}]})
    assert cmp.status_code == 200 and len(cmp.json()["instruments"]) == 2

    # Smart Trade Ticket (Atomic Idempotency)
    o1 = client.post("/api/orders/submit", json={"idempotency_key": "API-ORD-01", "side": "BUY", "term_sheet": gsec, "quantity_crore": "25", "limit_price": "100.18", "target_ytm": "0.0715"})
    o2 = client.post("/api/orders/submit", json={"idempotency_key": "API-ORD-01", "side": "BUY", "term_sheet": gsec, "quantity_crore": "25", "limit_price": "100.18", "target_ytm": "0.0715"})
    assert o1.status_code == 200 and o1.json()["status"] == "APPROVED" and o2.json()["duplicate_prevented"] is True

    # Price Movement Attribution
    attr = client.post("/api/attribution", json={"term_sheet": gsec, "settlement_t0": "2025-01-13", "ytm_t0": "0.0732", "settlement_t1": "2025-02-11", "ytm_t1": "0.0715", "benchmark_shift_bps": -12, "rolldown_bps": -2})
    assert attr.status_code == 200 and attr.json()["reconciles_within_tol"] is True

"""FastAPI REST orchestration layer for the Yubi Institutional Fixed-Income Quant Terminal."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from benchmark_service import GLOBAL_BENCHMARK_MANAGER
from curve import (
    CurveInstrument,
    CurveInterpolation,
    ZeroCurve,
    bootstrap_zero_curve,
    compute_bootstrap_residuals,
    fit_nelson_siegel,
    nelson_siegel_zero_rate,
)
from demand import (
    ConstantElasticityModel,
    build_order_book,
    calibrate_demand_curve,
    clear_issue,
)
from market_data import GLOBAL_MARKET_DATA
from observatory import GLOBAL_OBSERVATORY
from portfolio import PortfolioPosition, analyze_portfolio, parse_portfolio_csv
from pricing import format_explain_report, price_from_yield, yield_from_price, yield_to_worst
from reporting import ENGINE_VERSION, GLOBAL_AUDIT_STORE, dicts_to_csv, generate_pdf_report
from risk import (
    compute_i_spread,
    compute_key_rate_durations,
    compute_oas,
    compute_risk_metrics,
    compute_spread_metrics,
)
from rounding import HUNDRED, ONE, TEN_THOUSAND, ZERO
from schema import CouponType, TermSheetValidationError, load_term_sheet, parse_term_sheet_dict
from validation import run_adversarial_suite, run_invariant_suite, run_numerical_parity_suite
from xray import build_bond_xray
from red_team import list_attacks, run_red_team_suite
from engine_race import GLOBAL_RACE_MANAGER
from reverse_solver import solve_reverse
from time_machine import GLOBAL_TIME_MACHINE
from challenges import list_challenges, run_challenge
from attribution import attribute_price_movement
from autopsy import GLOBAL_AUTOPSY_STORE
from comparison import compare_instruments
from conventions import analyze_convention_impact
from digital_twin import build_bond_digital_twin
from drift_observatory import run_drift_observatory
from regimes import list_regimes, simulate_market_regime
from trade_ticket import GLOBAL_ORDER_OMS

_DATA_DIR = _SRC_DIR.parent / "data"
_STATIC_DIR = _SRC_DIR / "static"
if not _STATIC_DIR.exists():
    _STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Yubi Institutional Fixed-Income Quant & Elasticity Terminal",
    version=ENGINE_VERSION,
    description="Deterministic Decimal(prec=28) & Int64 fixed-income pricing, curve, risk, elasticity & validation API",
)
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


class PriceRequest(BaseModel):
    term_sheet: dict[str, Any]
    ytm: Optional[str] = None
    clean_price: Optional[str] = None
    dirty_price: Optional[str] = None
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None
    curve_interpolation: str = "log_linear_df"
    volatility_bps: str = "80"


class CurveBuildRequest(BaseModel):
    dataset_id: Optional[str] = "in_gsec_current"
    instruments: Optional[list[dict[str, Any]]] = None
    reference_date: Optional[date] = None
    interpolation: str = "log_linear_df"
    parallel_bps: float = 0.0
    short_twist_bps: float = 0.0
    long_twist_bps: float = 0.0
    compare_dataset_id: Optional[str] = None


class MarketDataImportRequest(BaseModel):
    dataset_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    curve_type: str = "custom"
    reference_date: date
    source: str = "User Upload"
    fmt: str = "csv"
    raw_text: str = Field(..., min_length=1)


class ScenarioRequest(BaseModel):
    term_sheet: dict[str, Any]
    base_ytm: str = "0.0715"
    scenario_type: str = "custom"
    parallel_bps: float = 50.0
    twist_2s10s_bps: float = 0.0
    spread_shock_bps: float = 0.0
    volatility_bps: float = 80.0
    notional_crore: str = "100.0"
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None


class DemandRequest(BaseModel):
    term_sheet: dict[str, Any]
    model_type: str = "ebp_logistic"  # "ebp_logistic" or "constant_elasticity"
    bids: list[dict[str, Any]] = Field(default_factory=list)
    target_crore: str = "500"
    issue_price_pct: str = "100.0"
    base_demand_crore: str = "500"
    reference_price_pct: str = "100.0"
    current_price_pct: str = "99.0"
    elasticity_epsilon: str = "2.5"
    liquidity_factor: str = "1.0"
    stress_factor: str = "1.0"
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None


class PortfolioRequest(BaseModel):
    items: list[dict[str, Any]]
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None


class PortfolioCsvRequest(BaseModel):
    csv_text: str = Field(..., min_length=1)
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None


class BenchmarkStartRequest(BaseModel):
    n_instruments: int = 50_000
    workload: str = "standard"
    repeats: int = 3
    warmup: bool = True
    concurrency: int = 4


class ReportExportRequest(BaseModel):
    report_type: str  # "valuation", "cashflows", "risk", "scenario", "portfolio", "benchmark", "validation"
    format: str = "csv"  # "csv" or "pdf"
    title: str = "Yubi Institutional Fixed-Income Report"
    rows: list[dict[str, Any]] = Field(default_factory=list)
    summary_lines: list[str] = Field(default_factory=list)


def _build_curve(
    instruments: Optional[list[dict[str, Any]]],
    ref_dt: date,
    interp_str: str = "log_linear_df",
) -> ZeroCurve | None:
    if not instruments:
        return None
    insts = [
        CurveInstrument(
            tenor_years=Decimal(str(i["tenor_years"])),
            rate=Decimal(str(i["rate"])),
            instrument_type=i.get("instrument_type", "par_bond"),
            frequency=int(i.get("frequency", 2)),
        )
        for i in instruments
    ]
    interp = CurveInterpolation.LOG_LINEAR_DF if interp_str == "nelson_siegel" else CurveInterpolation(interp_str)
    curve = bootstrap_zero_curve(ref_dt, insts, interpolation=interp)
    if interp_str == "nelson_siegel":
        ns = fit_nelson_siegel(curve.tenors, curve.zero_rates)
        return ZeroCurve.from_nelson_siegel(ref_dt, ns, tenors=curve.tenors)
    return curve


def _load_presets_payload() -> dict[str, Any]:
    presets: dict[str, Any] = {}
    preset_files = [
        ("gsec_2033", "7.18% GS 2033 (Sovereign)", "0.0715", "Sovereign", "SOV", _DATA_DIR / "gsec_2033.json"),
        ("ncd_amort", "Step-Up Amort Callable NCD", "0.0845", "Financials", "AA+", _DATA_DIR / "ncd_amort_stepup.yaml"),
        ("frb_mibor", "T-Bill + 95bps FRB", "0.0740", "Sovereign", "SOV", _DATA_DIR / "frb_mibor.json"),
    ]
    for key, label, default_y, sec, rtg, path in preset_files:
        if path.exists():
            ts = load_term_sheet(path)
            d = ts.model_dump(mode="json")
            d["sector"] = sec
            d["credit_rating"] = rtg
            presets[key] = {"label": label, "default_ytm": default_y, "term_sheet": d}

    presets["zcb_5y"] = {
        "label": "5Y Zero-Coupon Strip",
        "default_ytm": "0.0735",
        "term_sheet": {
            "instrument_id": "IN-STRIPS-2030",
            "issuer_type": "sovereign",
            "sector": "Sovereign",
            "credit_rating": "SOV",
            "currency": "INR",
            "face_value": "1000.00",
            "issue_date": "2025-02-11",
            "maturity_date": "2030-02-11",
            "settlement": {"trade_date": "2025-02-10", "settlement_days": 1},
            "coupon": {"type": "zero", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
            "schedule_conventions": {"calendar": "IN_MUMBAI"},
            "redemption": {"type": "bullet", "redemption_price_pct": "100.0"},
            "pricing_conventions": {"yield_compounding": "annual", "rounding_profile": "INDIA_FIMMDA"},
        },
    }
    presets["tbill_182d"] = {
        "label": "182D Treasury Bill",
        "default_ytm": "0.0660",
        "term_sheet": {
            "instrument_id": "IN-TBILL-182D",
            "issuer_type": "sovereign",
            "sector": "Money Market",
            "credit_rating": "SOV",
            "currency": "INR",
            "face_value": "100.00",
            "issue_date": "2025-02-11",
            "maturity_date": "2025-08-12",
            "settlement": {"settlement_date": "2025-02-11"},
            "coupon": {"type": "tbill", "rate": "0", "frequency": "none", "day_count": "ACT/365F"},
            "schedule_conventions": {"calendar": "IN_MUMBAI"},
            "redemption": {"type": "bullet", "redemption_price_pct": "100.0"},
            "pricing_conventions": {"yield_compounding": "annual", "rounding_profile": "INDIA_FIMMDA"},
        },
    }
    presets["perp_at1"] = {
        "label": "AT1 Perpetual Bond (9.50%)",
        "default_ytm": "0.0910",
        "term_sheet": {
            "instrument_id": "BANK-AT1-PERP",
            "issuer_type": "corporate",
            "sector": "Financials",
            "credit_rating": "AA",
            "currency": "INR",
            "face_value": "1000000.00",
            "issue_date": "2024-02-11",
            "maturity_date": None,
            "settlement": {"settlement_date": "2025-02-11"},
            "coupon": {"type": "perpetual", "rate": "0.0950", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
            "schedule_conventions": {"calendar": "IN_MUMBAI"},
            "redemption": {"type": "bullet", "redemption_price_pct": "100.0"},
            "pricing_conventions": {"yield_compounding": "periodic", "rounding_profile": "INDIA_FIMMDA"},
        },
    }
    presets["century_100y"] = {
        "label": "100Y Century Bond (USD)",
        "default_ytm": "0.0680",
        "term_sheet": {
            "instrument_id": "CENTURY-2125-USD",
            "issuer_type": "corporate",
            "sector": "Infrastructure",
            "credit_rating": "A+",
            "currency": "USD",
            "face_value": "1000.00",
            "issue_date": "2025-01-15",
            "maturity_date": "2125-01-15",
            "settlement": {"trade_date": "2025-02-10", "settlement_days": 2},
            "coupon": {"type": "fixed", "rate": "0.0650", "frequency": "semi_annual", "day_count": "30/360_US"},
            "schedule_conventions": {"calendar": "US_NY", "business_day_convention": "modified_following", "accrual_convention": "unadjusted"},
            "redemption": {"type": "bullet", "redemption_price_pct": "100.0"},
            "pricing_conventions": {"yield_compounding": "periodic", "rounding_profile": "US_TREASURY"},
        },
    }

    curve_data = None
    curve_path = _DATA_DIR / "india_sovereign_curve.json"
    if curve_path.exists():
        curve_data = json.loads(curve_path.read_text(encoding="utf-8"))

    book_data = None
    book_path = _DATA_DIR / "ebp_order_book.json"
    if book_path.exists():
        book_data = json.loads(book_path.read_text(encoding="utf-8"))

    return {
        "bonds": presets,
        "curve": curve_data,
        "order_book": book_data,
        "market_datasets": GLOBAL_MARKET_DATA.list_datasets(),
    }


@app.get("/")
def dashboard() -> FileResponse:
    return FileResponse(str(_STATIC_DIR / "index.html"))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": ENGINE_VERSION}


@app.get("/api/presets")
def api_presets() -> dict[str, Any]:
    return _load_presets_payload()


@app.post("/api/price")
def api_price(req: PriceRequest) -> dict[str, Any]:
    provided = sum(x is not None for x in (req.ytm, req.clean_price, req.dirty_price))
    if provided != 1:
        raise HTTPException(status_code=422, detail="Provide exactly one of 'ytm', 'clean_price', or 'dirty_price'")

    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ts = parse_term_sheet_dict(req.term_sheet)
        ref_dt = req.curve_reference_date or ts.settlement.settlement_date or ts.settlement.trade_date
        assert ref_dt is not None
        curve = _build_curve(req.curve_instruments, ref_dt, req.curve_interpolation)

        if req.ytm is not None:
            res = price_from_yield(ts, req.ytm, curve=curve)
        elif req.clean_price is not None:
            res = yield_from_price(ts, req.clean_price, is_clean=True, curve=curve)
        else:
            assert req.dirty_price is not None
            res = yield_from_price(ts, req.dirty_price, is_clean=False, curve=curve)

        risk = compute_risk_metrics(ts, ytm=res.ytm_exact, curve=curve)

        ytw_payload = None
        if ts.embedded_options.call_schedule or ts.embedded_options.put_schedule:
            ytw = yield_to_worst(ts, res.clean_price_exact, is_clean=True, curve=curve)
            ytw_payload = {
                "ytm_pct": f"{(ytw.ytm * HUNDRED):.4f}",
                "ytw_pct": f"{(ytw.yield_to_worst * HUNDRED):.4f}",
                "worst_type": ytw.worst_type,
                "worst_date": str(ytw.worst_date),
                "call_yields": [{"date": str(d), "yield_pct": f"{(y * HUNDRED):.4f}"} for d, y in ytw.call_yields],
                "put_yields": [{"date": str(d), "yield_pct": f"{(y * HUNDRED):.4f}"} for d, y in ytw.put_yields],
            }

        spreads = None
        krd_payload = None
        curve_points_out = None
        oas_payload = None
        if curve is not None:
            if ts.coupon.type != CouponType.PERPETUAL:
                sp = compute_spread_metrics(ts, res.clean_price_exact, curve, is_clean=True)
                # Also compute I-spread against demo OIS swap curve
                ois_rec = GLOBAL_MARKET_DATA.get_dataset("in_mibor_ois")
                ois_curve = bootstrap_zero_curve(ois_rec.reference_date, GLOBAL_MARKET_DATA.to_curve_instruments(ois_rec))
                i_sp, ois_bench = compute_i_spread(ts, res.ytm_exact, ois_curve)
                spreads = {
                    "z_spread_bps": f"{sp.z_spread_bps:.2f}",
                    "g_spread_bps": f"{sp.g_spread_bps:.2f}",
                    "i_spread_bps": f"{(i_sp * TEN_THOUSAND):.2f}",
                    "benchmark_yield_pct": f"{(sp.benchmark_yield * HUNDRED):.4f}",
                    "ois_benchmark_pct": f"{(ois_bench * HUNDRED):.4f}",
                }
                krd_res = compute_key_rate_durations(ts, curve, z_spread=sp.z_spread)
                krd_payload = {
                    "effective_duration": f"{krd_res.effective_duration:.4f}",
                    "effective_convexity": f"{krd_res.effective_convexity:.4f}",
                    "sum_of_krds": f"{krd_res.sum_of_krds:.4f}",
                    "pillars": [{"tenor": float(t), "krd": float(k)} for t, k in krd_res.key_rate_durations],
                }
                if ts.embedded_options.call_schedule or ts.embedded_options.put_schedule:
                    oas_res = compute_oas(ts, res.clean_price_exact, curve, volatility_bps=req.volatility_bps, is_clean=True)
                    oas_payload = {
                        "oas_bps": f"{oas_res.oas_bps:.2f}",
                        "option_value_per_100": f"{oas_res.option_value_per_100:.4f}",
                        "effective_duration": str(oas_res.effective_duration),
                        "effective_convexity": str(oas_res.effective_convexity),
                        "volatility_bps": str(oas_res.volatility_bps),
                        "tree_steps": oas_res.tree_steps,
                    }
                else:
                    oas_payload = {
                        "oas_bps": f"{sp.z_spread_bps:.2f}",
                        "option_value_per_100": "0.0000",
                        "effective_duration": f"{krd_res.effective_duration:.6f}",
                        "effective_convexity": f"{krd_res.effective_convexity:.6f}",
                        "volatility_bps": req.volatility_bps,
                        "tree_steps": 0,
                    }

            curve_points_out = [
                {
                    "tenor": float(t),
                    "zero_pct": float(z * HUNDRED),
                    "par_pct": float(curve.par_yield(t, frequency=2) * HUNDRED),
                    "df": float(df),
                }
                for t, z, df in zip(curve.tenors, curve.zero_rates, curve.discount_factors)
            ]

        center_y = res.ytm_exact
        curve_points = []
        for step in range(-12, 13):
            y_pt = center_y + Decimal(step) * Decimal("0.0025")
            if ts.coupon.type == CouponType.PERPETUAL and y_pt <= Decimal("0.005"):
                continue
            if y_pt < Decimal("-0.05"):
                continue
            try:
                p_pt = price_from_yield(ts, y_pt, curve=curve)
                curve_points.append({
                    "yield_pct": float(y_pt * HUNDRED),
                    "clean_price": float(p_pt.clean_price_rounded),
                    "dirty_price": float(p_pt.dirty_price_rounded),
                })
            except ValueError:
                continue

        explain_txt = format_explain_report(res)
        det_hash = hashlib.sha256(explain_txt.encode("utf-8")).hexdigest()[:16]

        explanation_struct = {
            "input_parameters": {
                "instrument_id": ts.instrument_id,
                "issuer_type": ts.issuer_type,
                "face_value": str(ts.face_value),
                "currency": ts.currency,
                "coupon_type": ts.coupon.type.value,
                "coupon_rate": str(ts.coupon.rate),
                "ytm_input_or_solved": str(res.ytm_exact),
            },
            "selected_conventions": {
                "day_count": ts.coupon.day_count.value,
                "frequency": ts.coupon.frequency.value,
                "calendar": ts.schedule_conventions.calendar,
                "business_day_convention": ts.schedule_conventions.business_day_convention.value,
                "accrual_convention": ts.schedule_conventions.accrual_convention.value,
                "yield_compounding": res.yield_compounding.value,
                "ex_coupon_days": ts.schedule_conventions.ex_coupon_days,
                "record_date_days": ts.schedule_conventions.record_date_days,
            },
            "intermediate_calculations": {
                "settlement_date": str(res.settlement_date),
                "future_cash_flows": len(res.cash_flows),
                "sum_of_pvs_exact": f"{res.dirty_price_exact:.10f}",
                "accrued_exact": f"{res.accrued_exact:.10f}",
                "clean_exact": f"{res.clean_price_exact:.10f}",
            },
            "precision_and_rounding": {
                "working_precision": "28 significant decimal digits (decimal.Decimal)",
                "rounding_profile": res.rounding_profile,
                "clean_dirty_reconciliation": "clean_rounded = dirty_rounded - accrued_rounded",
            },
        }

        audit_rec = GLOBAL_AUDIT_STORE.record(
            instrument_id=res.instrument_id,
            valuation_date=str(res.settlement_date),
            rounding_profile=res.rounding_profile,
            determinism_hash=det_hash,
            input_snapshot=req.model_dump(mode="json"),
            output_summary={
                "clean_price": str(res.clean_price_rounded),
                "dirty_price": str(res.dirty_price_rounded),
                "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
                "mod_duration": f"{risk.modified_duration:.4f}",
            },
        )
        GLOBAL_TIME_MACHINE.record_snapshot(
            term_sheet=req.term_sheet,
            ytm=str(res.ytm_exact),
            settlement_date=str(res.settlement_date),
            market_data_snapshot={
                "curve_instruments": len(req.curve_instruments or []),
                "interpolation": req.curve_interpolation,
            },
            curve_version=req.curve_interpolation if req.curve_instruments else "yield_only",
            engine_version=ENGINE_VERSION,
            rounding_profile=res.rounding_profile,
            outputs={
                "clean_price": str(res.clean_price_rounded),
                "dirty_price": str(res.dirty_price_rounded),
                "accrued_interest": str(res.accrued_rounded),
                "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
                "mod_duration": f"{risk.modified_duration:.4f}",
                "dv01_per_100": f"{risk.dv01_per_100:.6f}",
            },
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=False,
            category=ts.coupon.type.value,
            event=f"Priced {res.instrument_id} Clean={res.clean_price_rounded} YTM={(res.ytm_exact * HUNDRED):.2f}%",
        )

        return {
            "audit_id": audit_rec.audit_id,
            "engine_version": ENGINE_VERSION,
            "instrument_id": res.instrument_id,
            "settlement_date": str(res.settlement_date),
            "compounding": f"{res.yield_compounding.value} (freq={res.compounding_frequency})",
            "rounding_profile": res.rounding_profile,
            "determinism_hash": det_hash,
            "explain_report": explain_txt,
            "explanation": explanation_struct,
            "ytm": str(res.ytm_rounded),
            "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
            "clean_price": str(res.clean_price_rounded),
            "accrued_interest": str(res.accrued_rounded),
            "dirty_price": str(res.dirty_price_rounded),
            "clean_exact": f"{res.clean_price_exact:.8f}",
            "accrued_exact": f"{res.accrued_exact:.8f}",
            "dirty_exact": f"{res.dirty_price_exact:.8f}",
            "settlement_cash_amount": str(res.settlement_cash_amount),
            "face_value": str(ts.face_value),
            "currency": ts.currency,
            "is_ex_coupon": res.is_ex_coupon,
            "risk": {
                "macaulay_duration": f"{risk.macaulay_duration:.6f}",
                "modified_duration": f"{risk.modified_duration:.6f}",
                "effective_duration": oas_payload["effective_duration"] if oas_payload else f"{risk.modified_duration:.6f}",
                "convexity": f"{risk.convexity:.6f}",
                "dv01_per_100": f"{risk.dv01_per_100:.6f}",
                "pv01_cash": f"{risk.pv01_cash:.4f}",
            },
            "yield_to_worst": ytw_payload,
            "spreads": spreads,
            "oas": oas_payload,
            "key_rate_durations": krd_payload,
            "zero_curve": curve_points_out,
            "cash_flows": [
                {
                    "period": r.period_index,
                    "accrual_start": str(r.accrual_start),
                    "accrual_end": str(r.accrual_end),
                    "accrual": f"{r.accrual_start} .. {r.accrual_end}",
                    "payment_date": str(r.payment_date),
                    "actual_days": r.actual_accrual_days,
                    "coupon_rate_pct": f"{(r.coupon_rate * HUNDRED):.4f}",
                    "dcf": f"{r.day_count_fraction:.6f}",
                    "coupon": f"{r.coupon_cf_per_100:.4f}",
                    "principal": f"{r.principal_cf_per_100:.4f}",
                    "total_cf": f"{r.total_cf_per_100:.4f}",
                    "years": f"{r.years_from_settlement:.6f}",
                    "discount_rate_pct": f"{(r.discount_rate * HUNDRED):.4f}",
                    "df": f"{r.discount_factor:.8f}",
                    "pv": f"{r.pv_per_100:.6f}",
                    "ex_coupon": r.is_ex_coupon,
                }
                for r in res.cash_flows
            ],
            "price_yield_curve": curve_points,
        }
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/curves/build")
def api_curves_build(req: CurveBuildRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        meta = None
        if req.instruments:
            raw_insts = req.instruments
            ref_dt = req.reference_date or date(2025, 2, 11)
        else:
            rec = GLOBAL_MARKET_DATA.get_dataset(req.dataset_id or "in_gsec_current")
            raw_insts = rec.instruments
            ref_dt = req.reference_date or rec.reference_date
            meta = {
                "dataset_id": rec.dataset_id,
                "name": rec.name,
                "source": rec.source,
                "timestamp_utc": rec.timestamp_utc,
                "is_demo_data": rec.is_demo_data,
                "validation_status": rec.validation_status,
            }

        curve = _build_curve(raw_insts, ref_dt, req.interpolation)
        assert curve is not None

        # Apply optional parallel & twist scenarios
        if req.parallel_bps != 0.0:
            curve = curve.with_parallel_shift(Decimal(str(req.parallel_bps)) / TEN_THOUSAND)
        if req.short_twist_bps != 0.0 or req.long_twist_bps != 0.0:
            curve = curve.with_steepener_twist(str(req.short_twist_bps), str(req.long_twist_bps))

        ns = fit_nelson_siegel(curve.tenors, curve.zero_rates)
        inst_objs = [
            CurveInstrument(
                tenor_years=Decimal(str(i["tenor_years"])),
                rate=Decimal(str(i["rate"])),
                instrument_type=i.get("instrument_type", "par_bond"),
                frequency=int(i.get("frequency", 2)),
            )
            for i in raw_insts
        ]
        # Compute residuals on unshifted curve
        base_unshifted = _build_curve(raw_insts, ref_dt, req.interpolation)
        assert base_unshifted is not None
        residuals = compute_bootstrap_residuals(base_unshifted, inst_objs)

        grid_tenors = [Decimal("0.25"), Decimal("0.5"), Decimal("1"), Decimal("2"), Decimal("3"), Decimal("5"), Decimal("7"), Decimal("10"), Decimal("15"), Decimal("20"), Decimal("30")]
        curve_grid = []
        for t in grid_tenors:
            z = curve.zero_rate(t)
            p = curve.par_yield(t, frequency=2)
            fwd = curve.period_forward_rate(t, t + Decimal("0.5"))
            inst_f = curve.instantaneous_forward_rate(t)
            df = curve.discount_factor(t)
            ns_z = nelson_siegel_zero_rate(t, ns)
            curve_grid.append({
                "tenor": float(t),
                "zero_pct": float(z * HUNDRED),
                "par_pct": float(p * HUNDRED),
                "forward_6m_pct": float(fwd * HUNDRED),
                "inst_forward_pct": float(inst_f * HUNDRED),
                "ns_zero_pct": float(ns_z * HUNDRED),
                "df": float(df),
            })

        compare_grid = None
        compare_meta = None
        if req.compare_dataset_id:
            crec = GLOBAL_MARKET_DATA.get_dataset(req.compare_dataset_id)
            c_curve = _build_curve(crec.instruments, crec.reference_date, req.interpolation)
            assert c_curve is not None
            compare_meta = {"dataset_id": crec.dataset_id, "name": crec.name, "is_demo_data": crec.is_demo_data}
            compare_grid = [
                {
                    "tenor": float(t),
                    "zero_pct": float(c_curve.zero_rate(t) * HUNDRED),
                    "par_pct": float(c_curve.par_yield(t, frequency=2) * HUNDRED),
                }
                for t in grid_tenors
            ]

        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=len(raw_insts), failed=False)
        return {
            "meta": meta,
            "interpolation": req.interpolation,
            "nelson_siegel": {
                "beta0_pct": f"{(ns.beta0 * HUNDRED):.4f}",
                "beta1_pct": f"{(ns.beta1 * HUNDRED):.4f}",
                "beta2_pct": f"{(ns.beta2 * HUNDRED):.4f}",
                "tau": str(ns.tau),
                "rmse_bps": str(ns.rmse_bps),
            },
            "curve_grid": curve_grid,
            "compare_meta": compare_meta,
            "compare_grid": compare_grid,
            "residuals": residuals,
            "underlying_instruments": raw_insts,
        }
    except (ValueError, KeyError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/market-data")
def api_market_data_list() -> dict[str, Any]:
    return {"datasets": GLOBAL_MARKET_DATA.list_datasets()}


@app.post("/api/market-data/import")
def api_market_data_import(req: MarketDataImportRequest) -> dict[str, Any]:
    try:
        rec = GLOBAL_MARKET_DATA.import_csv_or_json(
            dataset_id=req.dataset_id,
            name=req.name,
            curve_type=req.curve_type,
            reference_date=req.reference_date,
            source=req.source,
            raw_text=req.raw_text,
            fmt=req.fmt,
        )
        return {
            "dataset_id": rec.dataset_id,
            "name": rec.name,
            "validation_status": rec.validation_status,
            "instrument_count": len(rec.instruments),
            "issues": rec.issues,
            "is_demo_data": rec.is_demo_data,
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/scenario")
def api_scenario(req: ScenarioRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ts = parse_term_sheet_dict(req.term_sheet)
        ref_dt = req.curve_reference_date or ts.settlement.settlement_date or ts.settlement.trade_date
        assert ref_dt is not None
        curve = _build_curve(req.curve_instruments, ref_dt)

        y0 = Decimal(str(req.base_ytm))
        notional = Decimal(str(req.notional_crore))
        base_res = price_from_yield(ts, y0, curve=curve)
        risk = compute_risk_metrics(ts, ytm=y0, curve=curve)
        p0 = base_res.dirty_price_exact

        # Named curve scenarios override twist/parallel defaults when selected
        par_bps = req.parallel_bps
        twist_bps = req.twist_2s10s_bps
        if req.scenario_type == "bull_steepener":
            par_bps, twist_bps = -50.0, 60.0
        elif req.scenario_type == "bear_steepener":
            par_bps, twist_bps = 50.0, 60.0
        elif req.scenario_type == "bull_flattener":
            par_bps, twist_bps = -50.0, -60.0
        elif req.scenario_type == "bear_flattener":
            par_bps, twist_bps = 50.0, -60.0

        total_shock_bps = Decimal(str(par_bps)) + Decimal(str(req.spread_shock_bps))
        if twist_bps != 0.0:
            twist_eff = Decimal(str(twist_bps)) * ((risk.macaulay_duration - Decimal("5")) / Decimal("8"))
            total_shock_bps += twist_eff

        dy = total_shock_bps / TEN_THOUSAND
        stressed_res = price_from_yield(ts, y0 + dy, curve=curve)
        p1 = stressed_res.dirty_price_exact

        exact_pnl = (p1 - p0) * notional / HUNDRED
        dur_pnl = (-risk.modified_duration * dy * p0) * notional / HUNDRED
        dur_conv_pnl = ((-risk.modified_duration * dy + Decimal("0.5") * risk.convexity * dy * dy) * p0) * notional / HUNDRED
        convexity_gain = exact_pnl - dur_pnl

        # Standard 7-shock scenario table
        shock_table = []
        for sbps in (-200, -100, -50, 25, 50, 100, 200):
            s_dy = Decimal(sbps) / TEN_THOUSAND
            try:
                ps = price_from_yield(ts, y0 + s_dy, curve=curve).dirty_price_exact
            except ValueError:
                continue
            abs_pnl = (ps - p0) * notional / HUNDRED
            pct_pnl = ((ps - p0) / p0) * HUNDRED
            d_approx = (-risk.modified_duration * s_dy * p0) * notional / HUNDRED
            dc_approx = ((-risk.modified_duration * s_dy + Decimal("0.5") * risk.convexity * s_dy * s_dy) * p0) * notional / HUNDRED
            shock_table.append({
                "shock_bps": sbps,
                "original_price": f"{p0:.4f}",
                "repriced_value": f"{ps:.4f}",
                "abs_pnl_cr": f"{abs_pnl:.4f}",
                "pct_pnl": f"{pct_pnl:.3f}",
                "dur_approx_pnl": f"{d_approx:.4f}",
                "dur_conv_approx_pnl": f"{dc_approx:.4f}",
                "approx_error_cr": f"{(abs_pnl - dc_approx):.4f}",
            })

        # 2D Stress-testing heatmap: Yield shock x Credit spread shock
        heatmap = []
        for y_sh in (-150, -75, 0, 75, 150):
            row_cells = []
            for sp_sh in (-50, 0, 50, 100):
                comb_dy = Decimal(y_sh + sp_sh) / TEN_THOUSAND
                try:
                    p_cell = price_from_yield(ts, y0 + comb_dy, curve=curve).dirty_price_exact
                    cell_pnl = (p_cell - p0) * notional / HUNDRED
                except ValueError:
                    cell_pnl = ZERO
                row_cells.append({"spread_bps": sp_sh, "pnl_cr": round(float(cell_pnl), 3)})
            heatmap.append({"yield_bps": y_sh, "cells": row_cells})

        payoff_curve = []
        for bps in range(-250, 251, 25):
            dy_s = Decimal(bps) / TEN_THOUSAND
            try:
                ps = price_from_yield(ts, y0 + dy_s, curve=curve).dirty_price_exact
                pnl_ex = (ps - p0) * notional / HUNDRED
                pnl_lin = (-risk.modified_duration * dy_s * p0) * notional / HUNDRED
                payoff_curve.append({
                    "shock_bps": bps,
                    "exact_pnl_cr": float(pnl_ex),
                    "linear_pnl_cr": float(pnl_lin),
                })
            except ValueError:
                continue

        oas_vol_note = None
        if curve is not None and (ts.embedded_options.call_schedule or ts.embedded_options.put_schedule):
            oas_v = compute_oas(ts, base_res.clean_price_exact, curve, volatility_bps=str(req.volatility_bps), is_clean=True)
            oas_vol_note = {
                "volatility_bps": req.volatility_bps,
                "oas_bps": f"{oas_v.oas_bps:.2f}",
                "option_value_per_100": f"{oas_v.option_value_per_100:.4f}",
            }

        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1 + len(shock_table), failed=False)
        return {
            "base_dirty_price": f"{p0:.4f}",
            "stressed_dirty_price": f"{p1:.4f}",
            "stressed_clean_price": f"{stressed_res.clean_price_rounded}",
            "effective_shock_bps": f"{total_shock_bps:.2f}",
            "exact_pnl_crore": f"{exact_pnl:.4f}",
            "pct_pnl": f"{(((p1 - p0) / p0) * HUNDRED):.3f}",
            "duration_pnl_crore": f"{dur_pnl:.4f}",
            "dur_conv_pnl_crore": f"{dur_conv_pnl:.4f}",
            "convexity_gain_crore": f"{convexity_gain:.4f}",
            "shock_table": shock_table,
            "heatmap": heatmap,
            "payoff_curve": payoff_curve,
            "oas_vol_impact": oas_vol_note,
        }
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/demand")
def api_demand(req: DemandRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ts = parse_term_sheet_dict(req.term_sheet)
        ref_dt = req.curve_reference_date or ts.settlement.settlement_date or ts.settlement.trade_date
        assert ref_dt is not None
        yield_curve = _build_curve(req.curve_instruments, ref_dt)

        if req.model_type == "constant_elasticity":
            model = ConstantElasticityModel(
                base_demand_crore=req.base_demand_crore,
                reference_price_pct=req.reference_price_pct,
                elasticity_epsilon=req.elasticity_epsilon,
                liquidity_factor=req.liquidity_factor,
                stress_factor=req.stress_factor,
            )
            ev = model.evaluate(req.current_price_pct, target_crore=req.target_crore)
            p_ref = float(model.p0)
            curve_pts = []
            for k in range(-15, 16):
                px = Decimal(f"{max(50.0, p_ref + k * 0.4):.4f}")
                pt = model.evaluate(px)
                curve_pts.append({
                    "price_pct": float(px),
                    "yield_pct": float(yield_from_price(ts, px, is_clean=True, curve=yield_curve).ytm_exact * HUNDRED),
                    "demand_crore": float(pt.modeled_demand_crore),
                    "elasticity": -float(model.epsilon),
                    "regime": pt.regime,
                    "proceeds_crore": float(pt.expected_proceeds_crore),
                })

            comp_rows = []
            for c_ev in model.compare_elasticities(req.current_price_pct, ["0.6", "1.0", req.elasticity_epsilon, "4.0", "8.0"], target_crore=req.target_crore):
                comp_rows.append({
                    "epsilon": str(c_ev.elasticity_epsilon),
                    "regime": c_ev.regime,
                    "modeled_demand_cr": f"{c_ev.modeled_demand_crore:.2f}",
                    "proceeds_cr": f"{c_ev.expected_proceeds_crore:.2f}",
                    "revenue_impact_cr": f"{c_ev.revenue_impact_crore:.2f}",
                    "clearing_price": f"{c_ev.market_clearing_price_pct:.4f}" if c_ev.market_clearing_price_pct else "N/A",
                })

            GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False)
            return {
                "model_type": "constant_elasticity",
                "is_modeled_estimate": True,
                "data_source_note": "Modeled parametric estimate Q(P) = Q0*(P/P0)^(-epsilon)*L*S (not observed market bids)",
                "target_crore": req.target_crore,
                "current_price_pct": str(ev.price_pct),
                "modeled_demand_crore": f"{ev.modeled_demand_crore:.2f}",
                "expected_proceeds_crore": f"{ev.expected_proceeds_crore:.2f}",
                "revenue_impact_crore": f"{ev.revenue_impact_crore:.2f}",
                "dq_dp": f"{ev.dq_dp:.4f}",
                "elasticity_epsilon": str(ev.elasticity_epsilon),
                "regime": ev.regime,
                "market_clearing_price": f"{ev.market_clearing_price_pct:.4f}" if ev.market_clearing_price_pct else None,
                "scenario_comparison": comp_rows,
                "demand_curve_points": curve_pts,
                "observed_points": [],
            }

        # Default: Discrete EBP Order-Book Clearing + Smooth Logistic Book-Building Calibration
        bids = build_order_book(ts, req.bids, curve=yield_curve)
        dcurve = calibrate_demand_curve(bids)
        res = clear_issue(
            ts,
            bids,
            req.target_crore,
            issue_price_pct=req.issue_price_pct,
            yield_curve=yield_curve,
        )

        p_min = float(min(p for p, _ in dcurve.observed_points)) - 0.8
        p_max = float(max(p for p, _ in dcurve.observed_points)) + 0.8
        step = (p_max - p_min) / 28.0
        curve_pts = []
        for k in range(29):
            px = Decimal(f"{(p_min + k * step):.4f}")
            ev = dcurve.evaluate(ts, px, curve=yield_curve)
            curve_pts.append({
                "price_pct": float(px),
                "yield_pct": float(ev.implied_yield * HUNDRED),
                "demand_crore": float(ev.demand_crore),
                "elasticity": float(ev.price_elasticity),
                "regime": ev.regime,
                "proceeds_crore": float(ev.issue_proceeds_crore),
            })

        obs_pts = [{"price_pct": float(p), "demand_crore": float(q)} for p, q in dcurve.observed_points]
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=len(bids), failed=False)
        return {
            "model_type": "ebp_logistic",
            "is_modeled_estimate": False,
            "data_source_note": "Observed cumulative EBP order-book bids paired with fitted smooth logistic elasticity curve",
            "target_crore": str(res.target_crore),
            "issue_price_pct": req.issue_price_pct,
            "is_fully_subscribed": res.is_fully_subscribed,
            "total_book_crore": str(res.total_book_crore),
            "oversubscription_ratio": f"{res.oversubscription_ratio:.2f}",
            "discrete_clearing_price": f"{res.discrete_clearing_price_pct:.4f}" if res.discrete_clearing_price_pct else None,
            "discrete_clearing_yield_pct": f"{(res.discrete_clearing_yield * 100):.4f}" if res.discrete_clearing_yield else None,
            "smooth_clearing_price": f"{res.smooth_clearing_price_pct:.4f}" if res.smooth_clearing_price_pct else None,
            "smooth_clearing_yield_pct": f"{(res.smooth_clearing_yield * 100):.4f}" if res.smooth_clearing_yield else None,
            "recommended_coupon_pct": f"{(res.recommended_coupon_at_par * 100):.4f}" if res.recommended_coupon_at_par else None,
            "recommended_coupon_bps": str(res.recommended_coupon_bps_at_par) if res.recommended_coupon_bps_at_par else None,
            "revenue_max_price": f"{res.revenue_max_price_pct:.4f}",
            "revenue_max_yield_pct": f"{(res.revenue_max_yield * 100):.4f}",
            "revenue_max_proceeds_crore": f"{res.revenue_max_proceeds_crore:.2f}",
            "elasticity_at_clearing": f"{res.elasticity_at_clearing:.4f}" if res.elasticity_at_clearing else None,
            "regime_at_clearing": res.regime_at_clearing,
            "fit_r_squared": str(dcurve.r_squared),
            "fit_rmse_crore": str(dcurve.rmse_crore),
            "observed_points": obs_pts,
            "demand_curve_points": curve_pts,
        }
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/portfolio")
def api_portfolio(req: PortfolioRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        if not req.items:
            raise ValueError("Portfolio items cannot be empty")
        first_ts = parse_term_sheet_dict(req.items[0]["term_sheet"])
        ref_dt = req.curve_reference_date or first_ts.settlement.settlement_date or first_ts.settlement.trade_date
        assert ref_dt is not None
        curve = _build_curve(req.curve_instruments, ref_dt)
        positions = [
            PortfolioPosition(
                label=str(item.get("label") or item["term_sheet"].get("instrument_id", "BOND")),
                term_sheet=parse_term_sheet_dict(item["term_sheet"]),
                ytm=Decimal(str(item["ytm"])),
                weight_crore=Decimal(str(item.get("weight_crore", "100"))),
                sector=str(item.get("sector") or item["term_sheet"].get("sector") or "Corporate"),
                credit_rating=str(item.get("credit_rating") or item["term_sheet"].get("credit_rating") or "AAA"),
            )
            for item in req.items
        ]
        res = analyze_portfolio(positions, curve=curve)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=len(positions), failed=False)
        return res
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/portfolio/import-csv")
def api_portfolio_import_csv(req: PortfolioCsvRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        positions = parse_portfolio_csv(req.csv_text)
        ref_dt = req.curve_reference_date or positions[0].term_sheet.settlement.settlement_date or positions[0].term_sheet.settlement.trade_date
        assert ref_dt is not None
        curve = _build_curve(req.curve_instruments, ref_dt)
        res = analyze_portfolio(positions, curve=curve)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=len(positions), failed=False)
        return res
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/benchmarks/start")
def api_benchmarks_start(req: BenchmarkStartRequest) -> dict[str, Any]:
    job = GLOBAL_BENCHMARK_MANAGER.start_job(
        n_instruments=req.n_instruments,
        workload=req.workload,
        repeats=req.repeats,
        warmup=req.warmup,
        concurrency=req.concurrency,
    )
    return {"job_id": job.job_id, "status": job.status, "progress_pct": job.progress_pct}


@app.get("/api/benchmarks/history")
def api_benchmarks_history() -> dict[str, Any]:
    return {"history": GLOBAL_BENCHMARK_MANAGER.list_history()}


@app.get("/api/benchmarks/{job_id}")
def api_benchmarks_status(job_id: str) -> dict[str, Any]:
    try:
        return GLOBAL_BENCHMARK_MANAGER.get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/benchmark")
def api_benchmark_sync() -> dict[str, Any]:
    """Quick synchronous benchmark endpoint preserved for compatibility."""
    import time as _t
    job = GLOBAL_BENCHMARK_MANAGER.start_job(n_instruments=50_000, workload="standard", repeats=2, warmup=True)
    for _ in range(120):
        st = GLOBAL_BENCHMARK_MANAGER.get_job(job.job_id)
        if st["status"] in ("COMPLETED", "FAILED"):
            break
        _t.sleep(0.05)
    if st["status"] != "COMPLETED" or not st["result"]:
        raise HTTPException(status_code=500, detail=st.get("error") or "Benchmark failed")
    r = st["result"]
    return {
        "single_p50_us": r["single_p50_us"],
        "single_p95_us": r["single_p95_us"],
        "single_p99_us": r["single_p99_us"],
        "naive_bonds_per_min": round(r["naive_throughput_per_sec"] * 60),
        "batch_n_bonds": r["instruments_processed"],
        "batch_price_elapsed_ms": round(r["total_execution_s"] * 1000, 2),
        "batch_price_bonds_per_min": r["throughput_per_min"],
        "batch_ytm_elapsed_ms": round(r["ytm_execution_s"] * 1000, 2),
        "batch_ytm_bonds_per_min": round(r["ytm_throughput_per_sec"] * 60),
        "speedup_vs_naive": r["speedup_vs_naive"],
        "mean_ns_per_bond": round(r["effective_us_per_bond"] * 1000, 1),
    }


@app.post("/api/validation/run")
def api_validation_run() -> dict[str, Any]:
    invariants = run_invariant_suite()
    adversarial = run_adversarial_suite()
    parity = run_numerical_parity_suite()
    all_inv_ok = all(c["passed"] for c in invariants)
    all_adv_ok = all(c["passed"] for c in adversarial)
    GLOBAL_OBSERVATORY.record_validation(
        invariants_passed=all_inv_ok and all_adv_ok,
        parity_pct=parity["parity_pct"],
    )
    return {
        "invariants": invariants,
        "invariants_passed": sum(1 for c in invariants if c["passed"]),
        "invariants_total": len(invariants),
        "adversarial": adversarial,
        "adversarial_passed": sum(1 for c in adversarial if c["passed"]),
        "adversarial_total": len(adversarial),
        "parity": parity,
    }


@app.get("/api/observatory")
def api_observatory() -> dict[str, Any]:
    return GLOBAL_OBSERVATORY.snapshot()


@app.get("/api/audit/history")
def api_audit_history(limit: int = 30) -> dict[str, Any]:
    return {"records": GLOBAL_AUDIT_STORE.list_records(limit=limit)}


@app.post("/api/audit/replay/{audit_id}")
def api_audit_replay(audit_id: str) -> dict[str, Any]:
    try:
        rec = GLOBAL_AUDIT_STORE.get_record(audit_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    req = PriceRequest.model_validate(rec.input_snapshot)
    replayed = api_price(req)
    return {
        "original_audit_id": audit_id,
        "original_hash": rec.determinism_hash,
        "replayed_hash": replayed["determinism_hash"],
        "bit_identical": rec.determinism_hash == replayed["determinism_hash"],
        "valuation": replayed,
    }


@app.post("/api/reports/export")
def api_reports_export(req: ReportExportRequest) -> Response:
    fmt = req.format.lower().strip()
    if fmt == "csv":
        csv_data = dicts_to_csv(req.rows) if req.rows else "\n".join(req.summary_lines)
        return Response(
            content=csv_data,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="yubi_{req.report_type}_report.csv"'},
        )
    if fmt == "pdf":
        lines = list(req.summary_lines)
        for row in req.rows[:60]:
            lines.append(" | ".join(f"{k}: {v}" for k, v in list(row.items())[:6]))
        pdf_bytes = generate_pdf_report(req.title, lines)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="yubi_{req.report_type}_report.pdf"'},
        )
    raise HTTPException(status_code=400, detail="Unsupported format; expected 'csv' or 'pdf'")


# ---------------------------------------------------------------------------
# Advanced Quant & Challenge Modules
# ---------------------------------------------------------------------------


class XRayRequest(BaseModel):
    term_sheet: dict[str, Any]
    ytm: Optional[str] = None
    clean_price: Optional[str] = None
    dirty_price: Optional[str] = None
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None
    curve_interpolation: str = "log_linear_df"


class RedTeamRequest(BaseModel):
    category: Optional[str] = "ALL"
    attack_id: Optional[str] = None
    seed: int = 42
    custom_count: int = 6


class RaceStartRequest(BaseModel):
    n_instruments: int = 10_000
    workload: str = "standard"
    repeats: int = 2


class ReverseSolveRequest(BaseModel):
    term_sheet: dict[str, Any]
    mode: str = "price_to_ytm"
    method: str = "brent"
    target_value: str
    auxiliary_value: Optional[str] = None
    initial_guess: str = "0.075"
    tolerance: str = "1E-8"
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None
    curve_interpolation: str = "log_linear_df"


class TimeMachineCompareRequest(BaseModel):
    snapshot_a: str
    snapshot_b: str


class TimeMachineReplayRequest(BaseModel):
    snapshot_id: str
    mode: str = "current"


@app.post("/api/xray")
def api_xray(req: XRayRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ts = parse_term_sheet_dict(req.term_sheet)
        ref_dt = req.curve_reference_date or ts.settlement.settlement_date or ts.settlement.trade_date
        curve = _build_curve(req.curve_instruments, ref_dt, req.curve_interpolation) if ref_dt else None
        out = build_bond_xray(
            req.term_sheet,
            ytm=req.ytm,
            clean_price=req.clean_price,
            dirty_price=req.dirty_price,
            curve=curve,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False)
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/red-team/attacks")
def api_red_team_attacks() -> dict[str, Any]:
    return {"attacks": list_attacks()}


@app.post("/api/red-team/run")
def api_red_team_run(req: RedTeamRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        report = run_red_team_suite(
            category=req.category,
            attack_id=req.attack_id,
            seed=req.seed,
            custom_count=req.custom_count,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=report["total_executed"], failed=False)
        return report
    except (ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/race/start")
def api_race_start(req: RaceStartRequest) -> dict[str, Any]:
    job = GLOBAL_RACE_MANAGER.start_race(
        n_instruments=req.n_instruments,
        workload=req.workload,
        repeats=req.repeats,
    )
    return {
        "race_id": job.race_id,
        "status": job.status,
        "progress_pct": job.progress_pct,
        "stage_label": job.stage_label,
    }


@app.get("/api/race/history")
def api_race_history() -> dict[str, Any]:
    return {"history": GLOBAL_RACE_MANAGER.list_history()}


@app.get("/api/race/{race_id}")
def api_race_status(race_id: str) -> dict[str, Any]:
    try:
        return GLOBAL_RACE_MANAGER.get_race(race_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/reverse-solve")
def api_reverse_solve(req: ReverseSolveRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ts = parse_term_sheet_dict(req.term_sheet)
        ref_dt = req.curve_reference_date or ts.settlement.settlement_date or ts.settlement.trade_date
        curve = _build_curve(req.curve_instruments, ref_dt, req.curve_interpolation) if ref_dt else None
        out = solve_reverse(
            req.term_sheet,
            mode=req.mode,
            method=req.method,
            target_value=req.target_value,
            auxiliary_value=req.auxiliary_value,
            initial_guess=req.initial_guess,
            tolerance=req.tolerance,
            curve=curve,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False)
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        inst_id = str(req.term_sheet.get("instrument_id", "UNKNOWN")) if isinstance(req.term_sheet, dict) else "UNKNOWN"
        GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=inst_id,
            calculation_stage="BOND_PRICING_ENGINE",
            input_snapshot=req.model_dump(mode="json"),
            error=exc,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=True,
            category="error",
            event=f"Pricing failure on {inst_id}: {str(exc)[:80]}",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/time-machine/snapshots")
def api_time_machine_snapshots() -> dict[str, Any]:
    return {"snapshots": GLOBAL_TIME_MACHINE.list_snapshots()}


@app.post("/api/time-machine/compare")
def api_time_machine_compare(req: TimeMachineCompareRequest) -> dict[str, Any]:
    try:
        return GLOBAL_TIME_MACHINE.compare_snapshots(req.snapshot_a, req.snapshot_b)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/time-machine/replay")
def api_time_machine_replay(req: TimeMachineReplayRequest) -> dict[str, Any]:
    try:
        return GLOBAL_TIME_MACHINE.replay_snapshot(req.snapshot_id, mode=req.mode)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/challenges")
def api_challenges_list() -> dict[str, Any]:
    return {"challenges": list_challenges()}


@app.post("/api/challenges/{challenge_id}/run")
def api_challenges_run(challenge_id: str) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        res = run_challenge(challenge_id)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False)
        return res
    except ValueError as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Institutional Modules (Command Center, Conventions, Autopsy, Drift, Twin, Regimes, Compare, OMS, Attribution)
# ---------------------------------------------------------------------------


class ConventionImpactRequest(BaseModel):
    term_sheet: dict[str, Any]
    ytm: str = "0.0715"
    variants: Optional[list[dict[str, Any]]] = None


class DigitalTwinRequest(BaseModel):
    term_sheet: dict[str, Any]
    valuation_date: Optional[str] = None
    assumed_ytm: str = "0.0715"
    spread_shock_bps: float = 0.0


class RegimeSimulateRequest(BaseModel):
    term_sheet: dict[str, Any]
    base_ytm: str = "0.0715"
    regime_id: str = "normal"
    rate_shock_bps: Optional[float] = None
    credit_spread_bps: Optional[float] = None
    liquidity_factor: Optional[float] = None
    volatility_bps: Optional[float] = None
    demand_stress_factor: Optional[float] = None
    portfolio_items: Optional[list[dict[str, Any]]] = None


class BondCompareRequest(BaseModel):
    items: list[dict[str, Any]]
    weights: Optional[dict[str, float]] = None
    stress_bps: float = 100.0
    curve_instruments: Optional[list[dict[str, Any]]] = None
    curve_reference_date: Optional[date] = None
    curve_interpolation: str = "log_linear_df"


class TradeOrderRequest(BaseModel):
    idempotency_key: str
    side: str = "BUY"
    term_sheet: dict[str, Any]
    quantity_crore: str = "50"
    limit_price: str = "100.18"
    target_ytm: str = "0.0715"
    max_dv01_lakhs: str = "25.0"
    max_exposure_crore: str = "500.0"
    simulated_market_price: Optional[str] = None
    market_data_age_minutes: float = 1.0


class AttributionRequest(BaseModel):
    term_sheet: dict[str, Any]
    settlement_t0: str
    ytm_t0: str
    settlement_t1: str
    ytm_t1: str
    benchmark_shift_bps: float = 0.0
    rolldown_bps: float = 0.0


class AutopsyTriggerRequest(BaseModel):
    scenario: str = "invalid_maturity"


@app.get("/api/command-center")
def api_command_center() -> dict[str, Any]:
    obs = GLOBAL_OBSERVATORY.snapshot()
    return {
        "observatory": obs,
        "recent_audits": GLOBAL_AUDIT_STORE.list_records(limit=8),
        "recent_failures": GLOBAL_AUTOPSY_STORE.list_failures(limit=6),
        "market_datasets": GLOBAL_MARKET_DATA.list_datasets(),
        "benchmark_history": GLOBAL_BENCHMARK_MANAGER.list_history()[:5],
        "race_history": GLOBAL_RACE_MANAGER.list_history()[:5],
        "recent_orders": GLOBAL_ORDER_OMS.list_orders(limit=5),
    }


@app.post("/api/conventions/analyze")
def api_conventions_analyze(req: ConventionImpactRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = analyze_convention_impact(req.term_sheet, ytm=req.ytm, variants=req.variants)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1 + len(out["comparisons"]), failed=False, category="conventions", event=f"Convention Impact analyzed for {out['instrument_id']}")
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/autopsy/failures")
def api_autopsy_list(limit: int = 40) -> dict[str, Any]:
    return {"failures": GLOBAL_AUTOPSY_STORE.list_failures(limit=limit)}


@app.post("/api/autopsy/trigger-diagnostic")
def api_autopsy_trigger(req: AutopsyTriggerRequest) -> dict[str, Any]:
    """Deliberately run a selected adversarial failure case through the live pricer to demonstrate Autopsy capture."""
    base_ts = {
        "instrument_id": "AUTOPSY-DIAG-01",
        "face_value": "1000.00",
        "issue_date": "2024-01-15",
        "maturity_date": "2034-01-15",
        "settlement": {"settlement_date": "2025-02-11"},
        "coupon": {"type": "fixed", "rate": "0.075", "frequency": "semi_annual", "day_count": "ACT/365F"},
    }
    scen = req.scenario
    bad_ts = dict(base_ts)
    ytm_val = "0.075"
    stage = "TERM_SHEET_VALIDATION"
    inv = "Invalid Dates Rejected"
    if scen == "invalid_maturity":
        bad_ts["maturity_date"] = "2020-01-01"
    elif scen == "incomplete_amort":
        bad_ts["redemption"] = {"type": "amortising", "amortisation_schedule": [{"date": "2026-01-15", "principal_pct": "30"}]}
        stage = "SCHEDULE_VALIDATION"
        inv = "Amortization Principal Sum == 100%"
    elif scen == "negative_face":
        bad_ts["face_value"] = "-500"
        inv = "Positive Face Value Required"
    try:
        ts = parse_term_sheet_dict(bad_ts)
        price_from_yield(ts, ytm_val)
    except Exception as exc:
        rec = GLOBAL_AUTOPSY_STORE.capture_failure(
            instrument_id=bad_ts["instrument_id"],
            calculation_stage=stage,
            input_snapshot={"term_sheet": bad_ts, "ytm": ytm_val},
            error=exc,
            failed_invariant=inv,
        )
        return {"captured": True, "failure_id": rec.failure_id, "failures": GLOBAL_AUTOPSY_STORE.list_failures(limit=20)}
    return {"captured": False, "failures": GLOBAL_AUTOPSY_STORE.list_failures(limit=20)}


@app.post("/api/autopsy/{failure_id}/replay")
def api_autopsy_replay(failure_id: str) -> dict[str, Any]:
    try:
        return GLOBAL_AUTOPSY_STORE.replay_failure(failure_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/autopsy/{failure_id}/compare")
def api_autopsy_compare(failure_id: str) -> dict[str, Any]:
    try:
        return GLOBAL_AUTOPSY_STORE.compare_engines_on_failure(failure_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/drift/run")
def api_drift_run(tolerance: str = "1E-6") -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = run_drift_observatory(tolerance=tolerance)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=out["instruments_checked"], failed=False, category="drift_audit")
        return out
    except (ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/digital-twin")
def api_digital_twin(req: DigitalTwinRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = build_bond_digital_twin(
            req.term_sheet,
            valuation_date=req.valuation_date,
            assumed_ytm=req.assumed_ytm,
            spread_shock_bps=req.spread_shock_bps,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False, category="digital_twin")
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/regimes")
def api_regimes_list() -> dict[str, Any]:
    return {"regimes": list_regimes()}


@app.post("/api/regimes/simulate")
def api_regimes_simulate(req: RegimeSimulateRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = simulate_market_regime(
            req.term_sheet,
            base_ytm=req.base_ytm,
            regime_id=req.regime_id,
            rate_shock_bps=req.rate_shock_bps,
            credit_spread_bps=req.credit_spread_bps,
            liquidity_factor=req.liquidity_factor,
            volatility_bps=req.volatility_bps,
            demand_stress_factor=req.demand_stress_factor,
            portfolio_items=req.portfolio_items,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False, category="regime_sim", event=f"Simulated regime '{out['regime_name']}'")
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/compare")
def api_compare(req: BondCompareRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        ref_dt = req.curve_reference_date or date(2025, 2, 11)
        curve = _build_curve(req.curve_instruments, ref_dt, req.curve_interpolation) if req.curve_instruments else None
        out = compare_instruments(req.items, weights=req.weights, stress_bps=req.stress_bps, curve=curve)
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=len(out["instruments"]), failed=False, category="comparison")
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/orders")
def api_orders_list(limit: int = 40) -> dict[str, Any]:
    return {"orders": GLOBAL_ORDER_OMS.list_orders(limit=limit)}


@app.post("/api/orders/submit")
def api_orders_submit(req: TradeOrderRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = GLOBAL_ORDER_OMS.submit_order(
            idempotency_key=req.idempotency_key,
            side=req.side,
            term_sheet_dict=req.term_sheet,
            quantity_crore=req.quantity_crore,
            limit_price=req.limit_price,
            target_ytm=req.target_ytm,
            max_dv01_lakhs=req.max_dv01_lakhs,
            max_exposure_crore=req.max_exposure_crore,
            simulated_market_price=req.simulated_market_price,
            market_data_age_minutes=req.market_data_age_minutes,
        )
        GLOBAL_OBSERVATORY.end_request(
            t0_ns,
            instruments=1,
            failed=False,
            category="trade_ticket",
            event=f"Simulated Order {out['order_id']} ({out['side']} {out['instrument_id']}) -> {out['status']}",
        )
        return out
    except (ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/attribution")
def api_attribution(req: AttributionRequest) -> dict[str, Any]:
    t0_ns = GLOBAL_OBSERVATORY.begin_request()
    try:
        out = attribute_price_movement(
            req.term_sheet,
            settlement_t0=req.settlement_t0,
            ytm_t0=req.ytm_t0,
            settlement_t1=req.settlement_t1,
            ytm_t1=req.ytm_t1,
            benchmark_shift_bps=req.benchmark_shift_bps,
            rolldown_bps=req.rolldown_bps,
        )
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=False, category="attribution")
        return out
    except (TermSheetValidationError, ValueError, TypeError) as exc:
        GLOBAL_OBSERVATORY.end_request(t0_ns, instruments=1, failed=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

"""MODULE 10: MARKET REGIME INTELLIGENCE.

Simulates 8 configurable macro/market regimes using explicit rate shocks,
credit-spread shifts, liquidity/demand multipliers, and volatility assumptions,
pricing bonds, OAS/option-adjusted duration, primary demand, and portfolio P&L.
Explicitly tagged as simulated scenario analysis (not live predictions).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from demand import ConstantElasticityModel
from portfolio import PortfolioPosition, analyze_portfolio
from pricing import price_from_yield
from risk import compute_risk_metrics
from rounding import HUNDRED, TEN_THOUSAND
from schema import parse_term_sheet_dict

REGIME_PRESETS: dict[str, dict[str, Any]] = {
    "normal": {
        "name": "Normal Market",
        "rate_shock_bps": 0.0,
        "credit_spread_bps": 0.0,
        "liquidity_factor": 1.00,
        "volatility_bps": 75.0,
        "demand_stress_factor": 1.00,
        "description": "Balanced liquidity, neutral term premium, and stable bid-to-cover demand.",
    },
    "high_rate": {
        "name": "High-Interest-Rate Regime",
        "rate_shock_bps": 175.0,
        "credit_spread_bps": 25.0,
        "liquidity_factor": 0.92,
        "volatility_bps": 95.0,
        "demand_stress_factor": 0.96,
        "description": "Tightening cycle with +175 bps sovereign curve lift and modest spread widening.",
    },
    "falling_rate": {
        "name": "Falling-Rate Environment",
        "rate_shock_bps": -150.0,
        "credit_spread_bps": -15.0,
        "liquidity_factor": 1.08,
        "volatility_bps": 70.0,
        "demand_stress_factor": 1.12,
        "description": "Accommodative easing cycle compressing yields and boosting primary auction appetite.",
    },
    "high_volatility": {
        "name": "High-Volatility Market",
        "rate_shock_bps": 65.0,
        "credit_spread_bps": 60.0,
        "liquidity_factor": 0.82,
        "volatility_bps": 180.0,
        "demand_stress_factor": 0.88,
        "description": "Elevated rate dispersion (180 bps vol) increasing option costs and dealer balance-sheet haircuts.",
    },
    "liquidity_stressed": {
        "name": "Liquidity-Stressed Market",
        "rate_shock_bps": 90.0,
        "credit_spread_bps": 110.0,
        "liquidity_factor": 0.65,
        "volatility_bps": 145.0,
        "demand_stress_factor": 0.72,
        "description": "Acute bid-ask widening and 35% liquidity contraction dampening demand across tenors.",
    },
    "credit_widening": {
        "name": "Credit-Spread Widening",
        "rate_shock_bps": 15.0,
        "credit_spread_bps": 165.0,
        "liquidity_factor": 0.85,
        "volatility_bps": 120.0,
        "demand_stress_factor": 0.84,
        "description": "Flight-to-quality repricing corporate credit spreads by +165 bps.",
    },
    "recession": {
        "name": "Recession-Style Scenario",
        "rate_shock_bps": -125.0,
        "credit_spread_bps": 210.0,
        "liquidity_factor": 0.75,
        "volatility_bps": 155.0,
        "demand_stress_factor": 0.80,
        "description": "Policy rate cuts (-125 bps) offset by severe corporate spread widening (+210 bps).",
    },
    "inflation_shock": {
        "name": "Inflation Shock",
        "rate_shock_bps": 240.0,
        "credit_spread_bps": 85.0,
        "liquidity_factor": 0.78,
        "volatility_bps": 165.0,
        "demand_stress_factor": 0.76,
        "description": "Persistent CPI surprise driving sharp +240 bps rate repricing and duration selloff.",
    },
}


def list_regimes() -> list[dict[str, Any]]:
    return [{"regime_id": k, **v} for k, v in REGIME_PRESETS.items()]


def simulate_market_regime(
    term_sheet_dict: dict[str, Any],
    *,
    base_ytm: str = "0.0715",
    regime_id: str = "normal",
    rate_shock_bps: float | None = None,
    credit_spread_bps: float | None = None,
    liquidity_factor: float | None = None,
    volatility_bps: float | None = None,
    demand_stress_factor: float | None = None,
    portfolio_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run deterministic bond, elasticity demand, and portfolio simulation under selected regime."""
    if regime_id not in REGIME_PRESETS:
        raise ValueError(f"Unknown regime_id '{regime_id}'")
    preset = REGIME_PRESETS[regime_id]

    r_bps = preset["rate_shock_bps"] if rate_shock_bps is None else rate_shock_bps
    c_bps = preset["credit_spread_bps"] if credit_spread_bps is None else credit_spread_bps
    liq = preset["liquidity_factor"] if liquidity_factor is None else liquidity_factor
    vol = preset["volatility_bps"] if volatility_bps is None else volatility_bps
    dstress = preset["demand_stress_factor"] if demand_stress_factor is None else demand_stress_factor

    ts = parse_term_sheet_dict(term_sheet_dict)
    base_y = Decimal(base_ytm)
    # Apply sovereign rate shock; add credit spread only for non-sovereign issuers unless explicitly widened
    eff_spread = Decimal(str(c_bps)) if ts.issuer_type != "sovereign" or credit_spread_bps is not None else Decimal("0")
    shocked_y = base_y + (Decimal(str(r_bps)) + eff_spread) / TEN_THOUSAND

    b_res = price_from_yield(ts, base_y)
    b_risk = compute_risk_metrics(ts, ytm=base_y)
    s_res = price_from_yield(ts, shocked_y)
    s_risk = compute_risk_metrics(ts, ytm=shocked_y)

    # Modeled demand under ConstantElasticityModel using regime clean price
    ce_base = ConstantElasticityModel(Decimal("500"), Decimal("100"), Decimal("2.5"))
    b_dem = ce_base.demand_at(b_res.clean_price_exact)
    ce_scen = ConstantElasticityModel(
        Decimal("500"),
        Decimal("100"),
        Decimal("2.5"),
        liquidity_factor=Decimal(str(liq)),
        stress_factor=Decimal(str(dstress)),
    )
    s_dem = ce_scen.demand_at(s_res.clean_price_exact)

    # Optional portfolio P&L evaluation
    port_pnl_cr = None
    if portfolio_items:
        base_pos = [PortfolioPosition(item["label"], parse_term_sheet_dict(item["term_sheet"]), Decimal(str(item["ytm"])), Decimal(str(item["notional_crore"]))) for item in portfolio_items]
        scen_pos = [
            PortfolioPosition(
                item["label"],
                p.term_sheet,
                p.ytm + (Decimal(str(r_bps)) + (Decimal(str(c_bps)) if p.term_sheet.issuer_type != "sovereign" else Decimal("0"))) / TEN_THOUSAND,
                p.notional_crore,
            )
            for item, p in zip(portfolio_items, base_pos)
        ]
        pa_base = analyze_portfolio(base_pos)
        pa_scen = analyze_portfolio(scen_pos)
        port_pnl_cr = float(Decimal(pa_scen.total_mv_crore) - Decimal(pa_base.total_mv_crore))

    px_diff = s_res.clean_price_exact - b_res.clean_price_exact
    return {
        "is_simulated_regime": True,
        "disclaimer": "Simulated macro stress scenario using explicit shocks and power-law demand model; not a live market prediction.",
        "regime_id": regime_id,
        "regime_name": preset["name"],
        "assumptions": {
            "rate_shock_bps": r_bps,
            "credit_spread_bps": c_bps,
            "liquidity_factor": liq,
            "volatility_bps": vol,
            "demand_stress_factor": dstress,
        },
        "baseline": {
            "ytm_pct": f"{(base_y * HUNDRED):.4f}",
            "clean_price": str(b_res.clean_price_rounded),
            "mod_duration": f"{b_risk.modified_duration:.4f}",
            "convexity": f"{b_risk.convexity:.4f}",
            "dv01_per_100": f"{b_risk.dv01_per_100:.6f}",
            "modeled_demand_cr": f"{b_dem:.2f}",
        },
        "regime_impact": {
            "ytm_pct": f"{(shocked_y * HUNDRED):.4f}",
            "clean_price": str(s_res.clean_price_rounded),
            "price_change": f"{px_diff:+.4f}",
            "mod_duration": f"{s_risk.modified_duration:.4f}",
            "convexity": f"{s_risk.convexity:.4f}",
            "dv01_per_100": f"{s_risk.dv01_per_100:.6f}",
            "modeled_demand_cr": f"{s_dem:.2f}",
            "demand_change_cr": f"{(s_dem - b_dem):+.2f}",
            "portfolio_pnl_crore": f"{port_pnl_cr:+.2f}" if port_pnl_cr is not None else None,
        },
    }

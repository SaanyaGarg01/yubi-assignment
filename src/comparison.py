"""MODULE 11: SMART BOND COMPARISON.

Multi-instrument analytical comparison evaluating yield, clean/dirty price, accrued,
duration, convexity, DV01, spreads, maturity, cash-flow count, stress resilience,
and explicit assumption-disclosed weighted scoring.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from curve import ZeroCurve
from pricing import price_from_yield
from risk import compute_risk_metrics, compute_spread_metrics
from rounding import HUNDRED, TEN_THOUSAND, ZERO
from schema import CouponType, parse_term_sheet_dict


def compare_instruments(
    items: list[dict[str, Any]],
    *,
    weights: dict[str, float] | None = None,
    stress_bps: float = 100.0,
    curve: ZeroCurve | None = None,
) -> dict[str, Any]:
    """Price and compare multiple bonds on unified risk/return/stress dimensions."""
    if len(items) < 2:
        raise ValueError("Provide at least 2 instruments to compare")

    w = weights or {"yield": 0.35, "spread": 0.25, "short_duration": 0.20, "convexity": 0.20}
    shock_dec = Decimal(str(stress_bps)) / TEN_THOUSAND
    rows: list[dict[str, Any]] = []

    for item in items:
        label = item.get("label") or item["term_sheet"].get("instrument_id", "BOND")
        ts = parse_term_sheet_dict(item["term_sheet"])
        y = Decimal(str(item["ytm"]))
        res = price_from_yield(ts, y, curve=curve)
        risk = compute_risk_metrics(ts, ytm=y, curve=curve)
        res_stress = price_from_yield(ts, y + shock_dec, curve=curve)
        stress_pnl = res_stress.clean_price_exact - res.clean_price_exact

        z_bps = None
        if curve is not None and ts.coupon.type != CouponType.PERPETUAL:
            try:
                sp = compute_spread_metrics(ts, res.clean_price_exact, curve, is_clean=True)
                z_bps = float(sp.z_spread_bps)
            except Exception:
                z_bps = None

        mat_years = (
            round((ts.maturity_date - res.settlement_date).days / 365.25, 2)
            if ts.maturity_date
            else None
        )

        rows.append({
            "label": label,
            "instrument_id": ts.instrument_id,
            "issuer_type": ts.issuer_type,
            "coupon_type": ts.coupon.type.value,
            "coupon_pct": float(ts.coupon.rate * HUNDRED),
            "ytm_pct": float(res.ytm_exact * HUNDRED),
            "clean_price": float(res.clean_price_rounded),
            "dirty_price": float(res.dirty_price_rounded),
            "accrued_interest": float(res.accrued_rounded),
            "mod_duration": round(float(risk.modified_duration), 4),
            "convexity": round(float(risk.convexity), 4),
            "dv01_per_100": round(float(risk.dv01_per_100), 6),
            "z_spread_bps": round(z_bps, 2) if z_bps is not None else None,
            "maturity_years": mat_years,
            "cash_flow_count": len(res.cash_flows),
            "stress_pnl_per_100": round(float(stress_pnl), 4),
            "max_cf_per_100": round(float(max((cf.total_cf_per_100 for cf in res.cash_flows), default=ZERO)), 4),
        })

    # Min-max normalize selected factors transparently
    def norm(vals: list[float], invert: bool = False) -> list[float]:
        lo, hi = min(vals), max(vals)
        if hi == lo:
            return [0.5] * len(vals)
        return [((hi - v) / (hi - lo)) if invert else ((v - lo) / (hi - lo)) for v in vals]

    ny = norm([r["ytm_pct"] for r in rows])
    nd = norm([r["mod_duration"] for r in rows], invert=True)
    nc = norm([r["convexity"] for r in rows])
    ns = norm([r["z_spread_bps"] if r["z_spread_bps"] is not None else 0.0 for r in rows])

    w_sum = max(1e-9, abs(w.get("yield", 0)) + abs(w.get("spread", 0)) + abs(w.get("short_duration", 0)) + abs(w.get("convexity", 0)))
    for i, r in enumerate(rows):
        score = (
            w.get("yield", 0) * ny[i]
            + w.get("spread", 0) * ns[i]
            + w.get("short_duration", 0) * nd[i]
            + w.get("convexity", 0) * nc[i]
        ) / w_sum
        r["composite_score"] = round(score * 100.0, 2)

    ranked = sorted(rows, key=lambda x: x["composite_score"], reverse=True)
    for idx, r in enumerate(ranked, start=1):
        r["rank"] = idx

    return {
        "stress_shock_bps": stress_bps,
        "weights_used": w,
        "ranking_methodology_note": (
            "Rankings reflect user-configurable normalized factor weights only "
            f"(Yield={w.get('yield',0)}, Spread={w.get('spread',0)}, ShortDuration={w.get('short_duration',0)}, Convexity={w.get('convexity',0)}). "
            "No bond is universally superior outside specific mandate preferences."
        ),
        "instruments": ranked,
    }

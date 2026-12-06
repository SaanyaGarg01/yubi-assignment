"""Portfolio analytics module: multi-bond aggregation, CSV import, maturity ladder,
sector & rating concentration, risk attribution, and exact portfolio stress testing.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
import io
from typing import Any, Sequence

from curve import ZeroCurve
from daycount import year_fraction
from pricing import price_from_yield
from risk import compute_risk_metrics, compute_spread_metrics
from rounding import HUNDRED, TEN_THOUSAND, ZERO, to_decimal, with_working_context
from schema import TermSheet, parse_term_sheet_dict


@dataclass(frozen=True)
class PortfolioPosition:
    """Single bond holding in a fixed-income portfolio."""

    label: str
    term_sheet: TermSheet
    ytm: Decimal
    weight_crore: Decimal
    sector: str
    credit_rating: str


def _maturity_bucket(years_to_mat: Decimal) -> str:
    if years_to_mat <= Decimal("1"):
        return "0-1Y"
    if years_to_mat <= Decimal("3"):
        return "1-3Y"
    if years_to_mat <= Decimal("5"):
        return "3-5Y"
    if years_to_mat <= Decimal("10"):
        return "5-10Y"
    return "10Y+"


def parse_portfolio_csv(csv_text: str) -> list[PortfolioPosition]:
    """Parse a CSV portfolio blotter into validated PortfolioPosition objects.

    Required CSV columns:
      instrument_id, issue_date, maturity_date, coupon_rate, ytm, notional_crore
    Optional columns:
      label, issuer_type, sector, credit_rating, currency, frequency, day_count,
      calendar, settlement_date, coupon_type
    """
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    if not reader.fieldnames:
        raise ValueError("Portfolio CSV is empty or missing header row")

    required = {"instrument_id", "issue_date", "maturity_date", "coupon_rate", "ytm", "notional_crore"}
    missing = required - set(reader.fieldnames)
    if missing:
        raise ValueError(f"Portfolio CSV missing required columns: {sorted(missing)}")

    positions: list[PortfolioPosition] = []
    for idx, row in enumerate(reader):
        inst_id = (row.get("instrument_id") or "").strip()
        if not inst_id:
            raise ValueError(f"Row {idx + 1}: missing instrument_id")
        c_type = (row.get("coupon_type") or "fixed").strip().lower()
        freq = (row.get("frequency") or ("none" if c_type in ("zero", "tbill") else "semi_annual")).strip()
        dc = (row.get("day_count") or "ACT/365F").strip()
        cal = (row.get("calendar") or "IN_MUMBAI").strip()
        settle = (row.get("settlement_date") or row["issue_date"]).strip()
        sector = (row.get("sector") or row.get("issuer_type") or "Corporate").strip()
        rating = (row.get("credit_rating") or "AAA").strip()
        c_rate = to_decimal(row["coupon_rate"], f"row[{idx}].coupon_rate")
        ytm_d = to_decimal(row["ytm"], f"row[{idx}].ytm")
        notl = to_decimal(row["notional_crore"], f"row[{idx}].notional_crore")
        if notl <= ZERO:
            raise ValueError(f"Row {idx + 1}: notional_crore must be positive")

        ts = parse_term_sheet_dict({
            "instrument_id": inst_id,
            "issuer_type": (row.get("issuer_type") or "corporate").strip(),
            "sector": sector,
            "credit_rating": rating,
            "currency": (row.get("currency") or "INR").strip().upper(),
            "face_value": "1000",
            "issue_date": row["issue_date"].strip(),
            "maturity_date": None if c_type == "perpetual" else row["maturity_date"].strip(),
            "settlement": {"settlement_date": settle},
            "coupon": {
                "type": c_type,
                "rate": str(c_rate),
                "frequency": freq,
                "day_count": dc,
            },
            "schedule_conventions": {"calendar": cal},
        })
        positions.append(
            PortfolioPosition(
                label=(row.get("label") or inst_id).strip(),
                term_sheet=ts,
                ytm=ytm_d,
                weight_crore=notl,
                sector=sector,
                credit_rating=rating,
            )
        )
    if not positions:
        raise ValueError("Portfolio CSV contained no position rows")
    return positions


def analyze_portfolio(
    positions: Sequence[PortfolioPosition],
    *,
    curve: ZeroCurve | None = None,
    stress_shocks_bps: Sequence[int] = (-200, -100, -50, 25, 50, 100, 200),
) -> dict[str, Any]:
    """Compute exact aggregated portfolio analytics, concentration, ladder, and stress scenarios."""
    if not positions:
        raise ValueError("Portfolio cannot be empty")

    with with_working_context():
        rows: list[dict[str, Any]] = []
        total_mv = ZERO
        total_notional = ZERO
        total_pv01 = ZERO
        weighted_mac = ZERO
        weighted_mod = ZERO
        weighted_conv = ZERO
        weighted_ytm = ZERO
        weighted_z = ZERO

        ladder_mv: dict[str, Decimal] = {"0-1Y": ZERO, "1-3Y": ZERO, "3-5Y": ZERO, "5-10Y": ZERO, "10Y+": ZERO}
        ladder_pv01: dict[str, Decimal] = {k: ZERO for k in ladder_mv}
        sector_mv: dict[str, Decimal] = {}
        sector_pv01: dict[str, Decimal] = {}
        rating_mv: dict[str, Decimal] = {}
        sector_rating_matrix: dict[str, dict[str, Decimal]] = {}

        base_dirties: list[Decimal] = []
        for pos in positions:
            ts = pos.term_sheet
            res = price_from_yield(ts, pos.ytm, curve=curve)
            risk = compute_risk_metrics(ts, ytm=pos.ytm, curve=curve)
            base_dirties.append(res.dirty_price_exact)

            mv_cr = (res.dirty_price_exact / HUNDRED) * pos.weight_crore
            pv01_lakhs = risk.dv01_per_100 * pos.weight_crore
            z_bps = ZERO
            if curve is not None:
                sp = compute_spread_metrics(ts, res.clean_price_exact, curve, is_clean=True)
                z_bps = sp.z_spread_bps

            if ts.maturity_date is None:
                yrs_to_mat = Decimal("30")
            else:
                yrs_to_mat = max(
                    ZERO,
                    year_fraction(res.settlement_date, ts.maturity_date, ts.coupon.day_count),
                )
            bucket = _maturity_bucket(yrs_to_mat)

            total_mv += mv_cr
            total_notional += pos.weight_crore
            total_pv01 += pv01_lakhs
            weighted_mac += risk.macaulay_duration * mv_cr
            weighted_mod += risk.modified_duration * mv_cr
            weighted_conv += risk.convexity * mv_cr
            weighted_ytm += res.ytm_exact * mv_cr
            weighted_z += z_bps * mv_cr

            ladder_mv[bucket] += mv_cr
            ladder_pv01[bucket] += pv01_lakhs

            sector_mv[pos.sector] = sector_mv.get(pos.sector, ZERO) + mv_cr
            sector_pv01[pos.sector] = sector_pv01.get(pos.sector, ZERO) + pv01_lakhs
            rating_mv[pos.credit_rating] = rating_mv.get(pos.credit_rating, ZERO) + mv_cr
            sec_map = sector_rating_matrix.setdefault(pos.sector, {})
            sec_map[pos.credit_rating] = sec_map.get(pos.credit_rating, ZERO) + mv_cr

            rows.append({
                "label": pos.label,
                "instrument_id": ts.instrument_id,
                "sector": pos.sector,
                "credit_rating": pos.credit_rating,
                "currency": ts.currency,
                "notional_cr": float(pos.weight_crore),
                "clean_price": str(res.clean_price_rounded),
                "dirty_price": str(res.dirty_price_rounded),
                "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
                "mac_duration": f"{risk.macaulay_duration:.4f}",
                "mod_duration": f"{risk.modified_duration:.4f}",
                "convexity": f"{risk.convexity:.2f}",
                "z_spread_bps": f"{z_bps:.2f}" if curve is not None else "N/A",
                "mv_crore": f"{mv_cr:.4f}",
                "mv_crore_num": float(mv_cr),
                "pv01_lakhs": f"{pv01_lakhs:.4f}",
                "pv01_lakhs_num": float(pv01_lakhs),
                "maturity_bucket": bucket,
                "years_to_maturity": float(yrs_to_mat),
            })

        for r in rows:
            r["weight_pct"] = round((r["mv_crore_num"] / float(total_mv)) * 100.0, 2) if total_mv > ZERO else 0.0
            r["pv01_share_pct"] = round((r["pv01_lakhs_num"] / float(total_pv01)) * 100.0, 2) if total_pv01 > ZERO else 0.0

        stress_results = []
        for bps in stress_shocks_bps:
            dy = Decimal(bps) / TEN_THOUSAND
            shocked_mv = ZERO
            for pos, p0 in zip(positions, base_dirties):
                try:
                    p1 = price_from_yield(pos.term_sheet, pos.ytm + dy, curve=curve).dirty_price_exact
                except ValueError:
                    p1 = p0
                shocked_mv += (p1 / HUNDRED) * pos.weight_crore
            pnl_cr = shocked_mv - total_mv
            pnl_pct = (pnl_cr / total_mv) * HUNDRED if total_mv > ZERO else ZERO
            stress_results.append({
                "shock_bps": int(bps),
                "repriced_mv_crore": f"{shocked_mv:.4f}",
                "pnl_crore": f"{pnl_cr:.4f}",
                "pnl_crore_num": float(pnl_cr),
                "pnl_pct": f"{pnl_pct:.3f}",
            })

        port_mac = weighted_mac / total_mv if total_mv > ZERO else ZERO
        port_mod = weighted_mod / total_mv if total_mv > ZERO else ZERO
        port_conv = weighted_conv / total_mv if total_mv > ZERO else ZERO
        port_ytm = weighted_ytm / total_mv if total_mv > ZERO else ZERO
        port_z = weighted_z / total_mv if total_mv > ZERO else ZERO

        return {
            "total_notional_crore": f"{total_notional:.2f}",
            "total_mv_crore": f"{total_mv:.4f}",
            "total_pv01_lakhs": f"{total_pv01:.4f}",
            "portfolio_mac_duration": f"{port_mac:.4f}",
            "portfolio_mod_duration": f"{port_mod:.4f}",
            "portfolio_convexity": f"{port_conv:.2f}",
            "portfolio_ytm_pct": f"{(port_ytm * HUNDRED):.4f}",
            "portfolio_z_spread_bps": f"{port_z:.2f}" if curve is not None else "N/A",
            "rows": rows,
            "maturity_ladder": [
                {
                    "bucket": b,
                    "mv_crore": float(ladder_mv[b]),
                    "weight_pct": round(float(ladder_mv[b] / total_mv * HUNDRED), 2) if total_mv > ZERO else 0.0,
                    "pv01_lakhs": float(ladder_pv01[b]),
                }
                for b in ("0-1Y", "1-3Y", "3-5Y", "5-10Y", "10Y+")
            ],
            "sector_concentration": [
                {
                    "sector": s,
                    "mv_crore": float(mv),
                    "weight_pct": round(float(mv / total_mv * HUNDRED), 2) if total_mv > ZERO else 0.0,
                    "pv01_lakhs": float(sector_pv01.get(s, ZERO)),
                }
                for s, mv in sorted(sector_mv.items(), key=lambda kv: kv[1], reverse=True)
            ],
            "rating_concentration": [
                {
                    "rating": rt,
                    "mv_crore": float(mv),
                    "weight_pct": round(float(mv / total_mv * HUNDRED), 2) if total_mv > ZERO else 0.0,
                }
                for rt, mv in sorted(rating_mv.items(), key=lambda kv: kv[1], reverse=True)
            ],
            "concentration_heatmap": [
                {
                    "sector": s,
                    "rating": rt,
                    "mv_crore": float(mv),
                    "weight_pct": round(float(mv / total_mv * HUNDRED), 2) if total_mv > ZERO else 0.0,
                }
                for s, rmap in sector_rating_matrix.items()
                for rt, mv in rmap.items()
            ],
            "stress_scenarios": stress_results,
        }

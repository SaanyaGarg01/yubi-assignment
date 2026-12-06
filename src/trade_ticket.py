"""MODULE 12: SMART TRADE TICKET — Simulated Atomic & Idempotent Pre-Trade OMS.

Validates instrument schema, price deviation vs reference Decimal engine, quantity bounds,
DV01 & notional exposure limits, market-data freshness, and settlement calendar rules.
Produces APPROVED / REQUIRES_REVIEW / REJECTED decisions with idempotent submission.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import threading
from typing import Any

from pricing import price_from_yield
from risk import compute_risk_metrics
from rounding import HUNDRED, ZERO
from schema import TermSheetValidationError, parse_term_sheet_dict


@dataclass(frozen=True)
class SimulatedOrder:
    order_id: str
    idempotency_key: str
    timestamp_utc: str
    side: str
    instrument_id: str
    quantity_crore: str
    limit_price: str
    target_ytm: str
    simulated_market_price: str
    fair_clean_price: str
    order_dv01_lakhs: str
    status: str  # APPROVED | REQUIRES_REVIEW | REJECTED
    checks: list[dict[str, Any]]
    reasons: list[str]
    is_simulated_order: bool = True


class SmartTradeTicketOMS:
    """Thread-safe simulated pre-trade OMS enforcing atomic idempotency."""

    def __init__(self, maxlen: int = 100) -> None:
        self._lock = threading.Lock()
        self._orders: deque[SimulatedOrder] = deque(maxlen=maxlen)
        self._by_idempotency: dict[str, SimulatedOrder] = {}
        self._seq = 0

    def submit_order(
        self,
        *,
        idempotency_key: str,
        side: str,
        term_sheet_dict: dict[str, Any],
        quantity_crore: str,
        limit_price: str,
        target_ytm: str,
        max_dv01_lakhs: str = "25.0",
        max_exposure_crore: str = "500.0",
        simulated_market_price: str | None = None,
        market_data_age_minutes: float = 1.0,
    ) -> dict[str, Any]:
        key = idempotency_key.strip()
        if not key:
            raise ValueError("idempotency_key is required for atomic order submission")

        with self._lock:
            if key in self._by_idempotency:
                existing = self._by_idempotency[key]
                return {**self._to_dict(existing), "duplicate_prevented": True}

            checks: list[dict[str, Any]] = []
            reasons: list[str] = []
            hard_reject = False
            soft_review = False

            side_u = side.upper().strip()
            if side_u not in ("BUY", "SELL"):
                raise ValueError("side must be 'BUY' or 'SELL'")

            # 1. Instrument & settlement validity
            inst_id = str(term_sheet_dict.get("instrument_id", "UNKNOWN"))
            fair_clean = ZERO
            order_dv01_lakhs = ZERO
            try:
                ts = parse_term_sheet_dict(term_sheet_dict)
                inst_id = ts.instrument_id
                res = price_from_yield(ts, target_ytm)
                risk = compute_risk_metrics(ts, ytm=res.ytm_exact)
                fair_clean = res.clean_price_rounded
                checks.append({"rule": "1. Instrument & Settlement Validity", "status": "PASS", "detail": f"Valid {inst_id}, Settle={res.settlement_date}"})
            except (TermSheetValidationError, Exception) as exc:
                hard_reject = True
                reasons.append(f"Instrument/settlement validation failed: {exc}")
                checks.append({"rule": "1. Instrument & Settlement Validity", "status": "FAIL", "detail": str(exc)})
                risk = None

            qty = Decimal(str(quantity_crore))
            lim_px = Decimal(str(limit_price))
            mkt_px = Decimal(str(simulated_market_price)) if simulated_market_price is not None else fair_clean
            max_dv01 = Decimal(str(max_dv01_lakhs))
            max_exp = Decimal(str(max_exposure_crore))

            # 2. Quantity constraints
            if qty <= ZERO:
                hard_reject = True
                reasons.append(f"Non-positive quantity: {qty} Cr")
                checks.append({"rule": "2. Quantity Bounds", "status": "FAIL", "detail": f"{qty} Cr <= 0"})
            elif qty > max_exp:
                hard_reject = True
                reasons.append(f"Order size {qty} Cr exceeds max exposure limit {max_exp} Cr")
                checks.append({"rule": "2. Quantity Bounds & Exposure", "status": "FAIL", "detail": f"{qty} Cr > {max_exp} Cr limit"})
            else:
                checks.append({"rule": "2. Quantity Bounds & Exposure", "status": "PASS", "detail": f"{qty} Cr <= {max_exp} Cr max"})

            # 3. Price deviation vs Decimal engine & simulated market price
            if not hard_reject and mkt_px > ZERO:
                dev_pct = abs(lim_px - mkt_px) / mkt_px * HUNDRED
                if dev_pct > Decimal("5.0"):
                    hard_reject = True
                    reasons.append(f"Limit price {lim_px} deviates {dev_pct:.2f}% (>5% fat-finger cap) from reference {mkt_px}")
                    checks.append({"rule": "3. Price Deviation Check", "status": "FAIL", "detail": f"{dev_pct:.2f}% deviation > 5.0%"})
                elif dev_pct > Decimal("1.5"):
                    soft_review = True
                    reasons.append(f"Limit price deviates {dev_pct:.2f}% (>1.5% review threshold) from reference {mkt_px}")
                    checks.append({"rule": "3. Price Deviation Check", "status": "WARN", "detail": f"{dev_pct:.2f}% deviation (requires review)"})
                else:
                    checks.append({"rule": "3. Price Deviation Check", "status": "PASS", "detail": f"{dev_pct:.2f}% vs ref {mkt_px}"})
            else:
                checks.append({"rule": "3. Price Deviation Check", "status": "SKIPPED", "detail": "Prior failure"})

            # 4. DV01 risk limit (1 Crore = 100 Lakhs)
            if risk is not None:
                order_dv01_lakhs = (risk.dv01_per_100 * qty).quantize(Decimal("0.0001"))
                if order_dv01_lakhs > max_dv01:
                    soft_review = True
                    reasons.append(f"Order DV01 Rs {order_dv01_lakhs} L exceeds desk DV01 limit Rs {max_dv01} L")
                    checks.append({"rule": "4. DV01 Risk Limit", "status": "WARN", "detail": f"{order_dv01_lakhs} L > {max_dv01} L"})
                else:
                    checks.append({"rule": "4. DV01 Risk Limit", "status": "PASS", "detail": f"{order_dv01_lakhs} L <= {max_dv01} L"})

            # 5. Market data freshness
            if market_data_age_minutes > 60.0:
                soft_review = True
                reasons.append(f"Market curve snapshot is stale ({market_data_age_minutes:.0f} min > 60 min)")
                checks.append({"rule": "5. Market Data Freshness", "status": "WARN", "detail": f"{market_data_age_minutes:.1f}m old"})
            else:
                checks.append({"rule": "5. Market Data Freshness", "status": "PASS", "detail": f"{market_data_age_minutes:.1f}m old (fresh)"})

            status = "REJECTED" if hard_reject else ("REQUIRES_REVIEW" if soft_review else "APPROVED")
            if not reasons:
                reasons.append("All pre-trade schema, price, DV01, exposure, and freshness checks passed.")

            self._seq += 1
            order = SimulatedOrder(
                order_id=f"ORD-{self._seq:05d}",
                idempotency_key=key,
                timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                side=side_u,
                instrument_id=inst_id,
                quantity_crore=str(qty),
                limit_price=str(lim_px),
                target_ytm=str(target_ytm),
                simulated_market_price=str(mkt_px),
                fair_clean_price=str(fair_clean),
                order_dv01_lakhs=str(order_dv01_lakhs),
                status=status,
                checks=checks,
                reasons=reasons,
            )
            self._orders.appendleft(order)
            self._by_idempotency[key] = order
            return {**self._to_dict(order), "duplicate_prevented": False}

    def list_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [self._to_dict(o) for o in list(self._orders)[:limit]]

    @staticmethod
    def _to_dict(o: SimulatedOrder) -> dict[str, Any]:
        return {
            "order_id": o.order_id,
            "idempotency_key": o.idempotency_key,
            "timestamp_utc": o.timestamp_utc,
            "side": o.side,
            "instrument_id": o.instrument_id,
            "quantity_crore": o.quantity_crore,
            "limit_price": o.limit_price,
            "target_ytm": o.target_ytm,
            "simulated_market_price": o.simulated_market_price,
            "fair_clean_price": o.fair_clean_price,
            "order_dv01_lakhs": o.order_dv01_lakhs,
            "status": o.status,
            "checks": o.checks,
            "reasons": o.reasons,
            "is_simulated_order": o.is_simulated_order,
        }


GLOBAL_ORDER_OMS = SmartTradeTicketOMS()

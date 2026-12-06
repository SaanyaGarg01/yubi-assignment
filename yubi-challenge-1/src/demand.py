"""Primary-market demand curve calibration, price elasticity of demand,
EBP order-book clearing, and issuer coupon/price optimisation.

Combines:
1. Exact discrete EBP (Electronic Book Provider) uniform-price clearing for
   answering "at what price/yield/coupon do I clear Rs X crore?".
2. Smooth logistic demand curve Q(P) = Q_max / (1 + exp(beta * (P - P0)))
   calibrated deterministically in Decimal from bid data to compute exact
   point price elasticity (dQ/dP * P/Q), elastic vs inelastic regimes, and
   the revenue-maximising issue price (|elasticity| == 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
from typing import Any, Sequence

from pricing import price_from_yield, yield_from_price
from rounding import HUNDRED, ONE, TEN_THOUSAND, ZERO, quantize_dp, to_decimal, with_working_context
from schema import CouponType, TermSheet


@dataclass(frozen=True)
class OrderBookBid:
    """Single investor bid in an order book or EBP book-building auction."""

    investor_id: str
    quantity_crore: Decimal
    bid_price_pct: Decimal
    bid_yield: Decimal


@dataclass(frozen=True)
class DemandCurvePoint:
    """Point elasticity and revenue metrics evaluated at a candidate price."""

    price_pct: Decimal
    implied_yield: Decimal
    demand_crore: Decimal
    dq_dp: Decimal
    price_elasticity: Decimal        # (dQ/dP) * (P/Q) <= 0
    yield_elasticity: Decimal        # (dQ/dy) * (y/Q) >= 0 (approx via pricing chain rule)
    regime: str                      # "elastic", "inelastic", or "unitary"
    issue_proceeds_crore: Decimal    # (P / 100) * Q(P)


@dataclass(frozen=True)
class CalibratedDemandCurve:
    """Smooth logistic demand model Q(P) = Q_max / (1 + exp(beta * (P - P0)))."""

    q_max: Decimal
    p0: Decimal
    beta: Decimal
    rmse_crore: Decimal
    r_squared: Decimal
    observed_points: tuple[tuple[Decimal, Decimal], ...]  # (price_pct, cum_demand_crore)

    def demand_at(self, price_pct: Decimal | int | str) -> Decimal:
        p = to_decimal(price_pct, "price_pct")
        with with_working_context():
            arg = self.beta * (p - self.p0)
            if arg > Decimal("100"):
                return ZERO
            if arg < Decimal("-100"):
                return self.q_max
            return self.q_max / (ONE + arg.exp())

    def dq_dp_at(self, price_pct: Decimal | int | str) -> Decimal:
        p = to_decimal(price_pct, "price_pct")
        with with_working_context():
            q = self.demand_at(p)
            return -self.beta * q * (ONE - q / self.q_max)

    def price_elasticity_at(self, price_pct: Decimal | int | str) -> Decimal:
        p = to_decimal(price_pct, "price_pct")
        with with_working_context():
            q = self.demand_at(p)
            if q <= ZERO:
                return Decimal("-Infinity")
            return -self.beta * p * (ONE - q / self.q_max)

    def regime_at(self, price_pct: Decimal | int | str, tol: Decimal = Decimal("1E-3")) -> str:
        eps = abs(self.price_elasticity_at(price_pct))
        if abs(eps - ONE) <= tol:
            return "unitary"
        return "elastic" if eps > ONE else "inelastic"

    def evaluate(
        self,
        ts: TermSheet,
        price_pct: Decimal | int | str,
        *,
        curve: Any = None,
    ) -> DemandCurvePoint:
        p = to_decimal(price_pct, "price_pct")
        priced = yield_from_price(ts, p, is_clean=True, curve=curve)
        with with_working_context():
            q = self.demand_at(p)
            dq_dp = self.dq_dp_at(p)
            p_elas = self.price_elasticity_at(p)
            # Yield elasticity via chain rule: dQ/dy = (dQ/dP) * (dP/dy), with dP/dy approx -mod_dur * P
            # Compute exact numerical dP/dy around implied_yield
            dy = Decimal("0.0001")
            p_up = price_from_yield(ts, priced.ytm_exact + dy, curve=curve).clean_price_exact
            p_dn = price_from_yield(ts, priced.ytm_exact - dy, curve=curve).clean_price_exact
            dp_dy = (p_up - p_dn) / (Decimal("2") * dy)
            dq_dy = dq_dp * dp_dy
            y_elas = (dq_dy * priced.ytm_exact / q) if q > ZERO else ZERO
            proceeds = (p / HUNDRED) * q

        return DemandCurvePoint(
            price_pct=p,
            implied_yield=priced.ytm_exact,
            demand_crore=q,
            dq_dp=dq_dp,
            price_elasticity=p_elas,
            yield_elasticity=y_elas,
            regime=self.regime_at(p),
            issue_proceeds_crore=proceeds,
        )

    def revenue_maximising_price(self) -> Decimal:
        """Find unique price P* where proceeds (P/100)*Q(P) are maximised (|elasticity| == 1)."""
        # Solve g(P) = beta * P * (1 - Q(P)/Q_max) - 1 = 0
        # Since Q(P) is strictly decreasing, 1 - Q/Q_max is strictly increasing, so g(P) is strictly increasing!
        with with_working_context():
            lo = Decimal("1")
            hi = max(self.p0 + Decimal("50"), Decimal("200"))

            def g(p: Decimal) -> Decimal:
                q = self.demand_at(p)
                return self.beta * p * (ONE - q / self.q_max) - ONE

            while g(lo) > ZERO and lo > Decimal("0.01"):
                lo /= Decimal("2")
            while g(hi) < ZERO:
                hi *= Decimal("2")

            for _ in range(100):
                mid = (lo + hi) / Decimal("2")
                val = g(mid)
                if abs(val) <= Decimal("1E-12") or (hi - lo) <= Decimal("1E-12"):
                    return mid
                if val < ZERO:
                    lo = mid
                else:
                    hi = mid
            return (lo + hi) / Decimal("2")

    def market_clearing_price_smooth(self, target_crore: Decimal | int | str) -> Decimal:
        """Solve smooth demand curve Q(P) == target_crore in closed form."""
        tgt = to_decimal(target_crore, "target_crore")
        if tgt <= ZERO:
            raise ValueError("target_crore must be positive")
        if tgt >= self.q_max:
            raise ValueError(
                f"Target {tgt} crore meets/exceeds smooth book capacity {self.q_max:.2f} crore"
            )
        with with_working_context():
            ratio = (self.q_max / tgt) - ONE
            return self.p0 + (ratio.ln() / self.beta)


@dataclass(frozen=True)
class ClearingResult:
    """Result of EBP order-book clearing and issuer coupon optimisation."""

    target_crore: Decimal
    is_fully_subscribed: bool
    total_book_crore: Decimal
    oversubscription_ratio: Decimal
    discrete_clearing_price_pct: Decimal | None
    discrete_clearing_yield: Decimal | None
    smooth_clearing_price_pct: Decimal | None
    smooth_clearing_yield: Decimal | None
    revenue_max_price_pct: Decimal
    revenue_max_yield: Decimal
    revenue_max_proceeds_crore: Decimal
    elasticity_at_clearing: Decimal | None
    regime_at_clearing: str | None
    recommended_coupon_at_par: Decimal | None
    recommended_coupon_bps_at_par: Decimal | None


def build_order_book(
    ts: TermSheet,
    raw_bids: Sequence[dict],
    *,
    curve: Any = None,
) -> tuple[OrderBookBid, ...]:
    """Build normalized OrderBookBid tuple from bid dicts (accepting bid_price_pct or bid_yield)."""
    if not raw_bids:
        raise ValueError("raw_bids cannot be empty")

    bids: list[OrderBookBid] = []
    for idx, row in enumerate(raw_bids):
        inv = str(row.get("investor_id", f"BID-{idx + 1}"))
        qty = to_decimal(row["quantity_crore"], f"bids[{idx}].quantity_crore")
        if qty <= ZERO:
            raise ValueError(f"bids[{idx}].quantity_crore must be positive, got {qty}")

        has_p = row.get("bid_price_pct") is not None
        has_y = row.get("bid_yield") is not None
        if has_p == has_y:
            raise ValueError(
                f"bids[{idx}] must provide exactly one of 'bid_price_pct' or 'bid_yield'"
            )

        if has_p:
            px = to_decimal(row["bid_price_pct"], f"bids[{idx}].bid_price_pct")
            y = yield_from_price(ts, px, is_clean=True, curve=curve).ytm_exact
        else:
            y = to_decimal(row["bid_yield"], f"bids[{idx}].bid_yield")
            px = price_from_yield(ts, y, curve=curve).clean_price_exact

        bids.append(
            OrderBookBid(
                investor_id=inv,
                quantity_crore=qty,
                bid_price_pct=px,
                bid_yield=y,
            )
        )

    # Sort descending by price (ascending by yield)
    bids.sort(key=lambda b: b.bid_price_pct, reverse=True)
    return tuple(bids)


def aggregate_cumulative_demand(
    bids: Sequence[OrderBookBid],
) -> tuple[tuple[Decimal, Decimal], ...]:
    """Aggregate sorted bids into unique (price_pct, cumulative_demand_crore) points."""
    sorted_bids = sorted(bids, key=lambda b: b.bid_price_pct, reverse=True)
    levels: list[tuple[Decimal, Decimal]] = []
    cum = ZERO
    for b in sorted_bids:
        cum += b.quantity_crore
        if levels and levels[-1][0] == b.bid_price_pct:
            levels[-1] = (b.bid_price_pct, cum)
        else:
            levels.append((b.bid_price_pct, cum))
    # Return ascending by price for curve fitting
    levels.sort(key=lambda x: x[0])
    return tuple(levels)


def calibrate_demand_curve(bids: Sequence[OrderBookBid]) -> CalibratedDemandCurve:
    """Deterministically calibrate a smooth logistic demand curve from EBP bids."""
    points = aggregate_cumulative_demand(bids)
    if len(points) < 3:
        raise ValueError("Need at least 3 distinct price levels to calibrate smooth demand curve")

    ps = [float(p) for p, _ in points]
    qs = [float(q) for _, q in points]
    max_q = max(qs)
    mean_q = sum(qs) / len(qs)

    def _fit_for_qmax(q_max: float) -> tuple[float, float, float]:
        # Linearize u_i = ln(q_max / q_i - 1) = beta * P_i - beta * P0
        xs: list[float] = []
        us: list[float] = []
        for p, q in zip(ps, qs):
            if 0.0 < q < q_max:
                xs.append(p)
                us.append(math.log((q_max / q) - 1.0))
        if len(xs) < 2:
            return 1.0, sum(ps) / len(ps), float("inf")

        mx = sum(xs) / len(xs)
        mu = sum(us) / len(us)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 1e-12:
            return 1.0, mx, float("inf")
        beta = sum((x - mx) * (u - mu) for x, u in zip(xs, us)) / sxx
        beta = max(beta, 1e-4)  # Enforce downward-sloping demand
        intercept = mu - beta * mx
        p0 = -intercept / beta

        sse = 0.0
        for p, q in zip(ps, qs):
            arg = min(max(beta * (p - p0), -100.0), 100.0)
            q_hat = q_max / (1.0 + math.exp(arg))
            sse += (q_hat - q) ** 2
        return beta, p0, sse

    # Deterministic 1D golden-section search for Q_max in [1.005 * max_q, 2.5 * max_q]
    lo = max_q * 1.005
    hi = max_q * 2.50
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    c = hi - phi * (hi - lo)
    d = lo + phi * (hi - lo)
    fc = _fit_for_qmax(c)[2]
    fd = _fit_for_qmax(d)[2]

    for _ in range(60):
        if abs(hi - lo) < max_q * 1e-9:
            break
        if fc < fd:
            hi = d
            d = c
            fd = fc
            c = hi - phi * (hi - lo)
            fc = _fit_for_qmax(c)[2]
        else:
            lo = c
            c = d
            fc = fd
            d = lo + phi * (hi - lo)
            fd = _fit_for_qmax(d)[2]

    best_qmax = 0.5 * (lo + hi)
    best_beta, best_p0, best_sse = _fit_for_qmax(best_qmax)
    rmse = math.sqrt(best_sse / len(qs))
    sst = sum((q - mean_q) ** 2 for q in qs)
    r2 = 1.0 - (best_sse / sst) if sst > 1e-12 else 1.0

    return CalibratedDemandCurve(
        q_max=Decimal(f"{best_qmax:.10f}"),
        p0=Decimal(f"{best_p0:.10f}"),
        beta=Decimal(f"{best_beta:.10f}"),
        rmse_crore=Decimal(f"{rmse:.6f}"),
        r_squared=Decimal(f"{r2:.6f}"),
        observed_points=points,
    )


def solve_coupon_for_issue_price(
    ts: TermSheet,
    target_yield: Decimal | int | str,
    issue_price_pct: Decimal | int | str = HUNDRED,
) -> Decimal:
    """Solve exact coupon rate `c` so `ts` priced at `target_yield` has clean price `issue_price_pct`.

    Exploits the exact affine linearity of clean_price(c) for fixed-rate bonds.
    """
    if ts.coupon.type != CouponType.FIXED:
        raise ValueError("Coupon solver requires a 'fixed' coupon TermSheet template")
    y = to_decimal(target_yield, "target_yield")
    px_target = to_decimal(issue_price_pct, "issue_price_pct")

    ts_0 = ts.model_copy(update={"coupon": ts.coupon.model_copy(update={"rate": ZERO})})
    ts_1 = ts.model_copy(update={"coupon": ts.coupon.model_copy(update={"rate": Decimal("0.10")})})

    with with_working_context():
        p0 = price_from_yield(ts_0, y).clean_price_exact
        p1 = price_from_yield(ts_1, y).clean_price_exact
        slope = (p1 - p0) / Decimal("0.10")
        if slope <= ZERO:
            raise ValueError("Degenerate coupon sensitivity; cannot solve coupon rate")
        return (px_target - p0) / slope


def clear_issue(
    ts: TermSheet,
    bids: Sequence[OrderBookBid],
    target_crore: Decimal | int | str,
    *,
    issue_price_pct: Decimal | int | str = HUNDRED,
    yield_curve: Any = None,
) -> ClearingResult:
    """Run full EBP clearing, elasticity diagnosis, revenue-max price, and coupon solver."""
    tgt = to_decimal(target_crore, "target_crore")
    if tgt <= ZERO:
        raise ValueError("target_crore must be positive")
    issue_px = to_decimal(issue_price_pct, "issue_price_pct")

    sorted_bids = sorted(bids, key=lambda b: b.bid_price_pct, reverse=True)
    total_book = sum((b.quantity_crore for b in sorted_bids), ZERO)
    oversub = total_book / tgt

    disc_price: Decimal | None = None
    disc_yield: Decimal | None = None
    cum = ZERO
    for b in sorted_bids:
        cum += b.quantity_crore
        if cum >= tgt:
            disc_price = b.bid_price_pct
            disc_yield = b.bid_yield
            break

    curve = calibrate_demand_curve(sorted_bids)
    rev_max_p = curve.revenue_maximising_price()
    rev_max_pt = curve.evaluate(ts, rev_max_p, curve=yield_curve)

    smooth_p: Decimal | None = None
    smooth_y: Decimal | None = None
    elas_clear: Decimal | None = None
    regime_clear: str | None = None

    if tgt < curve.q_max:
        smooth_p = curve.market_clearing_price_smooth(tgt)
        smooth_pt = curve.evaluate(ts, smooth_p, curve=yield_curve)
        smooth_y = smooth_pt.implied_yield
        elas_clear = smooth_pt.price_elasticity
        regime_clear = smooth_pt.regime

    rec_coupon: Decimal | None = None
    rec_coupon_bps: Decimal | None = None
    clearing_y = disc_yield if disc_yield is not None else smooth_y
    if clearing_y is not None and ts.coupon.type == CouponType.FIXED:
        rec_coupon = solve_coupon_for_issue_price(ts, clearing_y, issue_px)
        with with_working_context():
            rec_coupon_bps = quantize_dp(rec_coupon * TEN_THOUSAND, 2)

    return ClearingResult(
        target_crore=tgt,
        is_fully_subscribed=disc_price is not None,
        total_book_crore=total_book,
        oversubscription_ratio=oversub,
        discrete_clearing_price_pct=disc_price,
        discrete_clearing_yield=disc_yield,
        smooth_clearing_price_pct=smooth_p,
        smooth_clearing_yield=smooth_y,
        revenue_max_price_pct=rev_max_p,
        revenue_max_yield=rev_max_pt.implied_yield,
        revenue_max_proceeds_crore=rev_max_pt.issue_proceeds_crore,
        elasticity_at_clearing=elas_clear,
        regime_at_clearing=regime_clear,
        recommended_coupon_at_par=rec_coupon,
        recommended_coupon_bps_at_par=rec_coupon_bps,
    )


@dataclass(frozen=True)
class ConstantElasticityEvaluation:
    """Modeled demand output from Q(P) = Q0 * (P/P0)^(-epsilon) * liquidity * stress."""

    price_pct: Decimal
    reference_price_pct: Decimal
    base_demand_crore: Decimal
    elasticity_epsilon: Decimal
    liquidity_factor: Decimal
    stress_factor: Decimal
    modeled_demand_crore: Decimal
    expected_proceeds_crore: Decimal
    baseline_proceeds_crore: Decimal
    revenue_impact_crore: Decimal
    dq_dp: Decimal
    regime: str
    market_clearing_price_pct: Decimal | None
    is_modeled_estimate: bool = True


class ConstantElasticityModel:
    """Configurable power-law bond demand model Q(P) = Q0 * (P/P0)^(-epsilon) * L * S."""

    def __init__(
        self,
        base_demand_crore: Decimal | int | str,
        reference_price_pct: Decimal | int | str,
        elasticity_epsilon: Decimal | int | str,
        *,
        liquidity_factor: Decimal | int | str = ONE,
        stress_factor: Decimal | int | str = ONE,
    ) -> None:
        self.q0 = to_decimal(base_demand_crore, "base_demand_crore")
        self.p0 = to_decimal(reference_price_pct, "reference_price_pct")
        self.epsilon = to_decimal(elasticity_epsilon, "elasticity_epsilon")
        self.liquidity = to_decimal(liquidity_factor, "liquidity_factor")
        self.stress = to_decimal(stress_factor, "stress_factor")
        if self.q0 <= ZERO:
            raise ValueError("base_demand_crore must be positive")
        if self.p0 <= ZERO:
            raise ValueError("reference_price_pct must be positive")
        if self.epsilon < ZERO:
            raise ValueError("elasticity_epsilon must be non-negative")
        if self.liquidity <= ZERO or self.stress <= ZERO:
            raise ValueError("liquidity_factor and stress_factor must be positive")

    def demand_at(self, price_pct: Decimal | int | str) -> Decimal:
        p = to_decimal(price_pct, "price_pct")
        if p <= ZERO:
            raise ValueError("price_pct must be positive")
        with with_working_context():
            ratio = p / self.p0
            return self.q0 * (ratio ** (-self.epsilon)) * self.liquidity * self.stress

    def clearing_price_for_target(self, target_crore: Decimal | int | str) -> Decimal | None:
        tgt = to_decimal(target_crore, "target_crore")
        if tgt <= ZERO or self.epsilon == ZERO:
            return None
        with with_working_context():
            eff_q0 = self.q0 * self.liquidity * self.stress
            return self.p0 * ((tgt / eff_q0) ** (-(ONE / self.epsilon)))

    def evaluate(
        self,
        price_pct: Decimal | int | str,
        *,
        target_crore: Decimal | int | str | None = None,
    ) -> ConstantElasticityEvaluation:
        p = to_decimal(price_pct, "price_pct")
        with with_working_context():
            q = self.demand_at(p)
            proceeds = (p / HUNDRED) * q
            q_ref = self.demand_at(self.p0)
            base_proceeds = (self.p0 / HUNDRED) * q_ref
            dq_dp = -(self.epsilon * q) / p
            if abs(self.epsilon - ONE) <= Decimal("1E-3"):
                regime = "unitary"
            elif self.epsilon > ONE:
                regime = "elastic"
            else:
                regime = "inelastic"
            clear_px = self.clearing_price_for_target(target_crore) if target_crore is not None else None
        return ConstantElasticityEvaluation(
            price_pct=p,
            reference_price_pct=self.p0,
            base_demand_crore=self.q0,
            elasticity_epsilon=self.epsilon,
            liquidity_factor=self.liquidity,
            stress_factor=self.stress,
            modeled_demand_crore=q,
            expected_proceeds_crore=proceeds,
            baseline_proceeds_crore=base_proceeds,
            revenue_impact_crore=proceeds - base_proceeds,
            dq_dp=dq_dp,
            regime=regime,
            market_clearing_price_pct=clear_px,
            is_modeled_estimate=True,
        )

    def compare_elasticities(
        self,
        price_pct: Decimal | int | str,
        epsilons: Sequence[Decimal | int | str],
        *,
        target_crore: Decimal | int | str | None = None,
    ) -> list[ConstantElasticityEvaluation]:
        """Compare modeled demand & revenue impact across alternative elasticity assumptions."""
        out: list[ConstantElasticityEvaluation] = []
        for eps in epsilons:
            m = ConstantElasticityModel(
                self.q0,
                self.p0,
                eps,
                liquidity_factor=self.liquidity,
                stress_factor=self.stress,
            )
            out.append(m.evaluate(price_pct, target_crore=target_crore))
        return out

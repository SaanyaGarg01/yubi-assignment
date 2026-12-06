"""CLI entrypoint for the Yubi High-Precision Bond Pricing Engine."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sys
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

# Ensure src/ is importable whether invoked via `python src/cli.py` or `PYTHONPATH=src python -m cli`
_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from batch import FP_SCALE, BatchScheduleMatrix, batch_price_from_yield, batch_yield_from_price
from curve import CurveInstrument, CurveInterpolation, ZeroCurve, bootstrap_zero_curve
from demand import build_order_book, calibrate_demand_curve, clear_issue
from pricing import (
    format_explain_report,
    price_from_yield,
    yield_from_price,
    yield_to_worst,
)
from risk import (
    compute_key_rate_durations,
    compute_risk_metrics,
    compute_spread_metrics,
)
from schema import YieldCompounding, load_term_sheet

app = typer.Typer(
    name="yubi-pricer",
    help="High-Precision Deterministic Bond Pricing, Risk & Demand Elasticity Engine",
    add_completion=False,
)
console = Console(width=120, soft_wrap=True)


def _load_curve_file(curve_path: Path) -> ZeroCurve:
    raw = json.loads(curve_path.read_text(encoding="utf-8"), parse_float=Decimal)
    ref_date = date.fromisoformat(raw["reference_date"])
    interp = CurveInterpolation(raw.get("interpolation", "log_linear_df"))
    instruments = [
        CurveInstrument(
            tenor_years=Decimal(str(item["tenor_years"])),
            rate=Decimal(str(item["rate"])),
            instrument_type=item.get("instrument_type", "par_bond"),
            frequency=int(item.get("frequency", 2)),
        )
        for item in raw["instruments"]
    ]
    return bootstrap_zero_curve(ref_date, instruments, interpolation=interp)


@app.command()
def price(
    term_sheet: Path = typer.Argument(..., exists=True, help="Path to JSON/YAML term sheet"),
    ytm: Optional[str] = typer.Option(None, "--yield", "-y", help="Decimal yield (e.g. 0.0725)"),
    clean_price: Optional[str] = typer.Option(None, "--clean-price", "-c", help="Clean price per 100"),
    dirty_price: Optional[str] = typer.Option(None, "--dirty-price", "-d", help="Dirty price per 100"),
    curve_file: Optional[Path] = typer.Option(None, "--curve", help="Optional benchmark curve JSON"),
    explain: bool = typer.Option(False, "--explain", help="Print line-by-line cash-flow audit"),
) -> None:
    """Price a bond (yield -> price or price -> yield) with optional --explain audit."""
    provided = sum(x is not None for x in (ytm, clean_price, dirty_price))
    if provided != 1:
        raise typer.BadParameter("Specify exactly one of --yield, --clean-price, or --dirty-price")

    ts = load_term_sheet(term_sheet)
    curve = _load_curve_file(curve_file) if curve_file else None

    if ytm is not None:
        res = price_from_yield(ts, ytm, curve=curve)
    elif clean_price is not None:
        res = yield_from_price(ts, clean_price, is_clean=True, curve=curve)
    else:
        assert dirty_price is not None
        res = yield_from_price(ts, dirty_price, is_clean=False, curve=curve)

    if explain:
        console.print(format_explain_report(res))
    else:
        table = Table(title=f"Bond Valuation: {res.instrument_id}")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        table.add_row("Settlement Date", str(res.settlement_date))
        table.add_row("YTM", f"{(res.ytm_exact * 100):.6f}%")
        table.add_row("Clean Price (/100)", str(res.clean_price_rounded))
        table.add_row("Accrued Interest (/100)", str(res.accrued_rounded))
        table.add_row("Dirty Price (/100)", str(res.dirty_price_rounded))
        table.add_row("Settlement Cash", f"{res.settlement_cash_amount} {ts.currency}")
        table.add_row("Ex-Coupon", str(res.is_ex_coupon))
        console.print(table)

    risk = compute_risk_metrics(ts, ytm=res.ytm_exact, curve=curve)
    rtable = Table(title="Risk Metrics")
    rtable.add_column("Measure", style="cyan")
    rtable.add_column("Value", justify="right")
    rtable.add_row("Macaulay Duration (yrs)", f"{risk.macaulay_duration:.6f}")
    rtable.add_row("Modified Duration", f"{risk.modified_duration:.6f}")
    rtable.add_row("Convexity", f"{risk.convexity:.6f}")
    rtable.add_row("DV01 (/100 face)", f"{risk.dv01_per_100:.6f}")
    rtable.add_row(f"PV01 (face={ts.face_value})", f"{risk.pv01_cash:.4f}")
    console.print(rtable)

    if ts.embedded_options.call_schedule or ts.embedded_options.put_schedule:
        ytw = yield_to_worst(ts, res.clean_price_exact, is_clean=True, curve=curve)
        console.print(
            f"[bold yellow]Yield-to-Worst:[/bold yellow] {(ytw.yield_to_worst * 100):.4f}% "
            f"({ytw.worst_type} on {ytw.worst_date})"
        )

    if curve is not None:
        sp = compute_spread_metrics(ts, res.clean_price_exact, curve, is_clean=True)
        console.print(
            f"[bold magenta]Spreads vs Benchmark Curve:[/bold magenta] "
            f"Z-Spread = {sp.z_spread_bps:.2f} bps | G-Spread = {sp.g_spread_bps:.2f} bps"
        )


@app.command()
def risk(
    term_sheet: Path = typer.Argument(..., exists=True, help="Path to JSON/YAML term sheet"),
    ytm: str = typer.Option("0.075", "--yield", "-y", help="Decimal yield"),
    curve_file: Path = typer.Option(..., "--curve", exists=True, help="Benchmark curve JSON"),
) -> None:
    """Compute duration, convexity, DV01, Z/G-spread, and Key-Rate Durations."""
    ts = load_term_sheet(term_sheet)
    curve = _load_curve_file(curve_file)
    priced = price_from_yield(ts, ytm, curve=curve)
    sp = compute_spread_metrics(ts, priced.clean_price_exact, curve, is_clean=True)
    krd = compute_key_rate_durations(ts, curve, z_spread=sp.z_spread)

    table = Table(title=f"Key-Rate Durations: {ts.instrument_id}")
    table.add_column("Key Tenor (Y)", justify="right", style="cyan")
    table.add_column("KRD", justify="right", style="green")
    for tenor, val in krd.key_rate_durations:
        table.add_row(str(tenor), f"{val:.6f}")
    table.add_row("Sum of KRDs", f"{krd.sum_of_krds:.6f}", style="bold")
    table.add_row("Effective Duration", f"{krd.effective_duration:.6f}", style="bold")
    console.print(table)
    console.print(
        f"Z-Spread: {sp.z_spread_bps:.2f} bps | G-Spread: {sp.g_spread_bps:.2f} bps"
    )


@app.command()
def demand(
    term_sheet: Path = typer.Argument(..., exists=True, help="Path to bond TermSheet"),
    book: Path = typer.Option(..., "--book", "-b", exists=True, help="Order-book JSON file"),
    target_crore: Optional[str] = typer.Option(None, "--target-crore", "-t", help="Target Rs crore"),
) -> None:
    """Run EBP order-book clearing, demand elasticity curve, and coupon solver."""
    ts = load_term_sheet(term_sheet)
    raw_book = json.loads(book.read_text(encoding="utf-8"), parse_float=Decimal)
    tgt = Decimal(target_crore) if target_crore is not None else Decimal(str(raw_book["target_crore"]))
    issue_px = Decimal(str(raw_book.get("issue_price_pct", "100.0")))
    bids = build_order_book(ts, raw_book["bids"])
    dcurve = calibrate_demand_curve(bids)
    clearing = clear_issue(ts, bids, tgt, issue_price_pct=issue_px)

    table = Table(title=f"Primary Issuance Demand & Clearing (Target: Rs {tgt} Cr)")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right", style="green")
    table.add_row("Total Book Demand", f"Rs {clearing.total_book_crore} Cr")
    table.add_row("Oversubscription", f"{clearing.oversubscription_ratio:.2f}x")
    table.add_row("Logistic Fit R^2 / RMSE", f"{dcurve.r_squared} / {dcurve.rmse_crore} Cr")
    if clearing.discrete_clearing_yield is not None:
        table.add_row("Discrete Clearing Yield", f"{(clearing.discrete_clearing_yield * 100):.4f}%")
        table.add_row("Discrete Clearing Clean Px", f"{clearing.discrete_clearing_price_pct:.4f}")
    if clearing.recommended_coupon_at_par is not None:
        table.add_row(
            f"Clearing Coupon @ Px={issue_px}",
            f"{(clearing.recommended_coupon_at_par * 100):.4f}%",
        )
    if clearing.elasticity_at_clearing is not None:
        table.add_row(
            "Point Elasticity @ Clearing",
            f"{clearing.elasticity_at_clearing:.4f} ({clearing.regime_at_clearing})",
        )
    table.add_row("Revenue-Max Price (|eps|=1)", f"{clearing.revenue_max_price_pct:.4f}")
    table.add_row("Revenue-Max Yield", f"{(clearing.revenue_max_yield * 100):.4f}%")
    table.add_row("Revenue-Max Proceeds", f"Rs {clearing.revenue_max_proceeds_crore:.2f} Cr")
    console.print(table)


@app.command()
def demo() -> None:
    """Run the full end-to-end showcase on sample Indian market data + batch benchmark."""
    root = _SRC_DIR.parent
    data_dir = root / "data"

    gsec = load_term_sheet(data_dir / "gsec_2033.json")
    console.rule(f"[bold blue]1. {gsec.instrument_id} Sovereign Bond Valuation (--explain)[/bold blue]")
    gsec_res = price_from_yield(gsec, "0.0715")
    console.print(format_explain_report(gsec_res))

    console.rule("[bold blue]2. Indian Sovereign Curve + Amortising Step-Up NCD Risk[/bold blue]")
    curve = _load_curve_file(data_dir / "india_sovereign_curve.json")
    ncd = load_term_sheet(data_dir / "ncd_amort_stepup.yaml")
    ncd_res = price_from_yield(ncd, "0.0845", curve=curve)
    ncd_risk = compute_risk_metrics(ncd, ytm=ncd_res.ytm_exact, curve=curve)
    ncd_sp = compute_spread_metrics(ncd, ncd_res.clean_price_exact, curve, is_clean=True)
    ncd_krd = compute_key_rate_durations(ncd, curve, z_spread=ncd_sp.z_spread)
    console.print(
        f"NCD Clean/Dirty: {ncd_res.clean_price_rounded} / {ncd_res.dirty_price_rounded} | "
        f"ModDur: {ncd_risk.modified_duration:.4f} | Z-Spread: {ncd_sp.z_spread_bps:.2f} bps | "
        f"G-Spread: {ncd_sp.g_spread_bps:.2f} bps | Sum(KRD): {ncd_krd.sum_of_krds:.4f}"
    )

    console.rule("[bold blue]3. EBP Primary Issuance Demand Elasticity & Coupon Clearing[/bold blue]")
    demand(
        term_sheet=data_dir / "gsec_2033.json",
        book=data_dir / "ebp_order_book.json",
        target_crore="500",
    )

    console.rule("[bold blue]4. High-Throughput Batch Engine (100,000 Bonds)[/bold blue]")
    import time
    import numpy as np

    n_bonds = 100_000
    m = 17
    rng = np.random.default_rng(42)
    times = np.broadcast_to(np.linspace(0.5, 8.5, m), (n_bonds, m)).copy()
    cf_fp = np.repeat(rng.integers(500, 1100, size=(n_bonds, 1), dtype=np.int64) * (FP_SCALE // 20000), m, axis=1)
    cf_fp[:, -1] += 100 * FP_SCALE
    batch = BatchScheduleMatrix(
        cashflows_fp=cf_fp,
        times=times,
        accrued_fp=np.full(n_bonds, int(1.75 * FP_SCALE), dtype=np.int64),
        freqs=np.full(n_bonds, 2, dtype=np.int64),
        compounding=YieldCompounding.PERIODIC,
    )
    y_arr = rng.uniform(0.05, 0.11, size=n_bonds)
    _ = batch_price_from_yield(batch, y_arr)  # warm-up
    t0 = time.perf_counter()
    out_p = batch_price_from_yield(batch, y_arr)
    dt_p = time.perf_counter() - t0
    t1 = time.perf_counter()
    _ = batch_yield_from_price(batch, out_p.clean_fp, is_clean=True)
    dt_y = time.perf_counter() - t1
    console.print(
        f"Priced {n_bonds:,} bonds in {dt_p:.4f}s "
        f"([bold green]{(n_bonds / dt_p) * 60:,.0f} bonds/min[/bold green]) | "
        f"Solved {n_bonds:,} YTMs in {dt_y:.4f}s "
        f"([bold green]{(n_bonds / dt_y) * 60:,.0f} bonds/min[/bold green])"
    )


if __name__ == "__main__":
    app()

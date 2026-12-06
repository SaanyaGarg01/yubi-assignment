# Yubi Institutional Fixed-Income Quant & Elasticity Terminal

**Yubi Engineering Campus Challenge — Problem 1: High-Precision Bond Pricing Engine**

An institutional-grade, India-first and globally generalisable fixed-income quantitative workbench built on a deterministic `Decimal(prec=28)` reference engine paired with an `int64` fixed-point NumPy vectorised batch core (>10M–90M bonds/min).

---

## Architectural Execution Flow

1. **Term-Sheet DSL (`src/schema.py`)** validates declarative JSON/YAML contracts (rejecting `float` money via `src/rounding.py`).
2. **Calendar & Schedule Core (`calendars.py`, `daycount.py`, `schedule.py`)** generates adjusted dates, ICMA Rule 251 / ISDA year fractions, and ex-coupon flags.
3. **Dual Pricing Core**: `Decimal(prec=28)` reference engine (`pricing.py`) guarantees deterministic bit-identical outputs; `Int64` (`10^8` scale) NumPy batch engine (`batch.py`) executes vectorised pricing & YTM solving (`>7M–73M bonds/min`).
4. **Analytics & Services**: `curve.py`, `risk.py`, `demand.py`, `portfolio.py`, `conventions.py`, `xray.py`, `digital_twin.py`, `attribution.py`, `regimes.py`, `comparison.py`, `trade_ticket.py`, `autopsy.py`, `red_team.py`, `drift_observatory.py`, `reverse_solver.py`, `time_machine.py`, `challenges.py`.
5. **FastAPI + 25-Workspace Terminal (`api.py`, `src/static/`)**: Non-blocking workers, real telemetry (`observatory.py`), CSV/PDF 1.4 reports (`reporting.py`), and `Ctrl+K` Command Palette.

## One-Command Run

```bash
# Full CLI showcase + 100k-bond latency/throughput benchmark
make run

# Or directly via Python
python src/cli.py demo
python benchmarks/benchmark_pricing.py

# Launch the 25-Workspace Institutional Web Terminal
PYTHONPATH=src python -m uvicorn api:app --host 127.0.0.1 --port 8000
# Open http://127.0.0.1:8000
```

Via Docker (pinned `python:3.12.7-slim-bookworm`):

```bash
make docker-run
```

Run the full test suite (unit, edge-case, Hypothesis property-based, QuantLib differential, determinism):

```bash
python -m pytest
```

---

## 25 Institutional Terminal Workspaces (Collapsible 3-Group Sidebar + `Ctrl+K` Command Palette)

**Core Workspaces (1–7)**:
1. **Quant Command Center** (default landing dashboard with live telemetry, pricing activity, category distribution & recent events)
2. **Bond Pricing Engine** (DSL, clean/dirty/accrued, YTM/YTC/YTW, duration/convexity/DV01, Z/G/I-spreads, OAS, X-Ray KPI buttons)
3. **Yield Curve Laboratory**, **Cash Flow & Audit**, **Risk & Scenario Analysis**, **Demand & Elasticity Engine**, **Portfolio Analytics**

**Advanced Intelligence (8–19)**:
- **Bond X-Ray** (`xray.py`), **Bond Digital Twin** (`digital_twin.py`), **Convention Impact Analyzer** (`conventions.py`), **Quant Autopsy** (`autopsy.py`), **Quant Red-Team** (`red_team.py`), **Numerical Drift Observatory** (`drift_observatory.py`), **Engine Race Arena** (`engine_race.py`), **Reverse Pricing Solver** (`reverse_solver.py`), **Valuation Time Machine & Price Movement Attribution** (`time_machine.py`, `attribution.py`), **Market Regime Intelligence** (`regimes.py`), **Smart Bond Comparison** (`comparison.py`), **Smart Trade Ticket** (`trade_ticket.py`, atomic idempotent simulated OMS).

**Engineering & Reviewer Tools (20–25)**:
- **Performance Benchmark Lab**, **Numerical Validation Center**, **Quant API Playground**, **Engineering Observatory**, **Quant Challenge Arena** (6 reproducible challenges), **Institutional Reports** (CSV & pure-Python PDF 1.4).

---

## Rounding Policy (`src/rounding.py`)

- **No floating-point money**: `to_decimal` rejects Python `float`; JSON/YAML loaders parse literals directly to `Decimal`.
- **Working arithmetic**: `Decimal(prec=28)` with zero intermediate truncation inside cash-flow summations or root-finders.
- **Boundary profiles**: `INDIA_FIMMDA` (`ROUND_HALF_UP`, 4 d.p. per 100 face, 2 d.p. cash), `ICMA_EUROBOND` (`ROUND_HALF_EVEN`), `US_TREASURY` (`6` d.p.), `EXACT`.
- **Clean/Dirty reconciliation**: `clean_rounded = dirty_rounded - accrued_rounded` preserves `clean + accrued == dirty` identically after rounding.

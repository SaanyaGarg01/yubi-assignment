# Yubi Institutional Fixed-Income Quant & Elasticity Terminal

**Yubi Engineering Campus Challenge — Problem 1: High-Precision Bond Pricing Engine**

A deterministic `Decimal(prec=28)` fixed-income pricing, curve, risk, and demand-elasticity engine paired with an `int64` NumPy vectorised batch core (`>7M–73M bonds/min`). Every bond type (`fixed`, `floating`, `zero`, `tbill`, `step_up`, `step_down`, `perpetual`, `callable`/`putable`, `amortising`) is driven dynamically by a declarative JSON/YAML Term-Sheet DSL with strict boundary rounding reconciliation (`clean + accrued == dirty`).

Optional Live Web Demo: https://yubi-challenge-1-two.vercel.app *(optional showcase; all grading runs locally offline via Docker / CLI / pytest)*

---

## One-Command Execution (`< 3 min`)

```bash
# Build pinned Docker image and execute full CLI + 100k-bond benchmark pipeline end-to-end
make run
```

Local execution without Docker:

```bash
python -m pip install -r requirements.txt
make run-local   # runs `python src/cli.py demo` + `python benchmarks/benchmark_pricing.py`
```

---

## Expected Sample Output (`make run` / `python src/cli.py demo`)

```text
Sum of Cash-Flow PVs (Dirty Exact)  : 103.7179126129
Accrued Interest (Exact)            : 3.5301666667
Clean Price (Exact)                 : 100.1877459462
Reported (Clean / Accrued / Dirty)  : 100.1877 / 3.5302 / 103.7179
NCD Clean/Dirty: 100.0365 / 100.6468 | ModDur: 2.5474 | Z-Spread: 140.00 bps | Sum(KRD): 2.7608
Total Book Demand: Rs 950 Cr | Oversubscription: 1.90x | Logistic Fit R^2: 0.998632 | Clearing Coupon @ Px=100.0: 7.9802%
Priced 100,000 bonds in 0.0732s (81,938,445 bonds/min) | Solved 100,000 YTMs in 0.7989s (7,510,253 bonds/min)
```

---

## Tests, Benchmarks & Web Terminal

```bash
# Full automated test suite (205 tests: unit, edge-case, property-based, QuantLib diff, determinism)
make test
# or: python -m pytest

# Standalone latency & 100k-bond throughput benchmark
make bench
# or: python benchmarks/benchmark_pricing.py

# Optional 25-workspace interactive institutional web terminal
make ui
# Open http://127.0.0.1:8000
```

---

## Repository Layout

```text
.
├── README.md                  # Execution guide, architecture flow, sample output
├── SUBMISSION.md              # Engineering write-up (<= 800 words)
├── Dockerfile                 # Pinned python:3.12.7-slim-bookworm container
├── Makefile                   # One-command run, test, bench, and UI targets
├── pyproject.toml             # Project config, pytest root, Vercel entrypoint
├── requirements.txt           # Strictly pinned runtime dependencies (==)
├── requirements-dev.txt       # Strictly pinned test/differential dependencies (==)
├── src/                       # Modular pricing core, analytics, CLI, FastAPI & 25-workspace UI
├── tests/                     # Unit, edge-case, Hypothesis, QuantLib differential & determinism tests
├── data/                      # Sample term sheets, curve snapshots, and EBP order book
├── datasets/                  # Sample evaluation portfolio CSV
├── reports/                   # Architecture & invariant reference notes
└── benchmarks/                # Reproducible p50/p95/p99 & 100k-bond batch benchmarks
```

---

## Architectural Execution Flow & Diagrams

### Layered System Architecture

```mermaid
flowchart TD
    UI["25-Workspace Terminal UI (src/static/)"] --> API["FastAPI REST Layer (src/api.py)"]
    CLI["Rich CLI & Demo Runner (src/cli.py)"] --> CORE
    API --> SVC
    API --> OBS
    SVC --> CORE
    OBS --> CORE

    subgraph SVC["Analytics & Services (src/)"]
        S1["curve.py | risk.py | demand.py | portfolio.py"]
        S2["conventions.py | xray.py | digital_twin.py | attribution.py"]
        S3["regimes.py | comparison.py | reverse_solver.py"]
        S4["red_team.py | drift_observatory.py | engine_race.py | challenges.py"]
    end

    subgraph OBS["Governance & Simulated OMS"]
        O1["observatory.py | reporting.py (CSV & PDF 1.4)"]
        O2["autopsy.py | time_machine.py | trade_ticket.py"]
    end

    subgraph CORE["Deterministic Calculation Core"]
        DSL["schema.py + rounding.py (No float money)"]
        CAL["calendars.py + daycount.py + schedule.py"]
        DEC["pricing.py — Decimal(prec=28) Reference"]
        INT["batch.py — Int64 (10^8) NumPy Batch"]
        DSL --> CAL
        CAL --> DEC
        CAL --> INT
    end

    DATA["data/ & datasets/ (JSON/YAML/CSV)"] --> DSL
```

### Dual-Engine Valuation & Boundary Reconciliation Flow

```mermaid
flowchart LR
    IN["JSON/YAML Term Sheet + Market Quote"] --> PARSE["Strict Decimal Parse (rejects float)"]
    PARSE --> SCHED["Schedule + Day-Count + Holiday Roll"]
    SCHED --> REF["Decimal(prec=28) Exact Engine"]
    SCHED --> VEC["Int64 (1e-8) Matrix Pack -> NumPy"]
    REF --> BOUND["Boundary Rounding (clean = dirty - accrued)"]
    VEC --> PARITY["Parity Gate (|Decimal - Int64| <= 1e-6)"]
    REF --> PARITY
    BOUND --> HASH["SHA-256 Audit Snapshot + Explain Trace"]
```

1. **Term-Sheet DSL (`src/schema.py`)** validates JSON/YAML contracts (no Python `float` money via `src/rounding.py`).
2. **Schedule & Conventions (`calendars.py`, `daycount.py`, `schedule.py`)** apply holiday rolls, ICMA Rule 251 / ISDA fractions, and ex-coupon rules.
3. **Dual Pricing Core:** `Decimal(prec=28)` reference engine (`pricing.py`) + `Int64` (`10^8` scale) NumPy vectorised batch engine (`batch.py`).
4. **Analytics & Services:** `curve.py`, `risk.py`, `demand.py`, `portfolio.py`, `conventions.py`, `xray.py`, `digital_twin.py`, `attribution.py`, `regimes.py`, `comparison.py`, `trade_ticket.py`, `autopsy.py`, `red_team.py`, `drift_observatory.py`, `reverse_solver.py`, `time_machine.py`, `challenges.py`.
5. **FastAPI + CLI (`api.py`, `cli.py`, `src/static/`)**: Offline CLI, REST orchestration, and 25-workspace web terminal.

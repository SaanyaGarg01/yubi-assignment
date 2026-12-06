# Yubi Quant Platform — Architecture, Mathematical Methodology & Invariants

## 1. Layered Architecture
- **Calculation Core (`src/`)**: Pure `Decimal(prec=28)` pricing (`pricing.py`), ICMA/ISDA day-counts (`daycount.py`), schedules (`schedule.py`), calendars (`calendars.py`), curves (`curve.py`), analytical + binomial-tree risk (`risk.py`), elasticity (`demand.py`), conventions (`conventions.py`), digital twin (`digital_twin.py`), factor attribution (`attribution.py`), and `Int64` NumPy vectorised batch (`batch.py`).
- **Observability, Validation & OMS**: `observatory.py`, `autopsy.py`, `red_team.py`, `drift_observatory.py`, `engine_race.py`, `reverse_solver.py`, `time_machine.py`, `trade_ticket.py`, `challenges.py`.
- **API & UI**: `api.py` (FastAPI REST endpoints) and `src/static/` (25-workspace institutional terminal with collapsible sidebar & `Ctrl+K` command palette).

## 2. Core Financial Invariants
1. `clean_price + accrued_interest == dirty_price` (exact & rounded boundary reconciliation).
2. Discounted cash flows reconcile exactly with dirty price (`|sum(PV) - dirty_exact| < 1e-20`).
3. Zero yield produces discount factor `DF = 1`.
4. Strictly positive cash flows yield strictly monotone decreasing dirty price in yield.
5. Deterministic SHA-256 hashes across repeated identical inputs.
6. Decimal vs `Int64` batch parity bounded within `1e-6` per 100 face value (`fp_scale = 10^8`).
7. Simulated OMS prevents duplicate order creation atomically via `idempotency_key`.
8. Sequential factor attribution (`attribution.py`) reconciles clean/dirty movement within `1e-4`.

**Submission Header:** Problem 1 — High-Precision Bond Pricing Engine
**Candidate Name:** [Fill Full Name] (GitHub: `SaanyaGarg01`)
**Institution & Roll Identifier:** [Fill College Name | Roll Number]
**GitHub Repository Link:** https://github.com/SaanyaGarg01/yubi-assignment
**Target Commit Hash:** [Update with final Commit SHA before 5:00 PM IST freeze]

## 1. Problem Definition
Institutional fixed-income pricing requires exact deterministic cash-flow generation, complex day-count, holiday, stub, and ex-coupon conventions, option-adjusted risk metrics, primary-market demand elasticity, and high-throughput batch processing—while prohibiting binary floating-point drift on money and guaranteeing strict clean-plus-accrued reconciliation.

## 2. Solution Approach with Use Case
**User Flow:** (1) Define or select sovereign, corporate, T-Bill, FRB, step-up/down, amortising, callable/putable, or perpetual bonds via the declarative JSON/YAML Term-Sheet DSL (`src/schema.py`). (2) Price and compute duration, convexity, DV01, Z/G/I-spreads, and Ho-Lee OAS, or inspect every stage in **Bond X-Ray**. (3) Evaluate convention deltas (**Convention Impact Analyzer**), lifecycle timelines (**Bond Digital Twin**), inverse root-finding (**Reverse Solver**), EBP clearing coupon & demand elasticity, and simulated OMS limits (**Smart Trade Ticket**).
**Trade-Off Rationale:** Pairing a 28-digit `Decimal` reference core with an `Int64` NumPy vectorised batch core (`batch.py`) prevents float rounding drift on contracts while scaling above 7M–73M bonds/min within `1e-6` per 100 face parity.

## 3. User Interface Design
An institutional dark-navy terminal (`src/static/`) organized into a collapsible 3-group sidebar (**25 workspaces**: `Core`, `Advanced Intelligence`, `Engineering & Reviewer Tools`), defaulting to the **Quant Command Center** (live telemetry, throughput, latency, events). Features include a `Ctrl+K` Universal Command Palette, global bond search, full-screen SVG chart modal, KPI **Bond X-Ray** drawer, Quant API Playground, and 6-challenge arena.

## 4. System Architecture & Technical Approach
- **Modular Core:** Calculation primitives (`rounding.py`, `schema.py`, `calendars.py`, `daycount.py`, `schedule.py`, `pricing.py`, `batch.py`, `curve.py`, `risk.py`, `demand.py`) sit strictly below analytics (`conventions.py`, `autopsy.py`, `drift_observatory.py`, `engine_race.py`, `reverse_solver.py`, `time_machine.py`, `digital_twin.py`, `regimes.py`, `comparison.py`, `trade_ticket.py`, `attribution.py`, `challenges.py`), FastAPI (`api.py`), and PDF 1.4/CSV reports (`reporting.py`).
- **Math & Structures:** `to_decimal` rejects `float`; dirty price sums `CF_i * DF(t_i)` at `Decimal(prec=28)` with boundary-only rounding (`clean_rounded = dirty_rounded - accrued_rounded`). `batch.py` packs ragged schedules into contiguous `(N, M)` `int64` arrays (`10^8` scale) for vectorised pricing and Newton-Bisection YTM. Curves support `LOG_LINEAR_DF`, `LINEAR_ZERO`, `LINEAR_DF`, `CUBIC_SPLINE`, Nelson-Siegel, and Ho-Lee OAS; demand pairs EBP logistic calibration (`R^2=0.9986`) with `ConstantElasticityModel`.

## 5. Invariants, Concurrency & Edge Conditions
- **Invariants:** `clean + accrued == dirty` (exact/rounded), `sum(PV) == dirty_exact (< 1e-20)`, `DF(0) == 1`, monotone decreasing price in yield, SHA-256 bit-identical determinism, sequential attribution reconciliation `< 1e-4`, and `Decimal`-vs-`Int64` parity `< 1e-6`.
- **Concurrency:** Thread-safe locking on `Observatory`, `AuditHistoryStore`, `QuantAutopsyStore`, `ValuationTimeMachine`, and `SmartTradeTicketOMS` (atomic `idempotency_key` deduplication blocking concurrent duplicate fills).
- **Testing (205 pytest tests):** 120-bond `QuantLib==1.35` differential parity tests, Hypothesis property tests, ICMA Rule 251 stubs, `30E/360_ISDA` Feb termination, `-5%`/`+150%` yields, leap-year/holiday rolls, ex-coupon negative accrued, and 100Y bonds.

## 6. Empirical Benchmarks & Performance Metrics
Measured locally on Windows 10 (Python 3.11.9, NumPy 1.26.4, 8-core AMD64) via `benchmarks/benchmark_pricing.py` on pre-packed 17-period schedules:
- **`Decimal` `price_from_yield`:** p50 `961.2 µs`, p95 `1604.8 µs`, p99 `2194.6 µs`.
- **`Decimal` `yield_from_price`:** p50 `7064.0 µs`, p95 `8374.5 µs`, p99 `8834.1 µs`.
- **Naive `Decimal` loop (`2,000` bonds):** `59,263 bonds/min` (`2.0249s`).
- **`Int64` batch pricing (`100,000` bonds):** `0.0819s` mean (`73,221,773 bonds/min`, `819.4 ns/bond`, `1,235.5x` speedup).
- **`Int64` batch YTM (`100,000` bonds):** `0.7894s` (`7,600,414 bonds/min`).

## 7. Trade-Off Analysis & Scalability Limits
NumPy `float64` discounting over `int64` cash flows trades strict cross-OS bit-identity for ~1,200× speed within a `1e-6` bound; batch throughput assumes pre-packed schedules. At **10× scale** (`1M+` concurrent requests/instruments), Python JSON parsing, GIL contention, and bounded in-memory stores bottleneck; remediation is Arrow/Protobuf ingestion, multi-worker/Rust SIMD kernels, and Postgres/Redis persistence. Built-in curves/snapshots are flagged demo datasets (`is_demo_data=True`).

## 8. AI Assistance Audit Log (Mandatory)
- **Tools Used:** Antigravity / Google Gemini coding assistant for module scaffolding, UI wiring, and test generation.
- **Observed Defect & Fix:** In `src/engine_race.py`, generated code passed unrounded `float64` yields (`rng.uniform(...)`) to `Int64` batch while passing 6-decimal `Decimal(f"{y:.6f}")` yields to the `Decimal` engine, causing a `~0.5e-6 * Duration` mismatch and false `0.3%` parity. Diagnosed via unit tests and fixed with `np.round(..., 6)`, restoring `100.0%` parity (`max_abs_error <= 8.31e-09`). Similarly, `src/attribution.py` initially subtracted `accrued_change` twice; fixed to `carry_dirty` for exact reconciliation (`< 1e-6`).

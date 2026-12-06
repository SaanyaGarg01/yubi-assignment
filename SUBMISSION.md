**Submission Header:** Problem 1 — High-Precision Bond Pricing Engine
<<<<<<< HEAD
**Candidate Name:** Saanya Garg
**Institution & Roll Identifier:** VIT Bhopal University | 23BCE11295
**GitHub Repository Link:** https://github.com/SaanyaGarg01/yubi-assignment
**Target Commit Hash:** `9abe96334936b1328db30db5f219f2430ee9a439`
=======
**Candidate Name:** Saanya Garg (GitHub: `SaanyaGarg01`)
**Institution & Roll Identifier:** [VIT BHOPAL UNIVERSITY | 23BCE11295 ]
**GitHub Repository Link:** https://github.com/SaanyaGarg01/yubi-assignment
>>>>>>> d9286c205c172ccd3e6db2fd3e7db68dc69b0743

## 1. Problem Definition
Institutional fixed-income valuation demands deterministic cash-flow schedules, complex conventions (ICMA Rule 251 stubs, `30E/360_ISDA` termination, multi-centre holiday rolls, ex-coupon negative accrued), curve/option-adjusted risk analytics, primary-market demand elasticity, and million-bond/min batch throughput—while eliminating binary `float` rounding drift on monetary quantities.

## 2. Solution Approach with Use Case
- **User Workflow:** (1) Define any bond (`fixed`, `floating`, `zero`, `tbill`, `step_up`/`down`, `perpetual`, `callable`/`putable`, `amortising`) via the declarative JSON/YAML Term-Sheet DSL (`src/schema.py`). (2) Price (`clean`, `dirty`, `accrued`, YTM/YTW, duration, convexity, DV01, Z/G/I-spreads, Ho-Lee OAS) and inspect all 9 pipeline stages in **Bond X-Ray**. (3) Run **Convention Impact Analyzer**, **Bond Digital Twin** timeline repricing, **Reverse Pricing Solver** (Brent/Newton/Bisection), EBP coupon clearing + elasticity, and simulated pre-trade checks (**Smart Trade Ticket**).
- **Trade-Off Rationale:** Separating a 28-digit `Decimal` reference core from an `Int64` NumPy vectorised batch engine (`src/batch.py`) preserves legal contract precision while achieving >7M–73M bonds/min within a `1e-6` per 100 face parity bound.

## 3. User Interface Design
Built a dark-navy institutional terminal (`src/static/`) organized into a collapsible 3-group sidebar spanning **25 workspaces** (`Core`, `Advanced Intelligence`, `Engineering & Reviewer Tools`), opening on the **Quant Command Center** (live latency, throughput, success/failure, event stream). Productivity tools include a `Ctrl+K` Universal Command Palette, global bond search, full-screen SVG chart modal, KPI **Bond X-Ray** drawer, Quant API Playground, and 6-challenge arena.

## 4. System Architecture & Technical Approach
- **Formulation:** Reference valuation computes `Dirty = sum(CF_i * DF(t_i))` at `Decimal(prec=28)` (`to_decimal` rejects `float`) with boundary-only rounding (`clean_rounded = dirty_rounded - accrued_rounded`, `INDIA_FIMMDA`, `ICMA_EUROBOND`, `US_TREASURY`). Solvers converge via analytical derivative Newton-Raphson + Illinois/Brent bracketing (`|dP|<=1e-12`). Curves bootstrap `LOG_LINEAR_DF`, `LINEAR_ZERO`, `LINEAR_DF`, `CUBIC_SPLINE`, Nelson-Siegel OLS, and Ho-Lee binomial OAS; EBP demand fits a bounded logistic curve (`R^2=0.9986`) alongside `ConstantElasticityModel`.
- **Data Structures & Runtime:** Frozen dataclasses (`TermSheet`, `ZeroCurve`, `PricingResult`) ensure immutability. `batch.py` packs ragged schedules into contiguous `(N, M)` `int64` (`10^8` fixed-point) NumPy arrays for SIMD vectorised discounting without per-bond Python object allocation.

## 5. Invariants, Concurrency & Edge Conditions
- **Non-Negotiable Invariants:** `clean + accrued == dirty` (exact within 28d ULP and strictly exact after rounding), `sum(PV) == dirty_exact (<1e-20)`, `DF(0)==1`, monotone decreasing price in yield, SHA-256 bit-identical determinism, sequential attribution reconciliation `<1e-4`, and `Decimal`-vs-`Int64` parity `<1e-6`.
- **Concurrency & Safety:** Thread-safe locking across `Observatory`, `AuditHistoryStore`, `QuantAutopsyStore`, `ValuationTimeMachine`, and `SmartTradeTicketOMS` (atomic `idempotency_key` deduplication guaranteeing zero duplicate fills under concurrent submissions).
- **Edge & Adversarial Suite (205 pytest tests):** 120-bond `QuantLib==1.35` differential parity tests (`<1e-4` price, `<1e-6` yield), Hypothesis property-based fuzzing, ICMA Rule 251 stubs, Feb 29/termination dates, `-5%`/`+150%` yields, ex-coupon windows, 100Y bonds, and invalid schema rejections.

## 6. Empirical Benchmarks & Performance Metrics
Measured on Windows 10 (Python 3.11.9, NumPy 1.26.4, 8-core AMD64) via `benchmarks/benchmark_pricing.py` assuming pre-packed 17-period semi-annual schedules vs. a pure-Python `Decimal` loop baseline (`n=2,000`):
- **Single `Decimal` `price_from_yield`:** p50 `961.2 µs`, p95 `1604.8 µs`, p99 `2194.6 µs`.
- **Single `Decimal` `yield_from_price`:** p50 `7064.0 µs`, p95 `8374.5 µs`, p99 `8834.1 µs`.
- **Naive `Decimal` loop (`2,000` bonds):** `59,263 bonds/min` (`2.0249s`).
- **`Int64` batch pricing (`100,000` bonds):** `0.0819s` mean (`73,221,773 bonds/min`, `819.4 ns/bond`, `1,235.5x` speedup).
- **`Int64` batch YTM (`100,000` bonds):** `0.7894s` (`7,600,414 bonds/min`).
- **Calibration / Parity:** EBP logistic `R^2=0.9986` (`RMSE=11.17 Cr`); Drift Observatory `0` parity violations (`max_err=7.78e-09 <= 1e-6`).

## 7. Trade-Off Analysis & Scalability Limits
Using NumPy `float64` discount factors over `int64` cash flows trades strict cross-OS bit-identity for ~1,235× throughput within `1e-6` parity; batch speed assumes pre-packed schedules rather than per-tick JSON parsing. At **10× scale** (`1M+` concurrent instruments/requests), bottlenecks are Python JSON deserialization, single-process GIL contention, and in-memory bounded stores; remediation is Arrow/Protobuf batch IPC, multi-worker/Rust SIMD kernels, and Redis/PostgreSQL persistence. Built-in curves/snapshots are flagged demo datasets (`is_demo_data=True`).

## 8. AI Assistance Audit Log (Mandatory)
- **Tools Used:** Antigravity / Google Gemini coding assistant for module scaffolding, UI wiring, and test generation.
- **Observed Defects & Fixes:** (1) In `src/engine_race.py`, generated code passed unrounded `float64` yields (`rng.uniform(...)`) to `Int64` batch while passing 6-decimal `Decimal(f"{y:.6f}")` yields to `Decimal`, causing `~0.5e-6 * Duration` yield drift and a false `0.3%` parity failure; fixed via `np.round(..., 6)`, restoring `100.0%` parity (`max_abs_error <= 8.31e-09`). (2) In `src/attribution.py`, generated carry logic subtracted `accrued_change` twice; fixed to `carry_dirty` so sequential attribution reconciles within `1e-6`.

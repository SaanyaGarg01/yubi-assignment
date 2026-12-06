# Submission: Yubi Institutional Fixed-Income Quant & Elasticity Terminal

## 1. Problem Statement & Scope
Built an India-first, globally generalisable fixed-income quantitative pricing, curve, risk, portfolio, and primary-demand elasticity platform for the Yubi Engineering Campus Challenge. All instruments—sovereign G-Secs, corporate NCDs, T-Bills, FRBs, step-up/down, amortising PTCs, callable/putable issues, and AT1 perpetuals—are driven by a declarative JSON/YAML Term-Sheet DSL (`src/schema.py`) without hardcoded lookup tables.

## 2. Architecture & Modular Separation
The codebase enforces strict separation between calculation core, API orchestration, persistence/telemetry, and UI presentation under `src/`:
- **Core Math & Conventions**: `rounding.py` (28-digit `Decimal` contexts), `schema.py` (DSL validation), `calendars.py` (`IN_MUMBAI`, `IN_RBI_BANK` 2nd/4th Sat, `US_NY`, `UK_LON`, `TARGET`, custom holidays), `daycount.py` (all 7 conventions incl. Rule 251 `ACT/ACT_ICMA` stubs), and `schedule.py`.
- **Valuation & Batch**: `pricing.py` (single-bond `Decimal` pricer, safeguarded Newton + Illinois/bisection YTM, YTW, exact perpetuity closed-form, `--explain` audit rows) and `batch.py` (`int64` fixed-point `1e-8` NumPy vectorised pricer & YTM solver).
- **Curves, Risk & Elasticity**: `curve.py` (bootstrapping, `LOG_LINEAR_DF`, `LINEAR_ZERO`, `LINEAR_DF`, `CUBIC_SPLINE`, Nelson-Siegel, forward curves, residuals), `risk.py` (duration, convexity, DV01, Z/G/I-spreads, Ho-Lee binomial OAS, tent KRDs), and `demand.py` (EBP book clearing, logistic calibration, par-coupon solver, plus configurable $Q(P)=Q_0(P/P_0)^{-\varepsilon} L S$ model).
- **Platform Services & UI**: `portfolio.py`, `market_data.py`, `validation.py`, `benchmark_service.py`, `observatory.py`, `reporting.py`, `xray.py`, `digital_twin.py`, `conventions.py`, `autopsy.py`, `red_team.py`, `drift_observatory.py`, `engine_race.py`, `reverse_solver.py`, `time_machine.py`, `attribution.py`, `regimes.py`, `comparison.py`, `trade_ticket.py` (atomic idempotent OMS), `challenges.py` (6 challenges), `cli.py`, `api.py`, and `src/static/` (25-workspace sidebar terminal with `Ctrl+K` command palette).

## 3. Determinism & Rounding Policy
Monetary values never enter binary `float` arithmetic in the reference core (`to_decimal` rejects `float`; JSON/YAML loaders parse directly to `Decimal`). Solvers converge to `|ΔP| <= 1e-12` at 28-digit precision without intermediate rounding. Output rounding occurs solely at reporting boundaries (`INDIA_FIMMDA`, `ICMA_EUROBOND`, `US_TREASURY`, `EXACT`), deriving `clean = dirty_rounded - accrued_rounded` so `clean + accrued == dirty` holds after rounding. Repeated runs yield bit-identical SHA-256 hashes.

## 4. Fixed-Income Analytics & Scenario Stress
`risk.py` computes exact analytical Macaulay/Modified duration, convexity, and DV01/PV01, continuous Z-spread, sovereign G-spread, swap I-spread, tent-perturbed KRDs summing to Effective Duration, and Option-Adjusted Spread (OAS) on an arbitrage-free Ho-Lee binomial lattice calibrated via closed-form Arrow-Debreu forward induction. The Scenario Lab executes exact repricing across parallel, steepener/flattener, spread, and volatility shocks.

## 5. Price Elasticity of Demand
`demand.py` provides two complementary, clearly distinguished capabilities:
1. **Observed EBP Clearing & Logistic Calibration**: Ranks investor yield/price bids, determines uniform-price cutoff for Rs X crore, solves the exact par-clearing coupon via `pricing.py`, and fits a bounded logistic curve ($R^2 = 0.9986$ on sample book) to identify elastic vs. inelastic regions and revenue-maximising price ($|\varepsilon_P|=1$).
2. **Configurable Power-Law Simulator**: Evaluates $Q(P)=Q_0(P/P_0)^{-\varepsilon} \cdot L \cdot S$ with liquidity/stress adjustments, market-clearing price, revenue impact, and multi-elasticity scenario comparisons—explicitly tagged as modeled estimates.

## 6. Performance & Benchmarks
Measured on an 8-core AMD64 laptop (Python 3.11.9, NumPy 1.26.4) via `benchmarks/benchmark_pricing.py` and the async Benchmark Lab:
- **Single-bond `Decimal` `price_from_yield`**: p50 `955.2 µs`, p95 `1130.0 µs`, p99 `1386.2 µs`.
- **Naive `Decimal` loop (2,000 bonds)**: `63,571 bonds/min`.
- **Vectorised `int64` batch pricing (100,000 bonds × 17 periods)**: `0.0667s` mean (`90,007,840 bonds/min`, `1,415.9x` speedup).
- **Vectorised batch YTM (100,000 bonds)**: `0.6141s` (`9,770,526 bonds/min`).
Background jobs execute off the request thread with real `process_time` CPU % and `tracemalloc` peak memory tracking.

## 7. Verification & Numerical Parity
The automated `pytest` suite covers unit, edge-case, Hypothesis property-based invariants, 120-bond `QuantLib==1.35` differential tests (`< 1e-4` price, `< 1e-6` yield/accrued), and SHA-256 determinism. The in-app Validation Center runs 10 invariants, 11 adversarial edge cases, and live Decimal-vs-Int64 parity verification (`100%` pass within `1e-6` per 100 face tolerance).

## 8. Trade-offs & Limitations
- **Dual-Path Parity**: `Decimal` guarantees cross-OS bit-identity, while `batch.py` stores cash flows in `int64` (`1e-8`) and computes discounting via `float64` `np.power`, masking sub-ULP `libm` variance within the `1e-6` parity bound; 1M+/min throughput assumes pre-packed schedules rather than per-tick JSON parsing.
- **Market Data Scope**: Built-in curves and historical snapshots are clearly flagged demonstration datasets (`is_demo_data=True`); external live feeds are omitted in favor of validated CSV/JSON imports.

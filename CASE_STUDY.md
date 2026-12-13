# Case Study — Sauh: Building an Honest Hyperliquid Research & Execution System

## Situation

Retail crypto trading projects commonly start from two dangerous assumptions: that a high win-rate strategy is "safe," and that a profitable in-sample backtest proves an edge. On a small perpetual futures account ($200 starting capital, 1% risk = $2/trade), taker fees (0.045% per side, 0.09% round trip) and slippage quickly erase small reward-to-risk setups, while short exchange candle histories leave little statistical power.

## Task

Build a deterministic, auditable, rule-based research and execution system for Hyperliquid perpetuals (`BTC`, `ETH`, `SOL`, `HYPE`) that can:
1. Collect market data idempotently within exchange rate limits.
2. Backtest two classic archetypes (`donchian` trend breakout and `rsi_reversion`) without lookahead or optimistic fill bias.
3. Judge out-of-sample performance mechanically — refusing live trading whenever the data cannot support an edge.
4. Isolate real-money execution behind verifiable safety controls.

## Action

### 1. Realistic Cost Model in R Terms
- **Measured:** At base-tier taker fees (0.09% round trip, verified 2026-12-13), a 2% stop loses **0.045R** per trade to fees before slippage, and a 0.5% stop loses **0.180R** ([docs/DATA_SUFFICIENCY.md](docs/DATA_SUFFICIENCY.md)). On 5,000 `1h` bars of `SOL` (`donchian`, 146 trades), fees alone consumed **$16.93 (8.47% of starting $200 equity)** plus $1.48 in funding. On out-of-sample `BTC` `donchian` (`n = 89`), expectancy flipped from **+0.009R** at maker fees to **-0.063R** at 2 bps taker and **-0.125R** at 5 bps taker ([docs/RESULTS.md](docs/RESULTS.md)).
- **Trade-off declined:** Ignoring slippage or assuming maker fills on stop-losses to produce nicer equity curves.

### 2. Measuring Data Limits Before Buying Vendors
- **Measured:** Live queries against mainnet `/info` on 2026-12-13 confirmed the 5,000-candle cap yields **208.29 days** on `1h`, **833.17 days** on `4h` (BTC/ETH/SOL; **737.83 days** for HYPE, listed 2024-12-05), and **3.47 days** on `1m`. Detecting a true `0.10R` expectancy at `t > 1.96` (assuming `sigma = 1.2R`) requires **`n >= 554` trades** — 5 to 20× more than 208 days of `1h` produces on a single coin. Full collection of 47,053 candles and 20,160 funding rows took **301.4 s** and **3,000 weight** at **500/1,200 weight/min (41.7% of the IP budget)**.
- **Trade-off declined:** Paying for third-party historical data vendors before verifying whether simple rule-based strategies even survive basic cost and baseline tests.

### 3. Auditable Engine Verified by Property Tests
- **Measured:** A single 5,000-bar backtest runs in **73.6 ms** (`donchian`) and **21.7 ms** (`rsi_reversion`), and all 158 tests pass in **3.26 s** ([docs/QA.md](docs/QA.md)). Independent bar-by-bar equity recomputation from the trade list matches `res.equity` to **`1e-6`** across all 4 coins × 5,000 bars. Property tests enforce equity conservation, prefix-truncation no-lookahead, one-position-at-a-time, and price scale invariance (both joint price/equity linear PnL scaling and fixed-equity R-invariance).
- **Trade-off declined:** Writing a faster fully vectorized backtest whose intraday stop-before-TP, gap-fill, and liquidation-guard semantics are harder to audit and easier to break with off-by-one bugs.

### 4. Walk-Forward with Embargo, Seeded Coin-Flip Baseline, & Bonferroni Registry
- **Measured:** Parameter grids are capped at 18 (`donchian`) and 36 (`rsi_reversion`) combinations across 6 rolling OOS folds (`train=1500`, `test=500`, `embargo=48` bars). Every backtest run is persisted immutably in SQLite (`backtest_runs`, `backtest_trades`, `backtest_equity` protected by `BEFORE UPDATE`/`DELETE` triggers) and unique tested combinations per coin raise the verdict t-threshold via Bonferroni correction (`D32`: `m=1 -> 2.00`, `m=54 -> 3.31`, `m=110 -> 3.51`). Following a read-only Step 0 causal diagnostic ([docs/DIAG_STEP0.md](docs/DIAG_STEP0.md)) — which showed actual 1h cost drag was `+0.091R` to `+0.227R` (due to tight 1h `ATR%` of `0.555%–1.210%`) and `4h/1h` `ATR%` scaled `2.23×–2.70×` — we pre-registered ([docs/PREREG_4H.md](docs/PREREG_4H.md)) and ran `4h` Baseline + `H1` causal symmetric relative funding filter (`58.4 s`, SHA256 identical across runs, [docs/RESULTS_4H.md](docs/RESULTS_4H.md)).
- **Trade-off declined:** Tuning parameters on the full 5,000-bar dataset, resetting the multiple-testing counter across experiments, or quoting an in-sample Sharpe ratio.

### 5. Isolated Live Execution & Fault-Injection Drills
- **Measured:** Only `sauh/executor.py` imports `hyperliquid-python-sdk==0.24.1` (verified statically by test). Offline fault-injection drills verified: partial fills (3.25 of 5.0) size the exchange-side reduce-only stop to **3.25** and verify it resting in `open_orders()`; stop-placement failure immediately triggers a reduce-only IOC flatten; a simulated crash between entry fill and stop placement is detected on restart as `exchange_only` without auto-closing or adopting (D13); duplicate `cloid`s are deduplicated locally; and `sauh backup` atomically backed up **4,382,720 bytes** of WAL-mode SQLite with `PRAGMA integrity_check = ok`.
- **Trade-off declined:** Automatically adopting or closing unknown exchange positions on startup.

## Result

- **Out-of-sample verdicts:**
  - **`1h` ([docs/RESULTS.md](docs/RESULTS.md)):** **`not supported` across all 8 `(coin, strategy)` pairs (`edge supported = 0`)**. Step 0 ([docs/DIAG_STEP0.md](docs/DIAG_STEP0.md)) revealed that `ETH donchian`'s `+0.203R` (`n = 91`, `t = +0.42`) was driven by a single `+40.458R` trade (mean excluding top-3 trades was `-0.425R`).
  - **`4h` Baseline & `H1` ([docs/RESULTS_4H.md](docs/RESULTS_4H.md)):** Moving to `4h` cut measured fee drag to `0.014R–0.039R` (matching Step 0's projection), and 7/8 walk-forward pairs turned slightly positive, yet **`0 / 16` passed (`edge supported = 0`, max `t = +1.25` vs `t_crit = 3.51`)**. Separating the 625-day Clean Unseen window (`< 2026-05-19 UTC`) from the 208-day Overlap window showed `BTC` and `SOL` `donchian` were negative in Unseen (`-0.074R`, `-0.149R`) despite looking positive in Overlap (`+0.376R`, `+0.434R`).
- **Engineering outcome:** Live trading remains disabled by design, and the single-asset `1h/4h` milestone is closed honestly per pre-registration. All **171 tests**, `ruff`, `mypy` (21 source files), and `sauh doctor` pass cleanly. Remaining host-only and mainnet steps are tracked in [docs/ROADMAP.md](docs/ROADMAP.md).

## What Went Wrong (Real Failures & Fixes)

1. **Quoted `"false"` silently bypassed the config half of the live gate (Phase 1, D24).**
   - *How it happened:* The reference `parse_config` checked key names and numeric ranges, but not value types. Writing `confirm_live = "false"` in TOML produced a non-empty Python `str`, which is truthy and passed `cfg.confirm_live` in `live_allowed()`. Similarly, a misspelled `[rsik]` table was silently ignored.
   - *How it was found & fixed:* During Phase 1 review against Rule 6 ("reject, do not coerce"), I wrote 14 failing regression tests in `tests/test_config_strict.py` proving `confirm_live = "false"` passed the config gate, then added strict table and type checking in `sauh/config.py`.
2. **Live `candleSnapshot` returned the still-forming bar (Phase 2, D26).**
   - *How it happened:* Capturing `tests/fixtures/candleSnapshot_BTC_1h_50_2026-12-13.json` revealed that the last returned candle had `T > captured_at_ms` (an open, still-forming bar).
   - *How it was found & fixed:* Verified by `test_candle_fixture_last_bar_was_still_forming`; added `collector.drop_forming()` (`close_t < now_ms`) so incomplete candles are never written to SQLite or fed into strategies.
3. **Unverified `fundingHistory` page-size assumptions (Phase 2, F10).**
   - *How it happened:* Earlier notes conflicted on whether `fundingHistory` returned 500 or 1,038 rows per request.
   - *How it was found & fixed:* Measuring directly against live mainnet `/info` (`startTime=1672531200000` on BTC and HYPE) showed **500 rows per request** today, while `InfoClient.funding` continues to paginate by `last.time + 1` without assuming any fixed page size (D4).

# Pre-Registration: 4h Baseline & H1 Relative Funding Filter

- **Status:** Pre-registered and frozen **before** executing any `4h` backtest or `4h` walk-forward.
- **Date:** 2026-12-13 (UTC)
- **Prerequisite:** Step 0 causal diagnostic ([docs/DIAG_STEP0.md](DIAG_STEP0.md)) + 850-day funding backfill in `data/sauh.db` (0 gaps on `4h` candles, full funding coverage over the `4h` span).

---

## 1. Motivation from Step 0

Step 0 ([docs/DIAG_STEP0.md](DIAG_STEP0.md)) established three measured facts on `1h`:
1. Actual 1h OOS cost drag was **`+0.091R` to `+0.227R` per trade** (not `0.045R`), because 1h median `ATR(14)%` is only `0.555%` (BTC) to `1.210%` (HYPE).
2. Measured `median_ATR%(4h) / median_ATR%(1h)` is **`2.23×`–`2.70×`**, projecting 4h taker fee drag down to **`0.014R`–`0.036R`** at `2 × ATR`.
3. `4h` extends the calendar horizon to **833 days** (BTC/ETH/SOL, from `2024-09-01`) and **738 days** (HYPE, listed `2024-12-05`), providing ~625 unseen days prior to the `1h` window.

---

## 2. Explicit Horizon Disclosure

Keeping identical bar-count parameters on `4h` scales physical lookback horizons by `4×`:

| Strategy | Parameter | 1h physical horizon | 4h physical horizon |
|---|---|---:|---:|
| `donchian` | `entry_n = 20`, `exit_n = 10` | 20 h / 10 h | 3.33 d / 1.67 d |
| `donchian` / `rsi_reversion` | `atr_n = 14` | 14 h | 2.33 d |
| `rsi_reversion` | `trend_n = EMA(200)` | 8.33 d | 33.33 d |
| `rsi_reversion` | `max_hold = 24` | 1.00 d | 4.00 d |

This choice is frozen upfront for bar-count parity with `1h` and **will not be re-tuned after seeing `4h` results**.

---

## 3. Data Split: Clean Unseen vs Overlap

### Measured `4h` Candle & Funding Coverage Audit (2026-12-13)

Backfilled via `python -m sauh.cli collect --coins BTC,ETH,SOL,HYPE --intervals 4h --funding-days 850 --backfill-earlier-funding` (5,646 API weight in 618.6 s at 500/1,200 weight/min = 41.7% IP budget):

| Coin | `4h` bars (gaps) | `4h` span (UTC) | Funding rows | Funding span (UTC) | `4h` bar funding coverage |
|---|---:|---|---:|---|---:|
| BTC | 5,000 (0) | 2024-09-01 00:00 .. 2026-12-13 04:00 | 20,399 | 2024-08-15 10:00 .. 2026-12-13 09:00 | **100.00%** (min 4, med 4 pts/bar, 0 empty) |
| ETH | 5,000 (0) | 2024-09-01 00:00 .. 2026-12-13 04:00 | 20,399 | 2024-08-15 10:00 .. 2026-12-13 09:00 | **100.00%** (min 4, med 4 pts/bar, 0 empty) |
| SOL | 5,000 (0) | 2024-09-01 00:00 .. 2026-12-13 04:00 | 20,399 | 2024-08-15 10:00 .. 2026-12-13 09:00 | **100.00%** (min 4, med 4 pts/bar, 0 empty) |
| HYPE | 4,428 (0) | 2024-12-05 08:00 .. 2026-12-13 04:00 | 17,712 | 2024-12-05 10:00 .. 2026-12-13 09:00 | **100.00%** (min 2 on listing bar, med 4 pts/bar, 0 empty) |

To prevent reusing the 208-day `1h` window as if it were fresh out-of-sample data, every `4h` evaluation reports:
1. **Clean Unseen Window (`t < 2026-05-19 00:00 UTC`):** ~625 days (BTC/ETH/SOL, ~3,750 bars) and ~530 days (HYPE, ~3,180 bars) — never viewed during `1h` research.
2. **Overlap Window (`t >= 2026-05-19 00:00 UTC`):** 208 days (~1,250 bars) overlapping the `1h` dataset.
3. **Full `4h` Walk-Forward OOS:** rolling folds (`train=1500` bars ≈ 250 d, `test=500` bars ≈ 83 d, `embargo=48` bars = 8 d `>= max_hold=48`, `min_trades=5`, `seed=7`, 200 coin-flip reps).

---

## 4. Frozen Hypothesis Families

### Family A — Baseline `4h` (`donchian` and `rsi_reversion`)
- **Coins:** `BTC`, `ETH`, `SOL`, `HYPE`.
- **Two views:**
  1. Fixed default parameters (`donchian(20, 10, 14, 2.0)`, `rsi_reversion(14, 30/70, 200, 14, 2.0, 24)`) evaluated separately on the **Unseen** and **Overlap** windows (zero tuning).
  2. Walk-forward OOS using the exact Phase 4 grids (`donchian`: 18 combos; `rsi_reversion`: 36 combos).
- **Costs:** Base-tier taker `0.045%`, maker `0.015%`, slippage `2 bps` (baseline), plus cost sensitivity at `0 / 2 / 5 / 10 bps` taker and `2 bps` maker. Maker fees are a stress test only, never the headline assumption.

### Family B — H1: Causal Symmetric Relative Funding Filter (`4h`, default params only)
- **Causal funding feature (D2):** using only funding timestamps `<= bar.close_t`, define `funding_24h[i]` as the trailing 6-bar (`24h`) sum of per-bar funding rates (`bars.funding[i-5 : i+1].sum()`).
- **Relative rolling distribution (avoids positive-baseline short bias):** Hyperliquid's baseline interest rate is `+0.00125%/h > 0`, so a naive `funding <= 0` rule would silently suppress most long entries. Instead, compute the strictly causal 90-day (`540`-bar) rolling quartiles `q25[i]` and `q75[i]` of `funding_24h`:
  - **LONG entry allowed** iff `funding_24h[i] < q75[i]` (blocks top-25% crowded-long euphoria).
  - **SHORT entry allowed** iff `funding_24h[i] > q25[i]` (blocks bottom-25% crowded-short panic).
- **Fixed thresholds only (`q25` / `q75`, window `540` bars):** no grid search over percentile thresholds or lookback windows.
- **Mandatory diagnostic:** report `% of baseline entries filtered out` per `(coin, strategy)` alongside `n`, `mean R (±SE)`, `t-stat`, and gross-vs-net drag.

### Explicitly Excluded (Not Tested)
- **H2 (`RSI < 30` + `EMA200` + `funding <= p10`):** excluded upfront due to extreme rarity (`< 10` events/coin -> zero statistical power, wastes Bonferroni budget).
- **Cross-sectional relative strength:** excluded from this milestone because it requires a multi-asset engine (violating D1 single-asset). Deferred to a separate milestone.

---

## 5. Mechanical Verdict & Pre-Committed Decision Rules

All evaluations obey the mechanical Phase 4 + D32 verdict rule without editorializing:
- **`edge supported`** iff ALL FOUR hold on OOS trades:
  1. 95% bootstrap CI lower bound of expectancy `> 0` (`n > 0`),
  2. `t-stat > t_crit(m)` where `t_crit(m) = max(2.0, inv_cdf(1 - 0.05 / (2m)))` and `m` is the cumulative per-coin count in `tested_combinations` (never reset!),
  3. Expectancy at **5 bps** taker slippage `> 0`,
  4. Expectancy `> coin_flip_p95` (200 seeded reps, `seed=7`).
- Otherwise **`not supported`**.

**Pre-committed actions after running:**
1. **If `>= 1` `(coin, strategy)` passes all four gates AND shows positive expectancy in the Clean Unseen Window:** advance only that specific pair to the 14-day testnet soak (`risk_pct <= 0.5%`, `max_open_positions = 1`).
2. **If `0` pairs pass (all `not supported`):** accept the result plainly, keep `mode = "live"` disabled, **do not** tune parameters or add filters to rescue `donchian` / `rsi_reversion`, and close the single-asset `1h/4h` research milestone honestly.

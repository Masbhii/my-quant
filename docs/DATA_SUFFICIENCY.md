# Data Sufficiency Analysis

Measured on **2026-12-13** against Hyperliquid mainnet `/info` (`candleSnapshot` and `fundingHistory`) and computed with `sauh.metrics.wilson_interval` and Python `math` (reproducing Appendix I).

---

## 1. Measured History Available per Interval

Hyperliquid's `candleSnapshot` returns at most the **5,000 most recent candles** per `(coin, interval)`. Windowing `startTime`/`endTime` does not extend history beyond that cap.

| Interval | Theoretical cap (5,000 bars) | Measured BTC (bars / days / earliest UTC) | Measured HYPE (bars / days / earliest UTC) |
|---|---|---|---|
| `1m` | 3.47 days | 5,000 / 3.47 d / 2026-12-09 20:31 | not collected |
| `5m` | 17.36 days | 5,000 / 17.36 d / 2026-11-25 23:15 | not collected |
| `15m` | 52.08 days | 5,000 / 52.07 d / 2026-10-22 06:00 | not collected |
| `1h` | 208.33 days | 5,000 / 208.29 d / 2026-05-19 00:00 | 5,000 / 208.29 d / 2026-05-19 00:00 |
| `4h` | 833.33 days | 5,000 / 833.17 d / 2024-09-01 00:00 | 4,428 / 737.83 d / 2024-12-05 08:00 |
| `1d` | ~13.70 years | 2,308 / 2,307 d / 2020-08-19 00:00 | 739 / 738 d / 2024-12-05 00:00 |

Notes:
- ETH and SOL match BTC on `1h` (5,000 bars, 208.29 d) and `4h` (5,000 bars, 833.17 d). On `1d`, ETH has 2,308 bars (from 2020-08-19) and SOL has 2,282 bars (from 2020-09-14).
- **HYPE was listed on 2024-12-05**, so its `4h` and `1d` histories are shorter than BTC/ETH/SOL (~738 days).
- **`fundingHistory` earliest timestamps** measured on 2026-12-13: BTC starts `2023-05-12 00:00 UTC`; HYPE starts `2024-12-05 10:00 UTC`. Daily candles before May 2023 therefore have no Hyperliquid funding history.

---

## 2. How Many Independent Trades Can Each Interval Produce?

With one position at a time (D1), the upper bound on non-overlapping trades is `bars / avg_bars_between_entries`. For our two strategies (Donchian 20/10 breakout and RSI(14) reversion with 24-bar time stop):

| Interval | Covered days (BTC) | Typical trade frequency (per coin) | Rough trades over full window | Out-of-sample trades (after train/embargo split) |
|---|---|---|---|---|
| `1m` | 3.5 d | ~5–15 / day | ~20–50 | ~10–25 (single micro-regime; fee-dominated) |
| `5m` | 17.4 d | ~1–4 / day | ~20–70 | ~10–35 (single week-scale regime) |
| `15m` | 52.1 d | ~0.5–1.5 / day | ~25–75 | ~12–40 |
| `1h` | 208.3 d | ~0.2–0.6 / day (~1 every 2–5 days) | ~40–120 | ~20–60 per coin |
| `4h` | 833.2 d | ~0.05–0.15 / day (~1 every 7–20 days) | ~40–120 | ~20–60 per coin |
| `1d` | 2,307 d | ~0.01–0.03 / day (~4–12 / year) | ~25–75 | ~12–35 per coin |

Even pooling all four coins (BTC, ETH, SOL, HYPE) does **not** multiply independent samples by 4: crypto majors are strongly correlated during macro and liquidation moves, so effective independent sample size is well below `4 * n`.

---

## 3. Statistical Power Requirements

### Minimum trades to detect expectancy (`t > 1.96`, assumed per-trade std `sigma = 1.2R`)

Computed from `n = ceil((1.96 * 1.2 / E[R])^2)`:

| True expectancy `E[R]` | Minimum trades `n` | Implication for 208 days of `1h` (~40–120 trades/coin) |
|---|---|---|
| `0.05R` | 2,213 | Undetectable on a single coin or even 4 coins combined |
| `0.10R` | 554 | Undetectable on 1 coin; borderline even across 4 correlated coins |
| `0.20R` | 139 | Barely reachable on 1 coin only at high frequency; plausible pooled |
| `0.30R` | 62 | Detectable on 1 coin if the edge is unusually large |

### Win-rate uncertainty (95% Wilson interval at observed 60% win rate)

Computed with `sauh.metrics.wilson_interval(round(0.60 * n), n)`:

| Sample size `n` | Wins `k` | 95% Wilson CI |
|---|---|---|
| 30 | 18 | 42.32% – 75.41% |
| 50 | 30 | 46.18% – 72.39% |
| 100 | 60 | 50.20% – 69.06% |
| 200 | 120 | 53.08% – 66.54% |
| 400 | 240 | 55.13% – 64.68% |

A "60% win rate over 50 trades" is statistically compatible with 46.2% (a losing strategy for most reward-to-risk ratios).

### Fee drag in R (base tier: taker 0.09% RT, maker 0.03% RT)

| Stop distance | Taker round trip (`0.09% / stop`) | Maker round trip (`0.03% / stop`) |
|---|---|---|
| 0.5% | 0.180R | 0.060R |
| 1.0% | 0.090R | 0.030R |
| 2.0% | 0.045R | 0.015R |
| 3.0% | 0.030R | 0.010R |
| 5.0% | 0.018R | 0.006R |

Tight stops on `1m`–`15m` lose 0.09R–0.18R per trade to fees before slippage.

---

## 4. What Conclusions Are and Are Not Supportable

**Supportable:**
- **Rejecting bad strategies** (negative expectancy, fee-killed mean reversion, strategies that collapse at 5 bps slippage or fail to beat a coin-flip baseline).
- **Verifying mechanics**: accounting, fee/funding drag, sizing, risk guards, and whether a strategy has a *large* out-of-sample edge (`>= 0.25R–0.30R`) over the observed regime.
- **Cross-interval sanity checks**: using `1h` for trade count, `4h` (2.3 years) for multi-regime exposure, and `1d` (6.3 years on BTC/ETH/SOL) for long-cycle context.

**Not supportable:**
- **Proving a modest edge (`0.05R–0.10R`)** from 208 days of `1h` data: the sample size is too small by a factor of 5–20x.
- **Drawing any conclusion from `1m` (3.5 days) or `5m` (17.4 days)**: both are too short and dominated by taker fees.
- **Claiming regime invariance**: 208 days of `1h` data covers roughly one macro regime; HYPE's entire history is ~2 years.
- **Treating 4 coins as 4x independent samples**: BTC, ETH, SOL and HYPE share strong common crypto beta.

Because of these limits, a Phase 4 outcome of **"not supported"** (no edge found) is expected and scientifically valid.

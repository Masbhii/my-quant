# Pre-Registration: Cross-Sectional Relative Strength (4-Coin Market-Neutral, 4h)

- **Status:** Pre-registered and frozen **before** writing or executing any cross-sectional backtest.
- **Date:** 2026-12-13 (UTC)
- **Scope:** Research & testing only (no live execution). Implemented in a separate module (`sauh/xs_backtest.py`) so the single-asset engine (`sauh/backtest.py`, D1) remains untouched.

---

## 1. Motivation

Single-asset `donchian` and `rsi_reversion` on `1h` ([RESULTS.md](RESULTS.md)) and `4h` + `H1` ([RESULTS_4H.md](RESULTS_4H.md)) all scored **`not supported` (`0 / 24`)**. Cross-sectional relative strength is a structurally different hypothesis:
- Instead of predicting market direction (beta), it holds **equal-notional Long (top-1) + Short (bottom-1)** simultaneously, neutralizing common crypto beta.
- Rebalancing weekly (`Monday 00:00 UTC`) keeps turnover low and allows real `4h` funding (`100%` coverage in `data/sauh.db`) to be accounted bar-by-bar on both legs.

---

## 2. Universe, Span & Alignment

- **Coins:** `BTC`, `ETH`, `SOL`, `HYPE` (exact 4 target coins).
- **Interval:** `4h` (inner-joined on common timestamps across all 4 coins: `2024-12-05 08:00 UTC` to `2026-12-13 04:00 UTC` = `4,428` bars ≈ **738 days / ~105 weeks**, 0 gaps, 100% funding coverage).
- **Split for regime stability:**
  - **First Half:** first ~50% of rebalance periods (~1 year).
  - **Second Half:** second ~50% of rebalance periods (~1 year).

---

## 3. Execution, Sizing & Cost Conventions (No Lookahead)

- **Signal & Execution (D2):** At the close of the `4h` bar immediately preceding Monday `00:00 UTC` (i.e. Sunday `20:00 UTC` close), rank all 4 coins by strictly causal trailing return `close[i] / close[i - L] - 1`. Execute target positions at the **OPEN of Monday `00:00 UTC`** (`bar i + 1`).
- **Sizing:** `equity0 = $200.0`, `gross_leverage = 1.0` (`0.5 × equity` notional Long + `0.5 × equity` notional Short = `1.0×` gross, well within `max_leverage <= 3.0`). Sizes floored to each coin's `sz_decimals` (`BTC: 5, ETH: 4, SOL: 2, HYPE: 2`); any leg below `$10` min notional is skipped.
- **Turnover-exact costs:** Taker fee `0.045%` per side + adverse slippage `2 bps` per side charged strictly on the **traded size delta `|target_size - current_size|`** at each rebalance (unchanged holdings pay zero turnover fee).
- **Funding (D17):** Real hourly funding from `data/sauh.db` applied at every `4h` bar open across all open legs (`side * size * open * bars.funding[i]`).
- **Cost sensitivity:** Evaluated at `0, 2, 5, 10 bps` taker slippage and `2 bps` maker fee (`0.015%`).

---

## 4. Frozen Hypothesis Family (`m_xs = 6`, Zero Grid Search Beyond These)

| ID | Strategy | Lookback `L` (days / 4h bars) | Rule |
|---|---|---:|---|
| `xs_mom_7d` | Momentum | 7 d (42 bars) | Long top-1, Short bottom-1 |
| `xs_mom_14d` | Momentum | 14 d (84 bars) | Long top-1, Short bottom-1 |
| `xs_mom_30d` | Momentum | 30 d (180 bars) | Long top-1, Short bottom-1 |
| `xs_rev_7d` | Reversal | 7 d (42 bars) | Long bottom-1, Short top-1 |
| `xs_rev_14d` | Reversal | 14 d (84 bars) | Long bottom-1, Short top-1 |
| `xs_rev_30d` | Reversal | 30 d (180 bars) | Long bottom-1, Short top-1 |

---

## 5. Baselines & Mechanical Verdict Rule

- **Random-pair baseline (200 seeded reps, `seed = 7`):** Every Monday `00:00 UTC`, randomly select 1 coin to Long and 1 distinct coin to Short with identical sizing, turnover fees, slippage, and real funding.
- **Equal-weight buy-and-hold (4 coins)** reported for market beta context.
- **Mechanical Verdict (`edge supported` vs `not supported`):**
  A strategy is marked **`edge supported`** iff ALL FOUR hold on weekly net period returns:
  1. 95% bootstrap CI lower bound of mean weekly return `> 0` (`n_weeks > 0`),
  2. `t-stat > t_crit(m_xs = 6) = 2.64` (Bonferroni-adjusted for the 6 pre-registered hypotheses; we also show `t_crit` at `m = 1` for reference),
  3. Mean weekly net return at **5 bps** taker slippage `> 0`,
  4. Mean weekly net return `> random_pair_p95` (95th percentile of 200 seeded random-pair runs).
  Otherwise **`not supported`**.

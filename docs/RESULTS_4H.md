# 4h Out-of-Sample & H1 Funding Filter Evaluation Results

- **Generated deterministically by:** `python scripts/eval_4h.py` (git commit `a697a96`, seed `7`, coin-flip reps `200`)
- **Pre-registration:** [docs/PREREG_4H.md](PREREG_4H.md) (committed at `a697a96` before any `4h` run)
- **Data spans:** BTC/ETH/SOL `5000` bars (`2024-09-01 00:00 UTC` .. `2026-12-13 04:00 UTC`); HYPE `4428` bars (`2024-12-05 08:00 UTC` .. `2026-12-13 04:00 UTC`)
- **Unseen vs Overlap cutoff:** `2026-05-19 00:00 UTC` (start of the 208-day `1h` dataset)
- **Cumulative Bonferroni family (D32):** counts all unique combinations ever tested per coin in SQLite (`1h` + `4h` Baseline + `4h` H1, never reset).

---

## Family A (View 1) — Fixed Default Params: Clean Unseen vs Overlap (Zero Tuning)

Signals computed once causally on the full `4h` history, then sliced into Unseen (`t < 2026-05-19`) and Overlap (`t >= 2026-05-19`).

| Coin | Strategy | Window | Bars | n | Win rate (95% Wilson) | Mean R (±SE) | t-stat | 5bps E[R] | Drag R (fee / slip / fund) |
|---|---|---|---:|---:|---|---|---:|---:|---|
| BTC | donchian | Clean Unseen | 3750 | 112 | 28.6% [21.0%, 37.5%] | -0.074 (±0.155) | -0.48 | -0.093 | 0.037 / 0.017 / +0.016 |
| BTC | donchian | Overlap (1h) | 1250 | 38 | 26.3% [15.0%, 42.0%] | +0.376 (±0.548) | +0.69 | +0.357 | 0.039 / 0.017 / -0.004 |
| BTC | rsi_reversion | Clean Unseen | 3750 | 3 | 33.3% [6.1%, 79.2%] | -0.116 (±0.926) | -0.13 | -0.128 | 0.029 / 0.013 / -0.001 |
| BTC | rsi_reversion | Overlap (1h) | 1250 | 4 | 75.0% [30.1%, 95.4%] | +0.356 (±0.539) | +0.66 | +0.332 | 0.042 / 0.019 / -0.008 |
| ETH | donchian | Clean Unseen | 3750 | 109 | 25.7% [18.4%, 34.6%] | +0.067 (±0.193) | +0.35 | +0.054 | 0.025 / 0.011 / +0.019 |
| ETH | donchian | Overlap (1h) | 1250 | 38 | 21.1% [11.1%, 36.3%] | +0.274 (±0.605) | +0.45 | +0.260 | 0.030 / 0.013 / +0.011 |
| ETH | rsi_reversion | Clean Unseen | 3750 | 8 | 62.5% [30.6%, 86.3%] | +0.225 (±0.377) | +0.60 | +0.213 | 0.022 / 0.010 / -0.002 |
| ETH | rsi_reversion | Overlap (1h) | 1250 | 4 | 25.0% [4.6%, 69.9%] | -0.319 (±0.718) | -0.44 | -0.331 | 0.031 / 0.014 / -0.006 |
| SOL | donchian | Clean Unseen | 3750 | 127 | 31.5% [24.1%, 40.0%] | -0.149 (±0.113) | -1.32 | -0.169 | 0.020 / 0.009 / +0.014 |
| SOL | donchian | Overlap (1h) | 1250 | 36 | 27.8% [15.8%, 44.0%] | +0.434 (±0.586) | +0.74 | +0.421 | 0.026 / 0.012 / +0.012 |
| SOL | rsi_reversion | Clean Unseen | 3750 | 5 | 80.0% [37.6%, 96.4%] | +0.934 (±0.520) | +1.79 | +0.923 | 0.018 / 0.008 / +0.001 |
| SOL | rsi_reversion | Overlap (1h) | 1250 | 4 | 50.0% [15.0%, 85.0%] | +0.018 (±0.610) | +0.03 | +0.005 | 0.026 / 0.012 / -0.000 |
| HYPE | donchian | Clean Unseen | 3178 | 97 | 30.9% [22.6%, 40.7%] | +0.042 (±0.156) | +0.27 | +0.035 | 0.014 / 0.006 / +0.003 |
| HYPE | donchian | Overlap (1h) | 1250 | 43 | 30.2% [18.6%, 45.1%] | -0.095 (±0.254) | -0.37 | -0.105 | 0.019 / 0.008 / +0.004 |
| HYPE | rsi_reversion | Clean Unseen | 3178 | 2 | 0.0% [0.0%, 65.8%] | -1.022 (±0.010) | -99.97 | -1.028 | 0.018 / 0.008 / -0.001 |
| HYPE | rsi_reversion | Overlap (1h) | 1250 | 2 | 100.0% [34.2%, 100.0%] | +0.676 (±0.012) | +54.96 | +0.667 | 0.013 / 0.006 / +0.009 |

---

## Family A (View 2) — Full `4h` Walk-Forward OOS (Mechanical Verdict, D32)

Rolling folds: `train=1500` (~250 d), `test=500` (~83 d), `embargo=48` (8 d), `min_trades=5`, grids identical to `1h` (`donchian`: 18, `rsi_reversion`: 36).

| Coin | Strategy | Folds | OOS n | Combos (m) | t_crit | Win rate (95% Wilson) | Expectancy R (95% boot CI) | t-stat | PF | Max DD | 5bps E[R] | Coin-flip p95 | B&H | Verdict |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| BTC | donchian | 6 | 103 | 110 | 3.51 | 33.0% [24.7%, 42.6%] | +0.035 [-0.342, +0.562] | +0.15 | 1.04 | 18.8% | +0.002 | +0.355 | -19.4% | **not supported** |
| BTC | rsi_reversion | 6 | 18 | 110 | 3.51 | 61.1% [38.6%, 79.7%] | +0.114 [-0.348, +0.580] | +0.47 | 1.27 | 4.0% | +0.095 | +0.618 | -19.4% | **not supported** |
| ETH | donchian | 6 | 84 | 110 | 3.51 | 33.3% [24.2%, 43.9%] | +0.210 [-0.244, +0.817] | +0.78 | 1.32 | 14.7% | +0.193 | +0.834 | +6.1% | **not supported** |
| ETH | rsi_reversion | 6 | 12 | 110 | 3.51 | 50.0% [25.4%, 74.6%] | +0.303 [-0.452, +1.089] | +0.73 | 1.58 | 2.1% | +0.287 | +0.924 | +6.1% | **not supported** |
| SOL | donchian | 6 | 82 | 112 | 3.51 | 31.7% [22.6%, 42.4%] | +0.086 [-0.269, +0.555] | +0.40 | 1.17 | 13.5% | +0.072 | +0.491 | -29.0% | **not supported** |
| SOL | rsi_reversion | 6 | 37 | 112 | 3.51 | 62.2% [46.1%, 75.9%] | +0.205 [-0.113, +0.534] | +1.25 | 1.57 | 4.7% | +0.192 | +0.465 | -29.0% | **not supported** |
| HYPE | donchian | 5 | 103 | 110 | 3.51 | 30.1% [22.1%, 39.5%] | +0.043 [-0.279, +0.420] | +0.24 | 1.06 | 10.3% | +0.029 | +0.118 | +105.9% | **not supported** |
| HYPE | rsi_reversion | 5 | 32 | 110 | 3.51 | 46.9% [30.9%, 63.6%] | -0.220 [-0.507, +0.083] | -1.40 | 0.60 | 7.2% | -0.229 | +0.550 | +105.9% | **not supported** |

### Family A Cost Sensitivity (`4h` Walk-Forward OOS Expectancy in R, with `n`)

| Coin | Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |
|---|---|---:|---:|---:|---:|---:|
| BTC | donchian | +0.050 (n=103) | +0.035 (n=103) | +0.002 (n=104) | -0.036 (n=104) | +0.064 (n=103) |
| BTC | rsi_reversion | +0.127 (n=18) | +0.114 (n=18) | +0.095 (n=18) | +0.063 (n=18) | +0.139 (n=18) |
| ETH | donchian | +0.224 (n=84) | +0.210 (n=84) | +0.193 (n=84) | +0.166 (n=84) | +0.231 (n=84) |
| ETH | rsi_reversion | +0.314 (n=12) | +0.303 (n=12) | +0.287 (n=12) | +0.260 (n=12) | +0.325 (n=12) |
| SOL | donchian | +0.114 (n=81) | +0.086 (n=82) | +0.072 (n=82) | +0.051 (n=82) | +0.101 (n=82) |
| SOL | rsi_reversion | +0.213 (n=37) | +0.205 (n=37) | +0.192 (n=37) | +0.170 (n=37) | +0.220 (n=37) |
| HYPE | donchian | +0.137 (n=99) | +0.043 (n=103) | +0.029 (n=103) | +0.004 (n=103) | +0.058 (n=103) |
| HYPE | rsi_reversion | -0.214 (n=32) | -0.220 (n=32) | -0.229 (n=32) | -0.285 (n=32) | -0.208 (n=32) |

---

## Family B — H1 Causal Symmetric Relative Funding Filter (`4h`, Default Params Only)

Filter: `funding_24h` = trailing 6-bar sum; causal 540-bar (90 d) quartiles (`LONG` iff `< q75`, `SHORT` iff `> q25`). Post-warmup start = bar `545` (zero lookahead). Baseline comparison uses the identical post-warmup window.

| Coin | Strategy | Filtered % (all / L / S) | Base post-warmup E[R] (n) | H1 Unseen E[R] (±SE, n) | H1 Overlap E[R] (±SE, n) | H1 Full E[R] (95% boot CI, n) | t (t_crit) | 5bps E[R] | Coin-flip p95 | Verdict |
|---|---|---|---|---|---|---|---:|---:|---:|---|
| BTC | donchian_h1 | 28.6% (25.4% / 32.1%) | -0.014 (n=137) | -0.087 (±0.179, n=81) | +0.717 (±0.706, n=29) | +0.119 [-0.274, +0.619] (n=110) | +0.52 (3.51) | +0.099 | +0.284 | **not supported** |
| BTC | rsi_reversion_h1 | 40.0% (20.0% / 60.0%) | +0.154 (n=7) | -1.031 (±0.000, n=1) | +0.357 (±0.538, n=4) | +0.080 [-0.764, +1.025] (n=5) | +0.16 (3.51) | +0.059 | +0.563 | **not supported** |
| ETH | donchian_h1 | 42.6% (43.5% / 41.4%) | +0.152 (n=130) | -0.143 (±0.176, n=67) | +0.810 (±0.904, n=25) | +0.166 [-0.350, +0.824] (n=90) | +0.54 (3.51) | +0.153 | +0.489 | **not supported** |
| ETH | rsi_reversion_h1 | 8.7% (20.0% / 0.0%) | +0.143 (n=11) | +0.484 (±0.391, n=7) | -0.073 (±0.955, n=3) | +0.316 [-0.386, +0.980] (n=10) | +0.85 (3.51) | +0.304 | +0.682 | **not supported** |
| SOL | donchian_h1 | 40.4% (35.2% / 45.6%) | -0.004 (n=145) | -0.242 (±0.136, n=89) | +0.795 (±0.769, n=27) | -0.007 [-0.373, +0.453] (n=116) | -0.03 (3.51) | -0.030 | +0.323 | **not supported** |
| SOL | rsi_reversion_h1 | 5.3% (0.0% / 7.7%) | +0.527 (n=9) | +0.845 (±0.662, n=4) | +0.018 (±0.610, n=4) | +0.431 [-0.408, +1.196] (n=8) | +0.97 (3.51) | +0.420 | +0.578 | **not supported** |
| HYPE | donchian_h1 | 23.3% (24.4% / 22.0%) | +0.014 (n=123) | +0.150 (±0.169, n=70) | -0.048 (±0.326, n=32) | +0.090 [-0.191, +0.403] (n=102) | +0.58 (3.51) | +0.081 | +0.133 | **not supported** |
| HYPE | rsi_reversion_h1 | 40.0% (50.0% / 0.0%) | -0.173 (n=4) | -1.011 (±0.000, n=1) | +0.663 (±0.000, n=1) | -0.174 [-1.011, +0.663] (n=2) | -0.21 (3.51) | -0.183 | +0.696 | **not supported** |

---

## Pre-Committed Decision Outcome (`docs/PREREG_4H.md` Section 5)

- **Family A (`4h` Walk-Forward OOS):** `0 / 8` `edge supported`.
- **Family B (`4h` H1 Funding Filter):** `0 / 8` `edge supported`.
- **Action per pre-registration:** **Zero pairs passed (`edge supported = 0`). Keep `mode = "live"` disabled, do not tune parameters or add filters to rescue `donchian` / `rsi_reversion`, and close the single-asset `1h/4h` research milestone honestly.**

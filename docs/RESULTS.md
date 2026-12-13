# Out-of-Sample Evaluation Results

Generated deterministically by `python -m sauh.cli results` (interval=`1h`, train=1500, test=500, embargo=48, seed=7, coin-flip reps=200).

## Verdict Rule (mechanical, D19)

A `(coin, strategy)` pair is marked **`edge supported`** if and only if all four hold on out-of-sample (OOS) walk-forward trades:
1. 95% bootstrap CI lower bound of expectancy > 0 (`n > 0`).
2. `t-stat > t_crit(m)` where `t_crit(m) = max(2.0, inv_cdf(1 - 0.05 / (2m)))` (Bonferroni correction for `m` unique parameter combinations tested on that coin, D32).
3. Expectancy at **5 bps** taker slippage > 0.
4. Expectancy > 95th percentile of the 200-run seeded coin-flip baseline.

Otherwise the verdict is **`not supported`**.

## Parameter Grids (at most 36 combinations, D16)

- `donchian` (18 combinations): `{'entry_n': [15, 20, 30], 'exit_n': [5, 10], 'atr_mult': [1.5, 2.0, 2.5]}`
- `rsi_reversion` (36 combinations): `{'rsi_n': [10, 14], 'oversold': [25.0, 30.0, 35.0], 'atr_mult': [1.5, 2.0, 2.5], 'max_hold': [24, 48]}`

## Headline Out-of-Sample Table

| Coin | Strategy | Interval | OOS n | Combos (m) | t_crit | Win rate (95% Wilson) | Expectancy R (95% boot CI) | t-stat | PF | Max DD | 5bps E[R] | Coin-flip p95 | B&H | Verdict |
|---|---|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| BTC | donchian | 1h | 89 | 54 | 3.31 | 25.8% [17.9%, 35.8%] | -0.063 [-0.446, +0.413] | -0.28 | 0.89 | 17.4% | -0.125 | +0.394 | -8.5% | **not supported** |
| BTC | rsi_reversion | 1h | 29 | 54 | 3.31 | 48.3% [31.4%, 65.6%] | -0.308 [-0.633, +0.032] | -1.84 | 0.43 | 11.9% | -0.389 | +0.447 | -8.5% | **not supported** |
| ETH | donchian | 1h | 91 | 54 | 3.31 | 24.2% [16.5%, 33.9%] | +0.203 [-0.489, +1.281] | +0.42 | 1.22 | 15.7% | +0.131 | +0.471 | -11.7% | **not supported** |
| ETH | rsi_reversion | 1h | 19 | 54 | 3.31 | 47.4% [27.3%, 68.3%] | -0.309 [-0.654, +0.038] | -1.67 | 0.41 | 5.9% | -0.348 | +1.059 | -11.7% | **not supported** |
| SOL | donchian | 1h | 97 | 56 | 3.32 | 24.7% [17.2%, 34.2%] | -0.157 [-0.482, +0.242] | -0.83 | 0.76 | 25.5% | -0.193 | +0.400 | -8.6% | **not supported** |
| SOL | rsi_reversion | 1h | 16 | 56 | 3.32 | 56.2% [33.2%, 76.9%] | -0.177 [-0.607, +0.258] | -0.78 | 0.63 | 3.5% | -0.212 | +0.667 | -8.6% | **not supported** |
| HYPE | donchian | 1h | 98 | 54 | 3.31 | 22.4% [15.3%, 31.7%] | -0.065 [-0.481, +0.545] | -0.25 | 0.90 | 22.0% | -0.125 | +0.319 | +7.6% | **not supported** |
| HYPE | rsi_reversion | 1h | 18 | 54 | 3.31 | 66.7% [43.7%, 83.7%] | +0.207 [-0.255, +0.635] | +0.89 | 1.58 | 3.1% | +0.182 | +0.685 | +7.6% | **not supported** |

**Overall finding:** **No strategy passed the mechanical verdict rule (`not supported` across all tested coins and strategies).** Live trading must remain disabled.

## Cost Sensitivity (OOS Expectancy in R, with sample size `n`)

| Coin | Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |
|---|---|---:|---:|---:|---:|---:|
| BTC | donchian | -0.004 (n=88) | -0.063 (n=89) | -0.125 (n=89) | -0.225 (n=89) | +0.009 (n=89) |
| BTC | rsi_reversion | -0.254 (n=29) | -0.308 (n=29) | -0.389 (n=29) | -0.589 (n=31) | -0.203 (n=29) |
| ETH | donchian | +0.232 (n=91) | +0.203 (n=91) | +0.131 (n=92) | +0.059 (n=92) | +0.264 (n=91) |
| ETH | rsi_reversion | -0.283 (n=19) | -0.309 (n=19) | -0.348 (n=19) | -0.413 (n=19) | -0.257 (n=19) |
| SOL | donchian | -0.120 (n=96) | -0.157 (n=97) | -0.193 (n=97) | -0.254 (n=97) | -0.110 (n=97) |
| SOL | rsi_reversion | -0.153 (n=16) | -0.177 (n=16) | -0.212 (n=16) | -0.411 (n=16) | -0.129 (n=16) |
| HYPE | donchian | -0.013 (n=96) | -0.065 (n=98) | -0.125 (n=99) | -0.172 (n=99) | -0.026 (n=98) |
| HYPE | rsi_reversion | +0.224 (n=18) | +0.207 (n=18) | +0.182 (n=18) | +0.139 (n=18) | +0.239 (n=18) |

## Regime Split (24-bar causal realized volatility median, D28)

| Coin | Strategy | High-vol (trending) E[R] & n | Low-vol (ranging) E[R] & n |
|---|---|---|---|
| BTC | donchian | +0.116R (n=40, WR 25.0%) | -0.210R (n=49, WR 26.5%) |
| BTC | rsi_reversion | -0.255R (n=9, WR 55.6%) | -0.332R (n=20, WR 45.0%) |
| ETH | donchian | -0.153R (n=48, WR 22.9%) | +0.600R (n=43, WR 25.6%) |
| ETH | rsi_reversion | +0.188R (n=6, WR 66.7%) | -0.539R (n=13, WR 38.5%) |
| SOL | donchian | -0.213R (n=43, WR 25.6%) | -0.113R (n=54, WR 24.1%) |
| SOL | rsi_reversion | -0.002R (n=7, WR 71.4%) | -0.313R (n=9, WR 44.4%) |
| HYPE | donchian | +0.087R (n=51, WR 21.6%) | -0.231R (n=47, WR 23.4%) |
| HYPE | rsi_reversion | +0.214R (n=7, WR 71.4%) | +0.203R (n=11, WR 63.6%) |

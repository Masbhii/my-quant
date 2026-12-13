# Cross-Sectional Relative Strength Evaluation Results (`4h`, Market-Neutral)

- **Generated deterministically by:** `python scripts/eval_xs.py` (git commit `e635749`, seed `7`, random-pair reps `200`, read-only SQLite)
- **Pre-registration:** [docs/PREREG_XS.md](PREREG_XS.md) (committed at `e635749` before implementation)
- **Aligned universe:** `('BTC', 'ETH', 'SOL', 'HYPE')`, `4428` common `4h` bars (`2024-12-05 08:00 UTC` .. `2026-12-13 04:00 UTC`, 737.8 days, 100% real hourly funding)
- **Equal-weight Buy & Hold (4 coins):** `+45.0%` (beta reference only)
- **Mechanical verdict rule (`m_xs = 6`, Bonferroni `t_crit = 2.64`):** `edge supported` iff 95% boot CI lo > 0 AND `t > 2.64` AND `5bps > 0` AND `mean > random_pair_p95`.

## Headline Table (Weekly Net Period Returns, `equity0=$200`, `1.0x` Gross = `0.5x L + 0.5x S`)

| Strategy | Weeks n | Mean Wk% (±SE) | 95% Boot CI | t-stat (crit) | WR% | Max DD% | Total Ret% | 5bps Wk% | Rand p95% | Avg Turn | Verdict |
|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `xs_mom_7d` | 104 | +0.360% (±0.576%) | [-0.738%, +1.479%] | +0.62 (2.64) | 48.1% | 40.8% | +21.9% | +0.319% | +0.755% | 1.75x | **not supported** |
| `xs_mom_14d` | 103 | -0.203% (±0.519%) | [-1.242%, +0.802%] | -0.39 (2.64) | 48.5% | 44.2% | -29.9% | -0.238% | +0.653% | 0.87x | **not supported** |
| `xs_mom_30d` | 101 | -0.350% (±0.633%) | [-1.591%, +0.872%] | -0.55 (2.64) | 45.5% | 46.6% | -43.1% | -0.373% | +0.844% | 0.57x | **not supported** |
| `xs_rev_7d` | 104 | -0.545% (±0.576%) | [-1.671%, +0.554%] | -0.95 (2.64) | 51.0% | 61.7% | -52.9% | -0.591% | +0.755% | 0.83x | **not supported** |
| `xs_rev_14d` | 103 | +0.049% (±0.520%) | [-0.952%, +1.086%] | +0.09 (2.64) | 49.5% | 48.1% | -8.8% | +0.011% | +0.653% | 1.35x | **not supported** |
| `xs_rev_30d` | 101 | +0.250% (±0.634%) | [-0.984%, +1.492%] | +0.39 (2.64) | 53.5% | 44.2% | +5.1% | +0.230% | +0.844% | 0.75x | **not supported** |

**Overall finding:** `0 / 6` hypotheses passed (`edge supported`). **Zero hypotheses passed (`not supported` across all 6 pre-registered cross-sectional rules). Live trading remains disabled.**

## Stability Split (First Half vs Second Half) & Cost Breakdown ($)

| Strategy | First Half Wk% (±SE, n) | Second Half Wk% (±SE, n) | Fees ($) | Slippage ($) | Funding ($) |
|---|---|---|---:|---:|---:|
| `xs_mom_7d` | +0.534% (±0.987%, n=52) | +0.186% (±0.605%, n=52) | $16.40 | $7.29 | $+6.47 |
| `xs_mom_14d` | -0.728% (±0.822%, n=51) | +0.311% (±0.639%, n=52) | $8.04 | $3.57 | $+4.22 |
| `xs_mom_30d` | -0.233% (±0.976%, n=50) | -0.465% (±0.818%, n=51) | $5.22 | $2.32 | $+5.38 |
| `xs_rev_7d` | -0.705% (±0.990%, n=52) | -0.385% (±0.600%, n=52) | $7.74 | $3.44 | $-4.58 |
| `xs_rev_14d` | +0.571% (±0.824%, n=51) | -0.464% (±0.639%, n=52) | $12.49 | $5.55 | $-6.67 |
| `xs_rev_30d` | +0.138% (±0.980%, n=50) | +0.359% (±0.819%, n=51) | $6.80 | $3.02 | $-7.62 |

## Cost Sensitivity (Mean Weekly Net Return %)

| Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |
|---|---:|---:|---:|---:|---:|
| `xs_mom_7d` | +0.389% | +0.360% | +0.319% | +0.248% | +0.403% |
| `xs_mom_14d` | -0.179% | -0.203% | -0.238% | -0.299% | -0.163% |
| `xs_mom_30d` | -0.329% | -0.350% | -0.373% | -0.409% | -0.328% |
| `xs_rev_7d` | -0.518% | -0.545% | -0.591% | -0.662% | -0.507% |
| `xs_rev_14d` | +0.069% | +0.049% | +0.011% | -0.050% | +0.082% |
| `xs_rev_30d` | +0.266% | +0.250% | +0.230% | +0.191% | +0.275% |

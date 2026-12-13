# 12-Coin Cross-Sectional Relative Strength Results (`4h`, Top-3 / Bottom-3, Stage 1)

- **Generated deterministically by:** `python scripts/eval_xs_broad.py` (git commit `0e91bc2`, seed `7`, random 3-vs-3 reps `200`)
- **Pre-registration:** [docs/PREREG_XS_BROAD.md](PREREG_XS_BROAD.md) (committed at `0e91bc2` before collection or evaluation)
- **Aligned universe (12 coins):** `('BTC', 'ETH', 'SOL', 'XRP', 'NEAR', 'AAVE', 'ENA', 'STRK', 'UNI', 'DOGE', 'BNB', 'kPEPE')`, `4998` common `4h` bars (`2024-09-01 08:00 UTC` .. `2026-12-13 04:00 UTC`, 832.8 days)
- **Equal-weight Buy & Hold (12 coins):** `-35.7%` (beta reference only)
- **Stage 1 caveat:** `funding = 0` for clean screening; survivorship bias present (coins selected by 2026-12-13 volume). Any `PASS_STAGE1` requires Stage 2 real funding backfill before it can be declared `edge supported`.
- **Mechanical gate (`m = 6`, Bonferroni `t_crit = 2.64`):** 95% boot CI lo > 0 AND `t > 2.64` AND `5bps > 0` AND `mean > rand_p95`.

## Headline Table (Weekly Net Returns, `equity0=$200`, `K=3` Long + `K=3` Short = `1.0x` Gross)

| Strategy | Weeks n | Mean Wk% (±SE) | Weekly SD% | 95% Boot CI | t-stat (crit) | WR% | Max DD% | Total Ret% | 5bps Wk% | Rand p95% | Avg Turn | Verdict |
|---|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| `xs12_mom_7d` | 118 | +0.236% (±0.516%) | 5.60% | [-0.812%, +1.253%] | +0.46 (2.64) | 56.8% | 55.3% | +9.1% | +0.195% | +0.454% | 2.32x | **not supported** |
| `xs12_mom_14d` | 117 | +0.403% (±0.502%) | 5.43% | [-0.596%, +1.374%] | +0.80 (2.64) | 52.1% | 35.5% | +35.2% | +0.372% | +0.548% | 1.54x | **not supported** |
| `xs12_mom_30d` | 114 | +0.208% (±0.479%) | 5.11% | [-0.749%, +1.131%] | +0.43 (2.64) | 52.6% | 39.5% | +9.2% | +0.184% | +0.601% | 1.04x | **not supported** |
| `xs12_rev_7d` | 118 | -0.955% (±0.325%) | 3.53% | [-1.600%, -0.356%] | -2.94 (2.64) | 27.1% | 73.7% | -70.1% | -0.962% | +0.454% | 0.62x | **not supported** |
| `xs12_rev_14d` | 117 | -0.550% (±0.499%) | 5.40% | [-1.523%, +0.442%] | -1.10 (2.64) | 46.2% | 71.9% | -56.1% | -0.555% | +0.548% | 0.65x | **not supported** |
| `xs12_rev_30d` | 114 | -0.308% (±0.479%) | 5.11% | [-1.231%, +0.646%] | -0.64 (2.64) | 45.6% | 60.7% | -39.5% | -0.338% | +0.601% | 0.51x | **not supported** |

**Overall Stage 1 finding:** `0 / 6` passed Stage 1. **Zero hypotheses passed even before funding costs (`not supported` across all 6 rules). Stage 2 funding backfill is skipped per pre-registration.**

## Stability Split (First Half vs Second Half) & Costs ($)

| Strategy | First Half Wk% (±SE, n) | Second Half Wk% (±SE, n) | Fees ($) | Slippage ($) |
|---|---|---|---:|---:|
| `xs12_mom_7d` | +0.875% (±0.556%, n=59) | -0.403% (±0.865%, n=59) | $24.64 | $10.95 |
| `xs12_mom_14d` | +0.790% (±0.469%, n=58) | +0.022% (±0.885%, n=59) | $16.25 | $7.22 |
| `xs12_mom_30d` | +0.847% (±0.501%, n=57) | -0.431% (±0.813%, n=57) | $10.65 | $4.74 |
| `xs12_rev_7d` | -1.072% (±0.556%, n=59) | -0.838% (±0.340%, n=59) | $6.56 | $2.92 |
| `xs12_rev_14d` | -0.929% (±0.469%, n=58) | -0.177% (±0.878%, n=59) | $6.81 | $3.03 |
| `xs12_rev_30d` | -0.942% (±0.502%, n=57) | +0.325% (±0.811%, n=57) | $5.24 | $2.33 |

## Cost Sensitivity (Mean Weekly Net Return %)

| Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |
|---|---:|---:|---:|---:|---:|
| `xs12_mom_7d` | +0.266% | +0.236% | +0.195% | +0.131% | +0.282% |
| `xs12_mom_14d` | +0.422% | +0.403% | +0.372% | +0.312% | +0.430% |
| `xs12_mom_30d` | +0.222% | +0.208% | +0.184% | +0.145% | +0.231% |
| `xs12_rev_7d` | -0.964% | -0.955% | -0.962% | -0.953% | -0.976% |
| `xs12_rev_14d` | -0.520% | -0.550% | -0.555% | -0.943% | -0.510% |
| `xs12_rev_30d` | -0.293% | -0.308% | -0.338% | -0.375% | -0.289% |

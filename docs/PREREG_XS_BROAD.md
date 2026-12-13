# Pre-Registration: Broad 12-Coin Cross-Sectional Relative Strength (`4h`, Top-3 / Bottom-3)

- **Status:** Pre-registered and frozen **before** collecting the 9 additional coins' candles or running any 12-coin backtest.
- **Date:** 2026-12-13 (UTC)
- **Scope:** Research & testing only (no live execution). Separate research SQLite DB `data/xs_broad.db` so core `data/sauh.db` remains untouched.

---

## 1. Research Question

In our 4-coin cross-sectional test ([RESULTS_XS.md](RESULTS_XS.md)), `xs_mom_7d` returned `+0.360%/week` (`+21.9%` total over 104 weeks), but single-pair idiosyncratic volatility was too large (`SE = 0.576%/wk`, `SD ≈ 5.9%/wk`, `Max DD = 40.8%`, `t = +0.62`).

**Hypothesis:** Expanding from 4 coins (`K = 1`: 1 Long / 1 Short) to **12 liquid perps (`K = 3`: 3 Long / 3 Short, equal-notional 25% L / 25% S)** diversifies idiosyncratic risk, lowers weekly SD and Max DD, and tests whether cross-sectional momentum or reversal achieves statistical significance over **833 days (~118 weeks)**.

---

## 2. Universe Selection (Objective Liquidity Filter, Zero Return Peeking)

Selected strictly as the **top 12 non-delisted perps by 24h notional volume (`dayNtlVlm`)** from `tests/fixtures/metaAndAssetCtxs_2026-12-13.json` that have full `5,000`-bar `4h` history back to `2024-09-01 00:00 UTC`:

`BTC, ETH, SOL, XRP, NEAR, AAVE, ENA, STRK, UNI, DOGE, BNB, kPEPE`

> **Survivorship-bias disclosure (Rule 12):** Selecting today's (2026-12-13) top-volume coins introduces survivorship bias relative to September 2024 (delisted or faded coins from 2024 are absent). Any positive result here is therefore an *upper bound* and must be audited for survivorship before deployment.

---

## 3. Frozen Parameters & Two-Stage Funding Confirmation

- **Interval & Span:** `4h`, inner-joined on common timestamps (`2024-09-01 00:00 UTC` .. `2026-12-13 04:00 UTC` = ~`5,000` bars = **833 days / ~118 weeks**).
- **Rebalance:** Weekly Monday `00:00 UTC` open, ranked strictly from Sunday `20:00 UTC` close (D2).
- **Basket:** `K = 3` (Long top-3 at `+0.5/3 = +16.67%` equity each; Short bottom-3 at `-16.67%` equity each; `gross_leverage = 1.0`, `equity0 = $200`, ~$33.33/leg > `$10` minimum notional).
- **Frozen Family (`m_xs_broad = 6`, identical to `PREREG_XS.md`, Bonferroni `t_crit = 2.64`):**
  - `xs12_mom_7d` (`L=42`), `xs12_mom_14d` (`L=84`), `xs12_mom_30d` (`L=180`)
  - `xs12_rev_7d` (`L=42`), `xs12_rev_14d` (`L=84`), `xs12_rev_30d` (`L=180`)
- **Two-Stage Funding Gate:**
  - **Stage 1 (Pre-funding screening):** Full taker fees (`0.045%`/side) + slippage (`0/2/5/10 bps`) on exact delta turnover, with `funding = 0` across all 12 coins for clean apples-to-apples screening.
  - **Stage 2 (Mandatory before `edge supported`):** Any hypothesis passing all 4 gates in Stage 1 **must** have 100% real 835-day `fundingHistory` backfilled for all 12 coins and re-tested before it can be declared `edge supported`. If 0 hypotheses pass Stage 1, no hypothesis can pass with funding costs added, and we avoid ~16,200 API weight of unnecessary funding backfill.
- **Baselines & Mechanical Verdict:**
  - **Random 3-vs-3 basket baseline (200 seeded reps, `seed = 7`).**
  - **First Half vs Second Half stability split.**
  - Mechanical verdict requires ALL FOUR: 95% boot CI lo > 0, `t > 2.64`, `5 bps > 0`, and `mean > random_basket_p95` (+ Stage 2 real funding confirmation).

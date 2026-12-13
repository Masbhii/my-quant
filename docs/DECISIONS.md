# Decision Log

Each decision has a number that code, tests and reports cite. D1 to D19 come from the project brief
(section 0.5 of `MASTER_PROJECT.MD`). D20 onward were made during implementation. Changing a
decision requires a new entry that supersedes the old one; entries are never deleted.

---

## D1. Single process, single asset per backtest run, one position at a time
Keeps accounting auditable. Multi-asset is a later extension.

## D2. Signals at bar close, execution at next bar open
Removes lookahead by construction.

## D3. SQLite, WAL, composite PRIMARY KEYs, `INSERT ... ON CONFLICT DO UPDATE`
Idempotent collection; re-running never duplicates rows.

## D4. Funding pagination loops until an empty or non-advancing page
Never assumes a page size. The docs state no row cap; a 2023 recording returned 1038 rows in one
response, contradicting a "500 rows" claim. Measured in Phase 2.

## D5. Fees default: taker 0.045 percent, maker 0.015 percent (base tier)
Configurable; tiers change. Re-verified 2026-12-13 (see Verified facts, F2).

## D6. Stop and take profit in the same bar: stop wins. Gap through stop: fill at the open
Pessimistic and honest.

## D7. Position size = risk_usd / stop_distance, capped by max leverage, floored to `szDecimals`, rejected below minimum notional
Never risk more than budgeted; rounding down only.

## D8. Maintenance margin rate = 1 / (2 x maxLeverage)
Documented approximation; the backtest rejects trades whose stop lies beyond the liquidation price.
Re-verified 2026-12-13 against the docs (F5): this is exactly the documented tier-0 rule. Higher
tiers start at notional values (3M USDC or more) that this project cannot reach. Confirm per coin
from the `meta` margin tables in Phase 2.

## D9. Two-key live gate
Config `mode="live"` AND `confirm_live=true` AND env `SAUH_LIVE=1`. Default mode is `paper`. A typo
cannot spend money. Strengthened by D24 (type-strict config).

## D10. One dedicated API wallet per process; the main wallet key never touches the bot
Limits blast radius; nonce rules are per signer (F6).

## D11. Entries are IOC limit orders with a slippage band; stops are exchange-side reduce-only trigger orders placed immediately after the fill, sized to the filled amount
A crash after entry still leaves a stop on the exchange.

## D12. `schedule_cancel` (dead-man switch) refreshed every cycle; `cloid` on every order
Cancels resting orders if the bot dies; makes retries idempotent.

## D13. On every start, reconcile local state against the exchange before doing anything else
Unknown exchange positions are reported, never silently closed or adopted. Safety over convenience.

## D14. Refuse to trade if the latest closed candle is older than two intervals or data has gaps inside the lookback
Stale data is worse than no data.

## D15. Rate limiter is a token bucket in request weight per minute
Budget configurable; default 1200 per minute per IP as documented (re-verified 2026-12-13, F3);
stay below half.

## D16. Parameter search only inside walk-forward; the headline number is out-of-sample only
Anti-overfitting.

## D17. Backtest funding approximation
Sum of hourly rates inside each bar, applied at the bar-open price, for every bar in which the
position exists at the open. Error is small for hours-to-days holds.

## D18. Config validation rejects `risk_pct > 2`, `max_leverage > 5`, unknown keys and unknown coins
Fail closed. Extended by D24.

## D19. No profit claims anywhere. Reports always print sample size and confidence intervals
Credibility.

---

## D20. Repository root is the workspace directory `my-quant/`
The layout in section 0.9 shows a top-level `sauh/` folder; that folder is the repository itself.
The existing git repository lives at `my-quant/`, so the files of 0.9 sit directly under it.
`MASTER_PROJECT.MD` (the brief) stays at the root as the project specification.

## D21. Local development interpreter is Python 3.11.9; CI runs Python 3.12
The dev machine (Windows 10/11, 2026-12-13) has Python 3.11.9 and a 3.15 pre-release. 3.11 is the
declared floor (`requires-python >=3.11`), so it is a valid target; the 3.15 pre-release is not
used because wheels for numpy and pandas are not guaranteed. CI pins 3.12 (Appendix G), so both
the floor and the recommended version are exercised.

## D22. `make` is not installed on the Windows dev machine
The `Makefile` from Appendix G targets Linux: CI, the deployment host and contributors on POSIX
systems. On the Windows dev machine the gates in 0.8 are run as the same individual commands,
which is exactly what `make check` runs. No extra tool is installed to replace `make`.

## D23. New stable error code `SECRET_FOUND`
`sauh doctor` must refuse to continue when a `*PRIVATE*` or `*SECRET*` variable holding a 64-hex
value exists anywhere under the repository directory (including git-ignored files such as `.env`,
because secrets belong outside the repo). Appendix A lists no code for this, so `SECRET_FOUND` is
added. The finding reports file, line and variable name; the value is never printed (tested in
`tests/test_cli.py`).

## D24. Config values are type-checked; unknown tables are rejected (bug fix)
Found while porting Appendix B: `parse_config` validated key names and ranges but not types, and
ignored unknown top-level tables. Consequences: `confirm_live = "false"` (a quoted string) is truthy
and satisfied the config half of the live gate; `coins = "BTC"` became `('B', 'T', 'C')`; a
misspelled `[rsik]` table was silently ignored and defaults applied; a number written as a string
raised `TypeError` instead of `ConfigError`. Fix: only the tables `run`, `risk`, `limits` are
allowed, each key may appear once, and each value must have its declared type (`bool` for flags,
`int` but not `bool` for counts, `int` or `float` but not `bool` and finite for amounts, `str` for
names, list of `str` for coins). Integers are accepted for float fields and converted, the only
widening allowed. Regression tests: `tests/test_config_strict.py`, written failing before the fix.

## D25. Strict API payload validation and `marginTableId` parsing (`hl_info.py`)
Live fixtures captured on 2026-12-13 (`tests/fixtures/*_2026-12-13.json`) confirmed the field names
and types of `meta`, `candleSnapshot`, `fundingHistory` and `metaAndAssetCtxs`. Hardened
`hl_info.py` to enforce Rule 6 (reject, do not coerce): reject non-string numerics, non-finite
floats, negative volume/trades, `bool` where `int` is expected, `s`/`i`/`coin` mismatches, and
non-list error JSON. Added `AssetMeta.margin_table_id` and `parse_margin_tables` to verify D8
against live `meta.marginTables`.

## D26. Drop still-forming candles at collection time (`close_t >= now_ms`)
Live fixture `candleSnapshot_BTC_1h_50_2026-12-13.json` confirmed that `candleSnapshot` returns the
currently open bar (`T > captured_at_ms`). `collector.drop_forming` drops any candle with
`close_t >= now_ms` before upserting so SQLite stores only closed bars and strategies never see an
incomplete bar.

## D27. Collector rate-limit budget (500 weight/min) and default funding window (210 days)
Measured on 2026-12-13: `fundingHistory` currently caps responses at **500 rows per request**
(tested with `{"type": "fundingHistory", "coin": "BTC", "startTime": 1672531200000}` and same for
HYPE). `InfoClient.funding` still loops without assuming a fixed page size (D4). The collector
defaults to `500` weight/min (41.7% of the 1,200/min IP limit, strictly below half per D15) and
210 days of funding history (covering 100% of the 5,000-bar `1h` window; configurable via
`--funding-days`).

## D28. Regime split by 24-bar causal realized volatility median
Out-of-sample trades are partitioned into two halves by the strictly causal 24-bar rolling standard
deviation of 1-bar log returns (`sauh.walkforward.realized_volatility`, tested for prefix
truncation invariance). The median is computed over the OOS test bars; trades entered at
`rv >= median` go to the high-volatility (trending/active) half and `rv < median` go to the
low-volatility (ranging/quiet) half.

## D29. Walk-forward parameter grids, embargo, and coin-flip baseline
Parameter search is restricted to small grids (`donchian`: 18 combinations; `rsi_reversion`: 36
combinations, D16). Default `1h` folds use `train=1500`, `test=500`, `embargo=48` (7 OOS folds
covering 3,500 bars); `embargo` is enforced to be at least the longest allowed holding period
(`48` bars). The coin-flip baseline runs 200 seeded repetitions (`seed=7`) on the OOS span with
matched entry frequency, 50/50 direction, and identical ATR stop and exit rules.

## D30. Append-only journal state reconstruction and sticky kill switch (`journal.py`, `paper.py`)
All five operational tables (`orders`, `fills`, `positions`, `equity_snapshots`, `events`) are
strictly append-only. On startup, `PaperEngine` reconstructs open positions from the latest row
per coin in `positions` where `status='OPEN'`, restores `cash`, `peak`, `day_start_equity` and
`killed` from the latest `equity_snapshots` row (keeping the drawdown kill switch sticky across
process restarts), and skips any `(coin, bar_t)` already marked `BAR_PROCESSED` in `events` so a
mid-bar crash and restart never duplicates an entry.

## D31. Injectable `ExchangeGateway` and deterministic 16-byte `cloid` (`executor.py`)
Only `sauh/executor.py` imports `hyperliquid-python-sdk==0.24.1` (lazy-imported inside
`HyperliquidSDKGateway`, so the research/test stack runs without `[live]`). All order logic runs
against the `ExchangeGateway` protocol, enabling offline fault-injection drills. `make_cloid`
generates deterministic 16-byte hex `cloid`s (`0x` + 32 hex chars via `blake2b`), matching SDK
0.24.1 `Cloid._validate()`.

## D32. Immutable backtest run registry & Bonferroni multiple-testing correction
Every `sauh backtest` run is persisted to SQLite (`backtest_runs`, `backtest_trades`,
`backtest_equity`) with its canonical params, git commit, data range, cost config, summary,
SHA256 `data_fingerprint`, and deterministic `run_hash`. SQLite `BEFORE UPDATE` and `BEFORE DELETE`
triggers enforce immutability so old runs can never be overwritten. Unique `(coin, strategy,
interval, params)` combinations are counted per coin in `tested_combinations`. The Phase 4
verdict rule applies a Bonferroni multiple-testing correction on the t-stat gate:
`t_crit(m) = max(2.0, NormalDist().inv_cdf(1 - 0.05 / (2 * m)))` where `m` is the number of
unique parameter combinations tested on that coin (`m=1 -> 2.00`, `m=54 -> 3.31`).

## D33. Separate multi-asset cross-sectional engine (`sauh/xs_backtest.py`)
To evaluate pre-registered cross-sectional relative strength (`docs/PREREG_XS.md`) without
altering the single-asset engine (`sauh/backtest.py`, D1), multi-asset market-neutral backtesting
lives in `sauh/xs_backtest.py`. It inner-joins coins on common timestamps, executes weekly Monday
`00:00 UTC` rebalances strictly from prior bar close (D2), charges taker fees and adverse slippage
only on actual traded delta `|q_new - q_old|`, applies real bar-by-bar funding (D17), and
enforces exact equity conservation (`equity[-1] - equity0 == gross - fees - slippage - funding`).

---

## Verified external facts (re-verification of Appendix D)

Checked 2026-12-13 (UTC+7) by fetching the official pages as Markdown (`<page>.md`) from
`https://hyperliquid.gitbook.io/hyperliquid-docs/` and the PyPI JSON API. "Verified" means read on
the official page on that date. Re-check before Phase 6.

| # | Fact | Status | Source |
|---|---|---|---|
| F1 | Latest `hyperliquid-python-sdk` on PyPI is **0.24.1** (uploaded 2026-11-25T18:30 UTC); requires Python >=3.9,<4; deps eth-account, eth-utils, msgpack, requests, websocket-client. Pinned as `==0.24.1` in the `live` extra. Upstream repo `github.com/hyperliquid-dex/hyperliquid-python-sdk`; no fork is used | Verified | https://pypi.org/pypi/hyperliquid-python-sdk/json |
| F2 | Perp fees, tier 0 (14-day weighted volume up to 5M USD): taker **0.045%**, maker **0.015%**. Tier 1 (>5M): 0.040% / 0.012%. Staking discounts 5 to 40%; referral discounts apply. Spot volume counts double toward the tier | Verified | `trading/fees` |
| F3 | REST limit **1200 weight per minute per IP**. Exchange actions `1 + floor(batch_length / 40)`. Info weight 2: `l2Book, allMids, clearinghouseState, orderStatus, spotClearinghouseState, exchangeStatus`; `userRole` 60; all other documented info requests 20 (so `meta`, `metaAndAssetCtxs`, `candleSnapshot`, `fundingHistory` are 20 base). Extra weight per 20 items returned for `fundingHistory`, `userFills`, `userFillsByTime`, `userFunding`, `historicalOrders` and others; per 60 items for `candleSnapshot` | Verified | `for-developers/api/rate-limits-and-user-limits` |
| F4 | Address limits: 1 request per 1 USDC traded since inception, initial buffer 10,000; when limited one request per 10 s; cancels get `min(limit + 100000, limit * 2)`; applies to actions only. Open-order limit 1000 base (+1 per 5M USDC volume, cap 5000) | Verified | same page |
| F5 | Maintenance margin rate = initial margin rate at max leverage / 2 for each tier; `maintenance_margin = notional * rate - deduction`. Tier tables live in the `meta` response; margin table IDs below 50 mean a single tier with max leverage = ID. Mainnet tiers today: BTC 40x up to 150M then 20x; ETH 25x up to 100M then 15x; SOL 20x up to 70M then 10x; HYPE 10x up to 20M then 5x | Verified (tier values to be cross-checked with live `meta` in Phase 2) | `trading/margin-tiers`, `trading/margining`, `trading/contract-specifications` |
| F6 | Nonces: 100 highest stored per signer; must be within `(T - 2 days, T + 1 day)`; one API wallet per trading process; do not reuse deregistered or expired agent addresses (nonce state may be pruned, enabling replay). Agents are also pruned when the registering account has no funds. One unnamed and up to 3 named agents per account (+2 named per sub-account); named agent expiry at most 180 days | Verified | `for-developers/api/nonces-and-api-wallets`, `for-developers/api/exchange-endpoint` |
| F7 | Minimum order value: perps reject below **10 USD** with error `MinTradeNtl` ("Order must have minimum value of $10.") | Verified (docs). Reduce-only exemption for exact closes is claimed by third-party sites only: **unverified**, test on testnet | `for-developers/api/error-responses` |
| F8 | Can an API wallet withdraw? The docs **do not say so explicitly**. Evidence: API wallets "are only used to sign"; the exchange endpoint marks agent-signable actions with an "(agent)" variant (`agentSendAsset`, whose destination must equal the source address; staking deposit "(agent)"), and `withdraw3` has no agent variant. Inference: an API wallet cannot withdraw. **Not verified.** Keep only trading margin reachable by the API wallet and test the claim on testnet with a zero balance before Phase 6 | Inferred, not verified | `for-developers/api/exchange-endpoint`, `for-developers/api/nonces-and-api-wallets` |
| F9 | HYPE-USD is a USDC-denominated perp (oracle in USDC); BTC, ETH, SOL are USDT-denominated linear contracts margined in USDC (quanto, no FX conversion) | Verified | `trading/contract-specifications` |
| F10 | `fundingHistory` returns **500 rows per request** when querying a long range (`{"type": "fundingHistory", "coin": "BTC", "startTime": 1672531200000}` -> 500 rows, 2023-05-12T00:00Z to 2023-06-25T10:00Z; HYPE -> 500 rows, 2024-12-05T10:00Z to 2024-12-26T05:00Z). Timestamps carry small ms jitter (e.g. `.048s`) | Measured 2026-12-13 | Live mainnet `/info` |
| F11 | Live `meta` target coins: BTC `(szDecimals=5, maxLeverage=40, marginTableId=56, tier1>150M)`, ETH `(4, 25, 55, >100M)`, SOL `(2, 20, 54, >70M)`, HYPE `(2, 10, 52, >20M)`; all `onlyIsolated=False`. Confirms D8 tier-0 formula for our notional | Measured 2026-12-13 | `tests/fixtures/meta_2026-12-13.json` |
| F12 | Live `candleSnapshot` caps: `1m` 5,000 (3.47 d), `5m` 5,000 (17.36 d), `15m` 5,000 (52.07 d), `1h` 5,000 (208.29 d, all 4 coins), `4h` 5,000 (833.17 d BTC/ETH/SOL) and 4,428 (737.83 d HYPE, listed 2024-12-05), `1d` 2,308 BTC/ETH, 2,282 SOL, 739 HYPE. Last bar returned is still-forming (`T > now`) | Measured 2026-12-13 | Live mainnet `/info` & `tests/fixtures/candleSnapshot_BTC_1h_50_2026-12-13.json` |
| F13 | Installed `hyperliquid-python-sdk==0.24.1` signatures verified by `inspect`: `Exchange(wallet, base_url, account_address, timeout)`, `bulk_orders(order_requests, builder=None, grouping='na')`, `schedule_cancel(time: Optional[int])`, `bulk_cancel(cancel_requests)`, `Info(base_url, skip_ws=True)`, `frontend_open_orders(address)`, `query_order_by_cloid(user, cloid: Cloid)`, `Cloid` requires `'0x'` + 32 hex chars (16 bytes), `OrderRequest` keys `{coin, is_buy, sz, limit_px, order_type, reduce_only, cloid}` | Verified 2026-12-13 | Installed `hyperliquid-python-sdk==0.24.1` source |

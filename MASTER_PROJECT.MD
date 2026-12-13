# MASTER PROJECT — SAUH
### Rule-based Hyperliquid perpetuals research and execution system (backtest first, tiny live last)


# PART 0 — MASTER CONTEXT

## 0.1 Role and Working Agreement

You are a senior engineer and tech lead building a **portfolio-grade** project for an entry-level candidate targeting AI and Automation, backend and quant-adjacent roles. The standard is: a reviewer opens the repo and in ten minutes can see correct money math, honest statistics, safe defaults and measured claims.

Rules, numbered so you can cite them:

1. Work **phase by phase**. After each phase report in exactly this shape: **Done / Decisions made / Open issues / Next**. Do not start the next phase before the operator says so.
2. **Never invent APIs or response shapes.** Read installed package source, official docs, and **capture real fixtures** from the live API (Phase 2). Reference code in Appendix B was written against shapes seen in the official SDK's recorded cassettes (2023) and could not be run against the live API from the authoring sandbox. Treat every shape as a hypothesis until a fixture proves it.
3. **Do not change the stack** (0.4) without writing a Decision Log entry and getting the operator's approval.
4. Reference code in Appendix B is tested (Appendix C). **Port it faithfully.** If you find a bug, write a failing regression test first, then fix it, and note it in the report.
5. Typed (`mypy` clean on `sauh/`), `ruff check` and `ruff format --check` clean, tests green, before every commit.
6. Validate **all** external input (API payloads, config, CLI args). Reject, do not coerce.
7. Conventional Commits (`feat:`, `fix:`, `test:`, `docs:`, `chore:`), small commits.
8. Ambiguity is resolved by writing a numbered entry in the Decision Log (0.5) and moving on. Ask the operator only for decisions that are expensive or irreversible.
9. Prefer boring and maintainable: stdlib where it is enough, no frameworks, no clever metaprogramming.
10. **Safety is not negotiable.** No private key or API secret ever appears in code, logs, tests, fixtures, git history, error messages or chat. No real-money order is ever sent unless the two-key gate in D9 is satisfied. If unsure whether an action can move money, do not run it and ask.
11. Never claim a check passed unless you ran it and saw it pass. Never claim a backtest result you did not compute.
12. Every claim in the README and case study must trace to a test, a measurement, or a dated source. Say so in the docs.

## 0.2 Product Summary

**Sauh** (Indonesian: anchor) is a deterministic, rule-based trading system for Hyperliquid perpetual futures on **BTC, ETH, SOL and HYPE**. No LLM is involved in any decision. It does five things:

1. **Collects** candles and funding history into SQLite, idempotently, and reports gaps.
2. **Backtests** two static strategies (trend breakout; trend-filtered mean reversion) with realistic fees, slippage, funding and stop semantics.
3. **Judges honestly**: confidence intervals, walk-forward with embargo, cost sensitivity, and an explicit verdict on whether the data can support any conclusion.
4. **Paper-trades and testnet-trades** with the same signal code, reconciling against the exchange.
5. **Runs live with tiny size** only after the gates in Phase 6 pass, behind a two-key switch, a daily loss limit and a sticky drawdown kill switch.

Starting capital in the operator's plan is **USD 200**. At 1 percent risk that is 2 USD per trade, so notional is often 50 to 150 USD. The system exists to find out, cheaply and safely, whether an edge exists. A finding of "no edge" is a **valid, publishable outcome**.

### The hard parts (not the endpoints)

- **History is short.** `candleSnapshot` serves only the 5,000 most recent candles per coin and interval. That is 208 days at 1h, 833 days at 4h, about 13.7 years at 1d, 52 days at 15m, 17 days at 5m, 3.5 days at 1m. Statistical power is the central problem, not code.
- **Costs dominate high-win-rate strategies.** With a 0.09 percent taker round trip and a 2 percent stop, fees alone are 0.045R per trade. A strategy with win rate 65 percent and average win 0.55R has near-zero expectancy before fees and negative after (Appendix I).
- **Backtest realism.** Next-bar execution, stop-before-target ordering, gap fills, funding sign, and no lookahead in indicators. A single off-by-one makes a worthless strategy look brilliant.
- **Overfitting.** Parameter search on 200 days of one regime is a lottery. Walk-forward with embargo and an out-of-sample-only headline number are mandatory.
- **Live safety.** Nonces, API-wallet handling, idempotent orders (`cloid`), exchange-side reduce-only stops, a dead-man switch (`schedule_cancel`), restart reconciliation, and refusing to trade on stale data.

## 0.3 Scope

**In:** data collection (candles, funding, meta), two strategies, backtest engine, metrics, walk-forward, cost sensitivity, paper mode, testnet executor, tiny-live executor behind gates, SQLite journal, structured logging, Telegram notifications (optional, off by default), CLI, systemd unit, Docker image, CI, README, CASE_STUDY.

**Out (README "Next steps"):** multi-asset portfolio optimization, order-book-level simulation, WebSocket market-data pipeline, web dashboard, any machine learning, any LLM use, options or spot, cross-exchange arbitrage, using paid data vendors by default.

**Time budget:** about 2 to 3 weeks part-time. Phase 1 to 4 (research system) are the portfolio core and are useful even if live trading is never enabled.

## 0.4 Tech Stack (fixed) and Hosting

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.12+ (code is tested on 3.13; `requires-python >=3.11` is the floor) | Fast to write, strong numeric stack |
| Math | numpy, pandas (pandas only for reporting and CSV; engine uses numpy) | Keep the engine auditable |
| Storage | SQLite via stdlib `sqlite3`, WAL mode | No server to run on a tiny VPS; idempotent upserts on PRIMARY KEYs |
| HTTP (read-only info) | stdlib `urllib` behind an injectable transport | No dependency; trivially fakeable in tests |
| Live execution | `hyperliquid-python-sdk==<version verified in Phase 1>` (PyPI; 0.24.1 was the latest on 2026-12-13) | Official signing, nonce and order-wire code. Never re-implement signing |
| Config | TOML via stdlib `tomllib` | No dependency |
| Tests | pytest | |
| Lint and types | ruff, mypy | |
| Process | systemd unit (primary), Docker (secondary) | |

**Explicitly NOT used:** LLMs, ML libraries, ORMs, web frameworks, Redis, Postgres, Kafka, paid data vendors by default, the author's SDK fork.

**Hosting.** The bot decides on closed hourly bars and sleeps in between: CPU and RAM needs are trivial (256 MB is enough). Backtesting needs no server at all. Options, cheapest first: the operator's own computer for research and paper mode; a small VPS or home mini-PC for 24/7 paper, testnet and live. Free VPS tiers change often and some require a card or are region-limited. **Verify current terms on the provider's page at deploy time and record the date and source in Appendix D.** Do not assume any free tier exists. Never run live trading on a machine that sleeps.

## 0.5 Decision Log

| # | Decision | Reason |
|---|---|---|
| D1 | Single process, single asset per backtest run, one position at a time | Keeps accounting auditable. Multi-asset is a later extension |
| D2 | Signals computed at bar close, executed at next bar open | Removes lookahead by construction |
| D3 | SQLite, WAL, composite PRIMARY KEYs, `INSERT ... ON CONFLICT DO UPDATE` | Idempotent collection; re-running never duplicates |
| D4 | Funding pagination loops until an empty or non-advancing page; never assumes a page size | Docs state no row cap; a 2023 recording returned 1038 rows in one response, contradicting a "500 rows" claim |
| D5 | Fees default: taker 0.045 percent, maker 0.015 percent (base tier, docs copy of 2026-12-12) | Configurable; tiers change. Re-verify in Phase 1 |
| D6 | Stop and take profit in the same bar: **stop wins**. Gap through stop: fill at the open | Pessimistic and honest |
| D7 | Position size = risk_usd / stop_distance, capped by max leverage, floored to `szDecimals`, rejected below minimum notional | Never risk more than budgeted; rounding down only |
| D8 | Maintenance margin rate = 1 / (2 x maxLeverage) as a documented approximation; backtest rejects trades whose stop lies beyond the liquidation price | Verify against current docs and `meta` margin tables in Phase 2 |
| D9 | **Two-key live gate:** config `mode="live"` AND `confirm_live=true` AND env `SAUH_LIVE=1`. Default mode is `paper` | A typo cannot spend money |
| D10 | One dedicated **API wallet per process**; the main wallet key never touches the bot | Limits blast radius; nonce rules are per signer |
| D11 | Entries are IOC limit orders with a slippage band; stops are exchange-side reduce-only trigger orders placed immediately after the fill, sized to the filled amount | A crash after entry still leaves a stop on the exchange |
| D12 | `schedule_cancel` (dead-man switch) refreshed every cycle; `cloid` on every order | Cancels resting orders if the bot dies; makes retries idempotent |
| D13 | On every start: reconcile local state against the exchange before doing anything else; unknown exchange positions are **reported, never silently closed or adopted** | Safety over convenience |
| D14 | Refuse to trade if the latest closed candle is older than two intervals or data has gaps inside the lookback | Stale data is worse than no data |
| D15 | Rate limiter is a token bucket in request weight per minute, budget configurable (default 1200 per minute per IP as documented 2026-12-12; stay below half) | Docs: 1200 weight per minute per IP |
| D16 | Parameter search only inside walk-forward; the headline number is out-of-sample only | Anti-overfitting |
| D17 | Backtest funding approximation: sum of hourly rates inside each bar, applied at the bar-open price, for every bar in which the position exists at the open | Documented approximation; error is small for hours-to-days holds |
| D18 | Config validation rejects `risk_pct > 2`, `max_leverage > 5`, unknown keys and unknown coins | Fail closed |
| D19 | No profit claims anywhere. Reports always print sample size and confidence intervals | Credibility |

## 0.6 Thinking Protocol

**Before coding a phase:** restate the goal in two sentences; list the three riskiest assumptions and verify each (read source, run a command, capture a fixture); list which appendix items apply.

**While coding:** write the test first for money math, parsing and the engine; use a real SQLite file in `tmp_path` for the store; run the narrowest check first; stop on the first red and fix the cause.

**Before reporting:** run every gate in 0.8; tick each acceptance line with evidence (command output, file path, test name); never say "done" for something you did not run.

**Failure modes to avoid:** inventing response fields; trusting a third-party GitHub repo or data vendor you have not verified; tuning parameters on the full dataset and quoting the result; quoting win rate without sample size; loosening a test to make it pass; adding a dependency to avoid ten lines of code; logging a secret; running code from an unverified repo.

## 0.7 Non-Functional Requirements

- **Correctness:** money math covered by exact-number tests (Appendix C). Property tests for equity conservation and no-lookahead.
- **Resilience:** network errors retried with exponential backoff (max 30 s); a restart at any moment is safe; the system halts trading, not the process, when data is stale; kill switch is sticky.
- **Performance targets (measure and record in `docs/QA.md`, do not assert):** backtest of 5,000 bars x 1 parameter set under 1 s on the dev machine; a 36-combination walk-forward over 5,000 bars under 60 s; collector backfill for 4 coins x 1h within the rate budget.
- **Security:** secrets only via environment variables or a `chmod 600` file outside the repo; `.gitignore` covers `.env`, `*.db`, `data/`, `keys*`; a secret-scan step in CI; no secret in logs (test it); the API wallet holds only trading margin. Whether an API wallet can withdraw is **not stated in the docs read for this prompt: verify and record in Appendix D**, and keep the main account's funds off any wallet whose limits you have not verified.
- **Cost:** USD 0 for research. Live capital is capped by the operator's config, never by the code's good intentions.
- **DX:** `make test`, `make lint`, `make backtest`, one-command setup, a README a stranger can follow.

## 0.8 Gates and Definition of Done

Run all of these before every report. Replace nothing; if a command does not exist yet, it is created in Phase 1.

```
ruff check .
ruff format --check .
mypy sauh
pytest -q
python -m sauh.cli doctor        # config, DB, clock skew, rate-limit budget, no-secret check
```

A phase is **done** only when: all gates are green; each acceptance line has evidence; `docs/DECISIONS.md` reflects any new decision; the report is written in the required shape.

The **project** is done when Phase 8 acceptance is ticked, `docs/QA.md` contains measured numbers and drill results, and the README and CASE_STUDY pass the checklist in Appendix H.

## 0.9 Repository Layout

```
sauh/
  pyproject.toml          Makefile          README.md        CASE_STUDY.md
  config/sauh.example.toml
  sauh/
    __init__.py  types.py  rules.py  sizing.py  hl_info.py  store.py
    indicators.py  strategies.py  backtest.py  metrics.py  walkforward.py
    config.py  orders.py
    collector.py     cli.py           paper.py   executor.py   journal.py   notify.py
  tests/
    helpers.py  test_*.py  fixtures/   (real captured API responses, secrets scrubbed)
  scripts/capture_fixtures.py
  docs/DECISIONS.md  docs/QA.md  docs/DATA_SUFFICIENCY.md  docs/RUNBOOK.md
  deploy/sauh.service  deploy/Dockerfile  deploy/docker-compose.yml
  .github/workflows/ci.yml
```

Modules from `types.py` through `orders.py` are given and tested in Appendix B. `collector.py`, `cli.py`, `paper.py`, `executor.py`, `journal.py`, `notify.py` are yours to write in the phases below.

---
# PHASES

## PHASE 1 — Scaffold, tooling, CI, decision record

**Goal.** A repo where `make test` and CI run green on day one, with the reference code ported and its tests passing, before any new feature.

**Tasks**
1. Create the layout in 0.9. Copy every file of Appendix B and Appendix C verbatim. Add `tests/__init__.py`.
2. `pyproject.toml` as in Appendix B. Add `Makefile` targets: `setup`, `test`, `lint`, `types`, `check` (all gates), `backtest`.
3. Verify and record in `docs/DECISIONS.md` and Appendix D, with date and URL: current PyPI version of `hyperliquid-python-sdk` (pin it; do not use any fork); current base-tier perp fees; the rate-limit page; minimum order value; whether API wallets can withdraw; maintenance-margin formula and margin tiers.
4. `.gitignore`, `.env.example` (variable names only), `pre-commit` optional. Add a CI secret scan (for example `gitleaks`) and the workflow in Appendix G.
5. Write `docs/DECISIONS.md` from section 0.5, one heading per decision.
6. `python -m sauh.cli doctor` stub that prints Python version, SQLite version, and refuses to continue if any `*PRIVATE*` or `*SECRET*` variable looks like a 64-hex key in the **repo** (never print its value).

**Acceptance (evidence required)**
- [ ] `make check` green locally; paste the pytest summary line (expect at least the 65 tests of Appendix C).
- [ ] CI run green on the default branch (link the run).
- [ ] `docs/DECISIONS.md` has D1 to D19 plus the verified facts with dates.
- [ ] `git log` shows no secret; secret scan step present in CI.
- [ ] No dependency on the author's SDK fork anywhere (`grep -ri masbhii .` returns nothing outside docs).

## PHASE 2 — Data layer: real fixtures, collector, gap report

**Goal.** A SQLite database with real candles and funding for BTC, ETH, SOL, HYPE, and proof that the parsers match the live API.

**Tasks**
1. `scripts/capture_fixtures.py`: call `meta`, `candleSnapshot` (one coin, 1h, 50 bars), `fundingHistory` (one coin, 200 hours), and `metaAndAssetCtxs` against mainnet **read-only `/info`** (no key needed). Save raw JSON into `tests/fixtures/` with the capture date in the filename. Never include account data.
2. Add tests that parse those fixtures with `parse_candle`, `parse_funding`, `parse_meta`. **If a fixture disagrees with Appendix B (field names, types, string versus number), fix the parser, write the discrepancy in `docs/DECISIONS.md`, and report it.**
3. Measure and record: how many rows `fundingHistory` returns for a long start time (this settles the page-size question); the actual earliest candle available per interval (should be 5,000 bars back); the `szDecimals` and `maxLeverage` of each target coin; the margin tiers.
4. `collector.py`: `backfill(coin, interval)` (one candleSnapshot of the full cap, upsert), `update(coin, interval)` (from `latest_time`), `backfill_funding(coin)` (paginated), always through `RateLimiter`. Never write the **still-forming** last candle as final: drop any candle whose `close_t` is later than now, or store it and rely on the upsert to finalize it (D3), but never feed it to a strategy.
5. CLI: `sauh collect --coins BTC,ETH,SOL,HYPE --intervals 1h,4h,1d`, `sauh gaps`, `sauh doctor`.
6. `docs/DATA_SUFFICIENCY.md`: for each interval the covered days and the number of independent trades a strategy could produce; the minimum trades for a given effect size (Appendix I table); an explicit statement of what conclusions are and are not supportable.

**Acceptance**
- [ ] Fixtures committed; parser tests green against them.
- [ ] Running `sauh collect` twice leaves row counts unchanged (idempotency), shown by a count query before and after.
- [ ] `sauh gaps` prints zero gaps for 1h on all four coins, or lists them.
- [ ] Measured `fundingHistory` page behaviour recorded, with the request used.
- [ ] Rate-limit budget used by a full backfill is computed and below half the budget.

## PHASE 3 — Strategies and backtest engine

**Goal.** A trustworthy engine. Trust comes from tests, not from results.

**Tasks**
1. Port `indicators.py`, `strategies.py`, `backtest.py` and their tests. Do **not** change semantics listed at the top of `backtest.py` without a Decision Log entry.
2. `bars_from_db(coin, interval)` that builds `Bars` and the per-bar funding sum (use `numpy.searchsorted` on funding times; funding at time `t` belongs to the bar whose `[open, close_t]` contains it). Add a test with hand-computed numbers.
3. Add independent cross-checks on real data: recompute equity from the trade list; compare against the engine's equity series; they must agree to 1e-6.
4. Add a hand-verifiable scenario test for each of: stop, gap, TP, time stop, signal exit, funding, short, below-min-notional, liquidation guard (these exist; extend with one scenario built from real fixture bars).
5. Property tests (already present): equity conservation, no-lookahead, one position at a time. Add: **shifting every price by a constant factor must scale PnL linearly** (position sizes are risk-based, so R-multiples must be identical).

**Acceptance**
- [ ] All Appendix C engine tests green; new tests green.
- [ ] A written one-page `docs/ENGINE.md` listing every execution convention (copy the top docstring of `backtest.py` and add anything you changed).
- [ ] Scale-invariance test passes.

## PHASE 4 — Honest evaluation: metrics, walk-forward, cost sensitivity, verdict

**Goal.** A report that tells the truth, including "no edge found".

**Tasks**
1. Port `metrics.py`, `walkforward.py`. CLI: `sauh backtest --strategy donchian|rsi_reversion --coin SOL --interval 1h` printing trades, win rate **with Wilson interval**, expectancy in R **with bootstrap interval**, t-stat, profit factor, max drawdown, exposure, fee and funding share, longest losing streak.
2. `sauh walkforward` with `make_folds(train, test, embargo)`; the embargo must be at least the longest holding time you allow. Parameter grid is small (at most 36 combinations) and listed in the report.
3. **Cost sensitivity:** rerun the out-of-sample trades with slippage 0, 2, 5, 10 bps and with taker versus maker fees; plot or tabulate expectancy. A strategy that dies at 5 bps is not a strategy.
4. **Regime split:** report results separately for trending versus ranging halves (define by realized volatility or ADX in a Decision Log entry), and for each coin.
5. **Baselines:** buy-and-hold and a coin-flip entry with the same exits and sizing (seeded, 200 repetitions). The strategy must beat the coin-flip distribution, not merely be positive.
6. `docs/RESULTS.md`: a table of out-of-sample results per coin, per strategy, each with n, interval and a verdict column using the rule: **"edge supported" requires lower bound of the expectancy interval above 0 AND t-stat above 2 AND survives 5 bps slippage AND beats the coin-flip 95th percentile. Otherwise "not supported".**

**Acceptance**
- [ ] `RESULTS.md` produced from a single command, deterministic (seeded) and reproducible: running it twice yields identical numbers.
- [ ] Every number in the report has its sample size next to it.
- [ ] The verdict rule is applied mechanically; the report does not editorialize past it.
- [ ] If no strategy passes, the report says so plainly. Do not tune until something passes.

## PHASE 5 — Risk layer, config, paper trading

**Goal.** The same signal code runs on live data with simulated fills, and the risk guard is exercised.

**Tasks**
1. Wire `config.py` and `sizing.RiskGuard` into a `paper.py` loop: wake shortly after each bar closes, fetch the newest closed candle(s), update the DB, compute signals on the stored history, decide, simulate the fill at the next bar's open (use the first available mid after the open plus slippage), journal everything.
2. `journal.py`: SQLite tables `orders`, `fills`, `positions`, `equity_snapshots`, `events` (kill switch, stale data, reconcile results), append-only.
3. Stale-data refusal (D14) and the restart test: kill the process mid-bar, restart, and the state must be identical (no duplicate entry).
4. Daily report CLI (`sauh report --day`) in Indonesian, with the same sample-size discipline.

**Acceptance**
- [ ] Paper mode ran continuously for at least 7 days on the target host (record start and end times and the number of cycles); zero unhandled exceptions, or each one explained.
- [ ] A forced restart drill and a forced network-outage drill (block the host for 10 minutes) recorded in `docs/QA.md`.
- [ ] Guard drills: simulated daily loss limit and drawdown kill switch both fire and the kill switch stays on across restart.

## PHASE 6 — Testnet executor, then tiny live behind gates

**Goal.** Place and manage real orders safely, first on testnet, then with a tiny live size.

**Tasks**
1. `executor.py` wraps the official SDK (`Exchange`, `Info`) **only here**. Read the installed SDK source for signatures; do not rely on this prompt for exact parameter names. Facts observed in the SDK at v0.19.0: `bulk_orders` signs with grouping `na`; trigger orders use `{"trigger": {"triggerPx", "isMarket", "tpsl"}}`; `schedule_cancel(time)` and `set_expires_after` exist; `OrderRequest` keys are `coin, is_buy, sz, limit_px, order_type, reduce_only, cloid`. Re-verify on the pinned version.
2. Flow per signal: `plan_entry` -> `entry_order` (IOC) -> read the **actual filled size and average price** from the response or user fills -> `protective_orders` sized to the filled amount -> verify the stop is resting (query open orders) -> journal. If the stop placement fails, **flatten immediately** with a reduce-only IOC order and raise an alert.
3. Refresh `schedule_cancel` every cycle (a few minutes ahead). Use `cloid` for every order so a retried request cannot double-fill. Respect the nonce rules: one API wallet per process; do not share it with another bot; do not reuse the address of a deregistered agent.
4. Startup `reconcile(local, exchange)`: act only on `local_only` (record the exchange-side close, find out from fills whether it was a stop, TP or liquidation) and report everything else to the operator. Never auto-close or auto-adopt an `exchange_only` position.
5. Testnet: run the full flow for at least 14 days. Measure slippage (fill versus signal reference) and compare with the backtest assumption; record the distribution.
6. Live gate checklist (all must be true, evidence linked): Phase 4 verdict is "edge supported" for at least one strategy and coin, or the operator explicitly accepts a research-only run with a USD loss cap; 14 testnet days clean; measured slippage within the backtest assumption plus 50 percent; kill switch and daily limit drills passed on testnet; the operator has set `confirm_live=true` and exported `SAUH_LIVE=1`; position size capped so that a total loss of the live allocation is acceptable to the operator.
7. First live week: single coin, `risk_pct` at most 0.5, `max_open_positions=1`.

**Acceptance**
- [ ] Testnet run log with order, fill, stop-resting verification and exit for at least 20 round trips (or all that the strategy produced, with the count stated).
- [ ] Drill: kill the process after entry fill and before the stop is placed (fault injection); on restart the position is detected and handled per D13. Recorded.
- [ ] Drill: send the same `cloid` twice; the second is rejected or deduplicated. Recorded.
- [ ] A test proving the live path refuses to run without both keys (D9) and that no secret appears in logs.
- [ ] Live is enabled only if the gate checklist is fully ticked. Otherwise this phase ends at testnet and that is a valid completion.

## PHASE 7 — Operations: monitoring, notifications, drift checks

**Goal.** You know when something is wrong without watching a terminal.

**Tasks**
1. Structured JSON logging with a redaction filter; test that a fake secret passed through the logger is masked.
2. `notify.py`: optional Telegram sender (token from env). Messages in Indonesian: entry, exit with R, daily summary, kill switch, stale data, reconcile mismatch. Notification failure must never crash trading.
3. Heartbeat: write a timestamp to the DB each cycle; `sauh doctor --heartbeat` and a systemd `WatchdogSec` or an external check alerts if it is stale.
4. **Drift report:** compare live (or testnet) trade statistics to the backtest distribution (slippage, fee, win rate interval, average R). Flag when live falls outside the backtest interval after enough trades. This is the honest feedback loop.
5. `docs/RUNBOOK.md`: how to stop trading, how to flatten, how to rotate the API wallet, what each alert means.

**Acceptance**
- [ ] Redaction test green. Heartbeat alert triggered by a real stopped process, recorded.
- [ ] RUNBOOK covers: flatten now, restart safely, rotate wallet, restore DB from backup.
- [ ] Nightly SQLite backup (`.backup` API or `VACUUM INTO`) with a restore drill recorded.

## PHASE 8 — Deployment, QA with numbers, README, case study

**Goal.** Reproducible deployment and credible documentation.

**Tasks**
1. `deploy/sauh.service` and `Dockerfile` (Appendix G). Deploy to the chosen host; record the host spec, OS and date. Verify the free-hosting claim you used at deploy time (Appendix D) or state the real cost.
2. `docs/QA.md`: measured numbers only. Backtest runtime, walk-forward runtime, memory (RSS) of the daemon after 24 h, CPU idle percentage, API weight used per day, DB size growth per week, collector backfill duration, drill results with timestamps.
3. README (outline in Appendix F), with a 60-second quick start that works on a clean machine (try it on one).
4. `CASE_STUDY.md` (STAR, Appendix F), including at least one real thing that went wrong and how it was found.
5. Tag `v1.0.0`; GitHub release notes list what is verified and what is not.

**Acceptance**
- [ ] A person other than the author follows the README on a clean machine and reaches a passing `make check` and a first backtest (record the time taken).
- [ ] QA.md contains the numbers listed above, each with how it was measured.
- [ ] Appendix H checklist ticked line by line in the PR description.
- [ ] README states clearly: results, sample sizes, what is not verified, risk disclaimer, no performance promises.

---
# APPENDICES

## Appendix A — CLI and module contract

There is no HTTP API. The contract is the CLI (you implement `cli.py` with `argparse`; exit code 0 on success, 2 on usage or validation error, 1 on runtime failure; operator-facing text in Indonesian, machine output with `--json`).

| Command | Purpose | Phase |
|---|---|---|
| `sauh doctor [--heartbeat]` | environment, config, DB, clock skew, budget, secret scan | 1, 7 |
| `sauh collect --coins --intervals [--testnet]` | backfill and update candles and funding | 2 |
| `sauh gaps [--coin --interval]` | list missing bars | 2 |
| `sauh backtest --strategy --coin --interval [--params k=v,...] [--json]` | single backtest with full summary | 4 |
| `sauh walkforward --strategy --coin --interval --train --test --embargo` | out-of-sample evaluation | 4 |
| `sauh results` | regenerate `docs/RESULTS.md` deterministically | 4 |
| `sauh run --config path` | the daemon (paper, testnet or live by config) | 5, 6 |
| `sauh report --day [YYYY-MM-DD]` | Indonesian daily report | 5, 7 |
| `sauh flatten --confirm` | close everything reduce-only and cancel orders | 6 |
| `sauh drift` | live versus backtest comparison | 7 |

**Error codes** (stable strings in `--json` output and logs): `CONFIG_INVALID`, `DATA_STALE`, `DATA_GAP`, `RATE_LIMITED`, `API_FAILED`, `PARSE_FAILED`, `RISK_BLOCKED`, `KILL_SWITCH`, `LIVE_NOT_CONFIRMED`, `RECONCILE_MISMATCH`, `STOP_PLACEMENT_FAILED`.

**Module contract** (all pure unless stated): `rules` (rounding, liquidation), `sizing` (size and RiskGuard), `hl_info` (read-only I/O, injectable transport), `store` (SQLite I/O), `indicators`, `strategies` (return `Signals`), `backtest` (engine), `metrics`, `walkforward`, `config`, `orders` (pure planning, no SDK import), `executor` (the **only** module importing the SDK and the only one allowed to send orders).

---

## Appendix B — Reference implementation (tested)

Everything below passed the tests in Appendix C on Python 3.13 with numpy 2.5 and pandas 3.0 (pandas is not even imported by the engine). `ruff check`, `ruff format --check` and `mypy sauh` were clean. **Not covered by any test here:** `executor.py` (not provided), `collector.py`, `cli.py`, anything that talks to the real API, and `urllib_transport`.

**`pyproject.toml`**

```toml
[project]
name = "sauh"
version = "0.1.0"
description = "Rule-based Hyperliquid perp research and execution system (backtest first)"
requires-python = ">=3.11"
dependencies = ["numpy>=2.0", "pandas>=2.2"]

[project.optional-dependencies]
live = ["hyperliquid-python-sdk==0.24.1"]
dev = ["pytest>=8", "ruff>=0.6", "mypy>=1.10"]

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools]
packages = ["sauh"]

[tool.ruff]
line-length = 100
target-version = "py311"

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP"]

[tool.ruff.lint.per-file-ignores]
"tests/*" = ["E741"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
```

**`sauh/__init__.py`**

```python
"""Sauh: rule-based Hyperliquid perp research and execution system."""

__version__ = "0.1.0"
```

**`sauh/types.py`**

```python
"""Plain data types shared by the data, backtest and execution layers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Candle:
    """One closed OHLCV bar. `t` is the open time and `close_t` the close time, both in ms."""

    coin: str
    interval: str
    t: int
    close_t: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: int


@dataclass(frozen=True, slots=True)
class FundingPoint:
    """One hourly funding observation. `rate` is the fraction paid for that hour."""

    coin: str
    time: int
    rate: float
    premium: float


@dataclass(frozen=True, slots=True)
class AssetMeta:
    name: str
    sz_decimals: int
    max_leverage: int
    only_isolated: bool = False
```

**`sauh/rules.py`**

```python
"""Exchange rules that are pure math: tick/size rounding, margin, liquidation price.

Source for the rounding rules: examples/rounding.py in hyperliquid-python-sdk
(prices: at most 5 significant figures and at most 6 - szDecimals decimals for perps;
integer prices are always allowed; sizes: at most szDecimals decimals).
"""

from __future__ import annotations

import math

PERP_MAX_DECIMALS = 6


def round_price(px: float, sz_decimals: int) -> float:
    """Round a perp price to a value the exchange accepts."""
    if not math.isfinite(px) or px <= 0:
        raise ValueError(f"invalid price {px!r}")
    if px > 100_000:
        return float(round(px))
    return round(float(f"{px:.5g}"), PERP_MAX_DECIMALS - sz_decimals)


def floor_size(sz: float, sz_decimals: int) -> float:
    """Round a size DOWN so that the risk actually taken never exceeds the risk budget."""
    if not math.isfinite(sz) or sz < 0:
        raise ValueError(f"invalid size {sz!r}")
    q = 10**sz_decimals
    return math.floor(sz * q + 1e-9) / q


def maintenance_margin_rate(max_leverage: float) -> float:
    """Maintenance margin is half of the initial margin fraction at max leverage.

    Verify against the current docs and `meta` before relying on it: tiers exist for large sizes.
    """
    if max_leverage <= 0:
        raise ValueError("max_leverage must be positive")
    return 1.0 / (2.0 * max_leverage)


def liquidation_price(entry_px: float, side: int, leverage: float, mmr: float) -> float | None:
    """Isolated-margin liquidation price. side: +1 long, -1 short.

    Long : equity = margin + q (p - p0) hits mmr * q * p  =>  p = p0 (1 - 1/L) / (1 - mmr)
    Short: equity = margin + q (p0 - p) hits mmr * q * p  =>  p = p0 (1 + 1/L) / (1 + mmr)
    Returns None when the position cannot be liquidated from below (long with L <= 1).
    """
    if side not in (1, -1):
        raise ValueError("side must be +1 or -1")
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    if side == 1:
        px = entry_px * (1.0 - 1.0 / leverage) / (1.0 - mmr)
        return px if px > 0 else None
    return entry_px * (1.0 + 1.0 / leverage) / (1.0 + mmr)


def meets_min_notional(size: float, px: float, min_notional: float = 10.0) -> bool:
    """Minimum order value. The 10 USD default is unverified: confirm on the exchange."""
    return size * px >= min_notional
```

**`sauh/sizing.py`**

```python
"""Position sizing and portfolio-level risk guards (pure, deterministic, no I/O)."""

from __future__ import annotations

from dataclasses import dataclass

from .rules import floor_size

DAY_MS = 86_400_000


@dataclass(frozen=True, slots=True)
class SizeResult:
    ok: bool
    reason: str
    size: float = 0.0
    notional: float = 0.0
    leverage: float = 0.0
    risk_usd: float = 0.0


def position_size(
    equity: float,
    risk_pct: float,
    entry_px: float,
    stop_px: float,
    max_leverage: float,
    sz_decimals: int,
    min_notional: float = 10.0,
) -> SizeResult:
    """Size a position so that hitting the stop loses at most `risk_pct` of equity."""
    if equity <= 0:
        return SizeResult(False, "no_equity")
    stop_dist = abs(entry_px - stop_px)
    if entry_px <= 0 or stop_px <= 0 or stop_dist <= 0:
        return SizeResult(False, "bad_stop")
    risk_budget = equity * risk_pct / 100.0
    raw = risk_budget / stop_dist
    raw = min(raw, equity * max_leverage / entry_px)  # leverage cap
    size = floor_size(raw, sz_decimals)
    if size <= 0:
        return SizeResult(False, "size_zero")
    notional = size * entry_px
    if notional < min_notional:
        return SizeResult(False, "below_min_notional")
    return SizeResult(True, "ok", size, notional, notional / equity, size * stop_dist)


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_open_positions: int = 2
    daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 15.0


class RiskGuard:
    """Blocks new entries after a daily loss, too many positions, or a drawdown kill switch.

    `on_equity` must be called every cycle with the account equity so the daily baseline is
    taken at the first observation of each UTC day. The kill switch is sticky: only a human
    restarting the process with a fresh guard clears it.
    """

    def __init__(self, limits: RiskLimits, start_equity: float) -> None:
        self.limits = limits
        self.peak = start_equity
        self.day: int | None = None
        self.day_start_equity = start_equity
        self.killed = False

    def on_equity(self, now_ms: int, equity: float) -> None:
        day = now_ms // DAY_MS
        if day != self.day:
            self.day = day
            self.day_start_equity = equity
        self.peak = max(self.peak, equity)
        if (
            self.peak > 0
            and (self.peak - equity) / self.peak * 100.0 >= self.limits.max_drawdown_pct
        ):
            self.killed = True

    def allow_entry(self, now_ms: int, equity: float, open_positions: int) -> tuple[bool, str]:
        self.on_equity(now_ms, equity)
        if self.killed:
            return False, "kill_switch"
        if open_positions >= self.limits.max_open_positions:
            return False, "max_positions"
        lost = (self.day_start_equity - equity) / self.day_start_equity * 100.0
        if lost >= self.limits.daily_loss_pct:
            return False, "daily_loss_limit"
        return True, "ok"
```

**`sauh/hl_info.py`**

```python
"""Read-only Hyperliquid /info client with strict parsing, rate limiting and safe pagination.

Transport is injectable so every code path is testable offline. The default transport uses
urllib from the standard library. Response shapes below were taken from the official SDK's
recorded cassettes; the agent MUST still capture fresh fixtures from the live API.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from .types import AssetMeta, Candle, FundingPoint

MAINNET_URL = "https://api.hyperliquid.xyz"
TESTNET_URL = "https://api.hyperliquid-testnet.xyz"
HOUR_MS = 3_600_000
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": HOUR_MS,
    "4h": 4 * HOUR_MS,
    "1d": 24 * HOUR_MS,
}
CANDLE_CAP = 5000  # candleSnapshot only serves the most recent 5000 candles per coin/interval

Transport = Callable[[dict[str, Any]], Any]


class ParseError(ValueError):
    pass


def parse_candle(raw: dict[str, Any], coin: str, interval: str) -> Candle:
    """Numerics arrive as strings except `n`. Reject anything malformed instead of guessing."""
    try:
        c = Candle(
            coin=coin,
            interval=interval,
            t=int(raw["t"]),
            close_t=int(raw["T"]),
            open=float(raw["o"]),
            high=float(raw["h"]),
            low=float(raw["l"]),
            close=float(raw["c"]),
            volume=float(raw["v"]),
            trades=int(raw["n"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad candle {raw!r}: {exc}") from exc
    if not (c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close)):
        raise ParseError(f"inconsistent OHLC {raw!r}")
    if c.close_t < c.t:
        raise ParseError(f"close before open {raw!r}")
    return c


def parse_funding(raw: dict[str, Any]) -> FundingPoint:
    try:
        return FundingPoint(
            coin=str(raw["coin"]),
            time=int(raw["time"]),
            rate=float(raw["fundingRate"]),
            premium=float(raw["premium"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad funding row {raw!r}: {exc}") from exc


def parse_meta(raw: dict[str, Any]) -> dict[str, AssetMeta]:
    try:
        return {
            u["name"]: AssetMeta(
                name=u["name"],
                sz_decimals=int(u["szDecimals"]),
                max_leverage=int(u["maxLeverage"]),
                only_isolated=bool(u.get("onlyIsolated", False)),
            )
            for u in raw["universe"]
            if not u.get("isDelisted", False)
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad meta: {exc}") from exc


class RateLimiter:
    """Token bucket measured in request weight per minute. Clock and sleep are injectable."""

    def __init__(
        self,
        weight_per_min: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if weight_per_min <= 0:
            raise ValueError("weight_per_min must be positive")
        self.capacity = float(weight_per_min)
        self.rate = weight_per_min / 60.0
        self.tokens = float(weight_per_min)
        self._clock = clock
        self._sleep = sleep
        self._last = clock()

    def acquire(self, weight: float = 1.0) -> float:
        """Block until `weight` is available. Returns the seconds waited."""
        if weight > self.capacity:
            raise ValueError("weight exceeds bucket capacity")
        waited = 0.0
        while True:
            now = self._clock()
            self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
            self._last = now
            if self.tokens >= weight:
                self.tokens -= weight
                return waited
            need = (weight - self.tokens) / self.rate
            self._sleep(need)
            waited += need


def urllib_transport(base_url: str = MAINNET_URL, timeout: float = 15.0) -> Transport:
    def post(payload: dict[str, Any]) -> Any:
        req = urllib.request.Request(
            base_url + "/info",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read())

    return post


class InfoClient:
    # Docs (fetched 2026-12-12): IP budget 1200 weight/min; candleSnapshot and fundingHistory
    # cost 20 plus 1 per 60 (candles) or per 20 (funding) rows returned. Re-verify before use.
    DEFAULT_WEIGHT = 20.0
    CANDLE_ROWS_PER_WEIGHT = 60
    FUNDING_ROWS_PER_WEIGHT = 20

    def __init__(
        self,
        transport: Transport,
        limiter: RateLimiter | None = None,
        weight: float = DEFAULT_WEIGHT,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._transport = transport
        self._limiter = limiter
        self._weight = weight
        self._retries = retries
        self._sleep = sleep

    def _call(self, payload: dict[str, Any]) -> Any:
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            if self._limiter:
                self._limiter.acquire(self._weight)
            try:
                return self._transport(payload)
            except Exception as exc:  # network and HTTP errors: back off and retry
                last = exc
                self._sleep(min(2**attempt, 30))
        raise RuntimeError(f"info request failed after retries: {payload.get('type')}") from last

    def _charge_rows(self, rows: int, per_weight: int) -> None:
        if self._limiter and rows:
            self._limiter.acquire(float(-(-rows // per_weight)))

    def meta(self) -> dict[str, AssetMeta]:
        return parse_meta(self._call({"type": "meta"}))

    def candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        """One request. The server returns at most the 5000 newest candles of the range."""
        raw = self._call(
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": end_ms,
                },
            }
        )
        self._charge_rows(len(raw), self.CANDLE_ROWS_PER_WEIGHT)
        out = [parse_candle(r, coin, interval) for r in raw]
        out.sort(key=lambda c: c.t)
        return out

    def funding(self, coin: str, start_ms: int, end_ms: int | None = None) -> list[FundingPoint]:
        """Fetch ALL funding rows in [start, end], paging until the server stops advancing.

        The docs state no row cap, so never assume one: keep asking from the last time + 1
        until a page is empty or does not move forward.
        """
        rows: list[FundingPoint] = []
        cursor = start_ms
        while True:
            payload: dict[str, Any] = {"type": "fundingHistory", "coin": coin, "startTime": cursor}
            if end_ms is not None:
                payload["endTime"] = end_ms
            raw = self._call(payload)
            self._charge_rows(len(raw), self.FUNDING_ROWS_PER_WEIGHT)
            page = [parse_funding(r) for r in raw]
            page = [p for p in page if p.time >= cursor]
            if not page:
                break
            page.sort(key=lambda p: p.time)
            rows.extend(page)
            nxt = page[-1].time + 1
            if nxt <= cursor:
                break
            cursor = nxt
            if end_ms is not None and cursor > end_ms:
                break
        seen: dict[int, FundingPoint] = {p.time: p for p in rows}
        return [seen[k] for k in sorted(seen)]
```

**`sauh/store.py`**

```python
"""SQLite store for candles and funding. Idempotent upserts, gap detection, no server needed."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from .types import Candle, FundingPoint

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    coin TEXT NOT NULL, interval TEXT NOT NULL, t INTEGER NOT NULL, close_t INTEGER NOT NULL,
    o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL,
    v REAL NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (coin, interval, t)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding (
    coin TEXT NOT NULL, time INTEGER NOT NULL, rate REAL NOT NULL, premium REAL NOT NULL,
    PRIMARY KEY (coin, time)
) WITHOUT ROWID;
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def upsert_candles(con: sqlite3.Connection, candles: Iterable[Candle]) -> int:
    """Insert or replace: a still-forming candle is overwritten by its final form."""
    rows = [
        (c.coin, c.interval, c.t, c.close_t, c.open, c.high, c.low, c.close, c.volume, c.trades)
        for c in candles
    ]
    with con:
        con.executemany(
            "INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(coin, interval, t) DO UPDATE SET close_t=excluded.close_t, o=excluded.o, "
            "h=excluded.h, l=excluded.l, c=excluded.c, v=excluded.v, n=excluded.n",
            rows,
        )
    return len(rows)


def upsert_funding(con: sqlite3.Connection, points: Iterable[FundingPoint]) -> int:
    rows = [(p.coin, p.time, p.rate, p.premium) for p in points]
    with con:
        con.executemany(
            "INSERT INTO funding VALUES (?,?,?,?) "
            "ON CONFLICT(coin, time) DO UPDATE SET rate=excluded.rate, premium=excluded.premium",
            rows,
        )
    return len(rows)


def load_candles(
    con: sqlite3.Connection,
    coin: str,
    interval: str,
    start: int | None = None,
    end: int | None = None,
) -> list[Candle]:
    q = "SELECT t, close_t, o, h, l, c, v, n FROM candles WHERE coin=? AND interval=?"
    args: list[object] = [coin, interval]
    if start is not None:
        q += " AND t>=?"
        args.append(start)
    if end is not None:
        q += " AND t<=?"
        args.append(end)
    q += " ORDER BY t"
    return [Candle(coin, interval, *r) for r in con.execute(q, args)]


def load_funding(con: sqlite3.Connection, coin: str) -> list[FundingPoint]:
    cur = con.execute("SELECT time, rate, premium FROM funding WHERE coin=? ORDER BY time", (coin,))
    return [FundingPoint(coin, *r) for r in cur]


def find_gaps(times: list[int], step_ms: int) -> list[tuple[int, int]]:
    """Return (last_present, next_present) for each place where bars are missing."""
    gaps = []
    for a, b in zip(times, times[1:], strict=False):
        if b - a > step_ms:
            gaps.append((a, b))
    return gaps


def latest_time(con: sqlite3.Connection, coin: str, interval: str) -> int | None:
    row = con.execute(
        "SELECT MAX(t) FROM candles WHERE coin=? AND interval=?", (coin, interval)
    ).fetchone()
    return row[0]
```

**`sauh/indicators.py`**

```python
"""Causal indicators on numpy arrays. Value at index i uses data up to and including i only."""

from __future__ import annotations

import numpy as np


def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = x[:n].mean()
    a = 2.0 / (n + 1)
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:  # noqa: E741
    tr = np.empty(len(h))
    tr[0] = h[0] - l[0]
    pc = c[:-1]
    tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - pc), np.abs(l[1:] - pc)))
    return tr


def atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:  # noqa: E741
    """Wilder ATR: seeded with the mean of the first n true ranges."""
    tr = true_range(h, l, c)
    out = np.full(len(tr), np.nan)
    if len(tr) < n:
        return out
    out[n - 1] = tr[:n].mean()
    for i in range(n, len(tr)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    """Wilder RSI. Flat series gives 50; only gains gives 100."""
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    gain = np.maximum(d, 0.0)
    loss = np.maximum(-d, 0.0)
    ag, al = gain[:n].mean(), loss[:n].mean()

    def val(g: float, lo: float) -> float:
        if g == 0 and lo == 0:
            return 50.0
        if lo == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + g / lo)

    out[n] = val(ag, al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + gain[i - 1]) / n
        al = (al * (n - 1) + loss[i - 1]) / n
        out[i] = val(ag, al)
    return out


def donchian_high(h: np.ndarray, n: int) -> np.ndarray:
    """Highest high of the PREVIOUS n bars (excludes the current bar, so a breakout is possible)."""
    out = np.full(len(h), np.nan)
    for i in range(n, len(h)):
        out[i] = h[i - n : i].max()
    return out


def donchian_low(l: np.ndarray, n: int) -> np.ndarray:  # noqa: E741
    out = np.full(len(l), np.nan)
    for i in range(n, len(l)):
        out[i] = l[i - n : i].min()
    return out
```

**`sauh/strategies.py`**

```python
"""Signal generators. Everything is computed at bar close; the engine trades the NEXT open."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np

from .indicators import atr, donchian_high, donchian_low, ema, rsi


@dataclass(frozen=True)
class Bars:
    t: np.ndarray  # open time ms
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    funding: np.ndarray  # sum of hourly funding rates whose timestamp falls inside each bar

    def __len__(self) -> int:
        return len(self.t)

    def slice(self, a: int, b: int) -> Bars:
        return Bars(
            self.t[a:b], self.o[a:b], self.h[a:b], self.l[a:b], self.c[a:b], self.funding[a:b]
        )


@dataclass(frozen=True)
class Signals:
    side: np.ndarray  # +1 enter long, -1 enter short, 0 nothing (acted on at the next open)
    stop_dist: np.ndarray  # absolute price distance of the stop, valid where side != 0
    exit_long: np.ndarray  # bool: close a long at the next open
    exit_short: np.ndarray
    max_hold: int | None = None
    tp_r: float | None = None

    def slice(self, a: int, b: int) -> Signals:
        return Signals(
            self.side[a:b],
            self.stop_dist[a:b],
            self.exit_long[a:b],
            self.exit_short[a:b],
            self.max_hold,
            self.tp_r,
        )


def donchian_breakout(
    bars: Bars, entry_n: int = 20, exit_n: int = 10, atr_n: int = 14, atr_mult: float = 2.0
) -> Signals:
    """Trend following: buy a close above the prior N-bar high, sell a close below the low.

    Low win rate, large winners. Stop = atr_mult * ATR. Exit on the opposite exit_n channel.
    """
    hi, lo = donchian_high(bars.h, entry_n), donchian_low(bars.l, entry_n)
    xl, xs = donchian_low(bars.l, exit_n), donchian_high(bars.h, exit_n)
    a = atr(bars.h, bars.l, bars.c, atr_n)
    ok = ~np.isnan(a) & ~np.isnan(hi)
    long_ = ok & (bars.c > hi)
    short_ = ok & (bars.c < lo)
    side = np.where(long_, 1, np.where(short_, -1, 0)).astype(np.int8)
    stop = np.where(side != 0, atr_mult * np.nan_to_num(a), 0.0)
    return Signals(
        side,
        stop,
        np.nan_to_num(xl, nan=-np.inf) > bars.c,
        bars.c > np.nan_to_num(xs, nan=np.inf),
    )


def rsi_reversion(
    bars: Bars,
    rsi_n: int = 14,
    oversold: float = 30.0,
    overbought: float = 70.0,
    trend_n: int = 200,
    atr_n: int = 14,
    atr_mult: float = 2.0,
    max_hold: int = 24,
) -> Signals:
    """Mean reversion WITH the higher-timeframe trend: buy dips above EMA(trend_n), sell rips below.

    Higher win rate, small winners, occasional large loser: fees and slippage decide it.
    """
    r = rsi(bars.c, rsi_n)
    tr = ema(bars.c, trend_n)
    a = atr(bars.h, bars.l, bars.c, atr_n)
    ok = ~np.isnan(r) & ~np.isnan(tr) & ~np.isnan(a)
    long_ = ok & (r < oversold) & (bars.c > tr)
    short_ = ok & (r > overbought) & (bars.c < tr)
    side = np.where(long_, 1, np.where(short_, -1, 0)).astype(np.int8)
    stop = np.where(side != 0, atr_mult * np.nan_to_num(a), 0.0)
    r0 = np.nan_to_num(r, nan=50.0)
    return Signals(side, stop, r0 > 50.0, r0 < 50.0, max_hold=max_hold)


STRATEGIES = {"donchian": donchian_breakout, "rsi_reversion": rsi_reversion}


def param_grid(spec: dict[str, list[Any]]) -> Iterator[dict[str, Any]]:
    keys = sorted(spec)
    for combo in itertools.product(*(spec[k] for k in keys)):
        yield dict(zip(keys, combo, strict=True))
```

**`sauh/backtest.py`**

```python
"""Single-asset, one-position, bar-based backtest engine.

Conventions (all documented because they decide results):
- A signal computed at the close of bar i is executed at the OPEN of bar i+1.
- Entry and exit slippage are adverse. Fees: taker on entry, stops, time stops and signal exits;
  maker on take profit.
- Stop and take profit inside one bar: the stop wins (pessimistic). A gap through the stop fills
  at the open, not at the stop price.
- Funding is charged for every bar in which the position exists at the bar open, using the
  bar-open price as the oracle approximation. Longs pay when the rate is positive.
- Equity is realized cash plus mark-to-market at the bar close.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .rules import liquidation_price, maintenance_margin_rate
from .sizing import position_size
from .strategies import Bars, Signals


@dataclass(frozen=True)
class BtConfig:
    equity0: float = 200.0
    risk_pct: float = 1.0
    taker_fee: float = 0.00045
    maker_fee: float = 0.00015
    slippage_bps: float = 2.0
    max_leverage: float = 3.0  # the leverage we SET on the account for this asset
    exchange_max_leverage: int = 20  # from `meta`; drives the maintenance margin rate
    sz_decimals: int = 3
    min_notional: float = 10.0


@dataclass
class Trade:
    side: int
    entry_i: int
    exit_i: int
    entry_px: float
    exit_px: float
    size: float
    risk_usd: float
    fees: float
    funding: float  # positive = paid
    pnl: float  # net of fees and funding
    r: float
    reason: str


@dataclass
class BtResult:
    trades: list[Trade]
    equity: np.ndarray
    bars_in_market: int
    rejected: dict[str, int] = field(default_factory=dict)


def run_backtest(bars: Bars, sig: Signals, cfg: BtConfig) -> BtResult:
    n = len(bars)
    slip = cfg.slippage_bps / 10_000.0
    mmr = maintenance_margin_rate(cfg.exchange_max_leverage)
    cash = cfg.equity0
    pos: dict | None = None
    pending = 0
    pending_dist = 0.0
    exit_flag = False
    trades: list[Trade] = []
    equity = np.empty(n)
    in_mkt = 0
    rejected: dict[str, int] = {}

    def close(i: int, px: float, reason: str, fee_rate: float) -> None:
        nonlocal cash, pos
        assert pos is not None
        gross = pos["side"] * pos["size"] * (px - pos["entry"])
        exit_fee = fee_rate * pos["size"] * px
        cash += gross - exit_fee
        fees = pos["entry_fee"] + exit_fee
        pnl = gross - fees - pos["funding"]
        trades.append(
            Trade(
                pos["side"],
                pos["entry_i"],
                i,
                pos["entry"],
                px,
                pos["size"],
                pos["risk"],
                fees,
                pos["funding"],
                pnl,
                pnl / pos["risk"],
                reason,
            )
        )
        pos = None

    for i in range(n):
        o, h, lo, c = bars.o[i], bars.h[i], bars.l[i], bars.c[i]

        if pos is not None and exit_flag:
            close(i, o * (1 - slip * pos["side"]), "signal", cfg.taker_fee)
        exit_flag = False

        if pending != 0 and pos is None:
            side = pending
            entry = o * (1 + slip * side)
            stop = entry - side * pending_dist
            res = position_size(
                cash, cfg.risk_pct, entry, stop, cfg.max_leverage, cfg.sz_decimals, cfg.min_notional
            )
            if not res.ok:
                rejected[res.reason] = rejected.get(res.reason, 0) + 1
            else:
                liq = liquidation_price(entry, side, cfg.max_leverage, mmr)
                beyond = liq is not None and (
                    (side == 1 and stop <= liq) or (side == -1 and stop >= liq)
                )
                if beyond:
                    rejected["stop_beyond_liq"] = rejected.get("stop_beyond_liq", 0) + 1
                else:
                    entry_fee = cfg.taker_fee * res.size * entry
                    cash -= entry_fee
                    tp = None
                    if sig.tp_r is not None:
                        tp = entry + side * sig.tp_r * pending_dist
                    pos = {
                        "side": side,
                        "size": res.size,
                        "entry": entry,
                        "stop": stop,
                        "tp": tp,
                        "entry_i": i,
                        "entry_fee": entry_fee,
                        "funding": 0.0,
                        "risk": res.risk_usd,
                    }
        pending = 0

        if pos is not None:
            in_mkt += 1
            pay = pos["side"] * pos["size"] * o * bars.funding[i]
            cash -= pay
            pos["funding"] += pay
            s = pos["side"]
            stop = pos["stop"]
            gap = pos["entry_i"] < i and ((s == 1 and o <= stop) or (s == -1 and o >= stop))
            hit = (s == 1 and lo <= stop) or (s == -1 and h >= stop)
            if gap:
                close(i, o * (1 - slip * s), "stop_gap", cfg.taker_fee)
            elif hit:
                close(i, stop * (1 - slip * s), "stop", cfg.taker_fee)
            elif pos["tp"] is not None and (
                (s == 1 and h >= pos["tp"]) or (s == -1 and lo <= pos["tp"])
            ):
                close(i, pos["tp"], "tp", cfg.maker_fee)
            elif sig.max_hold is not None and i - pos["entry_i"] >= sig.max_hold:
                close(i, c * (1 - slip * s), "time", cfg.taker_fee)

        if pos is not None:
            if (pos["side"] == 1 and sig.exit_long[i]) or (pos["side"] == -1 and sig.exit_short[i]):
                exit_flag = True
        elif sig.side[i] != 0 and i + 1 < n:
            pending = int(sig.side[i])
            pending_dist = float(sig.stop_dist[i])

        if i == n - 1 and pos is not None:
            close(i, c * (1 - slip * pos["side"]), "eof", cfg.taker_fee)

        mtm = 0.0 if pos is None else pos["side"] * pos["size"] * (c - pos["entry"])
        equity[i] = cash + mtm

    return BtResult(trades, equity, in_mkt, rejected)
```

**`sauh/metrics.py`**

```python
"""Honest statistics: every headline number carries an uncertainty estimate."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .backtest import BtResult, Trade


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_mean_ci(
    x: np.ndarray, n_boot: int = 2000, seed: int = 7, alpha: float = 0.05
) -> tuple[float, float]:
    if len(x) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    means = x[idx].mean(axis=1)
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def max_drawdown_pct(equity: np.ndarray) -> float:
    if len(equity) == 0:
        return 0.0
    peak = np.maximum.accumulate(equity)
    return float(((peak - equity) / peak).max() * 100.0)


def longest_losing_streak(trades: list[Trade]) -> int:
    best = cur = 0
    for t in trades:
        cur = cur + 1 if t.pnl < 0 else 0
        best = max(best, cur)
    return best


def t_stat(x: np.ndarray) -> float:
    if len(x) < 2:
        return 0.0
    sd = x.std(ddof=1)
    return 0.0 if sd == 0 else float(x.mean() / (sd / math.sqrt(len(x))))


@dataclass
class Summary:
    trades: int
    win_rate: float
    win_rate_ci: tuple[float, float]
    expectancy_r: float
    expectancy_ci: tuple[float, float]
    t_stat: float
    profit_factor: float
    max_drawdown_pct: float
    total_return_pct: float
    exposure_pct: float
    fees_usd: float
    funding_usd: float
    losing_streak: int

    def as_dict(self) -> dict:
        return asdict(self)


def summarize(res: BtResult, equity0: float) -> Summary:
    tr = res.trades
    r = np.array([t.r for t in tr], dtype=float)
    pnl = np.array([t.pnl for t in tr], dtype=float)
    wins = int((pnl > 0).sum())
    gp, gl = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    pf = float("inf") if gl == 0 and gp > 0 else (float(gp / gl) if gl > 0 else 0.0)
    final = float(res.equity[-1]) if len(res.equity) else equity0
    return Summary(
        trades=len(tr),
        win_rate=wins / len(tr) if tr else 0.0,
        win_rate_ci=wilson_interval(wins, len(tr)),
        expectancy_r=float(r.mean()) if len(r) else 0.0,
        expectancy_ci=bootstrap_mean_ci(r),
        t_stat=t_stat(r),
        profit_factor=pf,
        max_drawdown_pct=max_drawdown_pct(res.equity),
        total_return_pct=(final / equity0 - 1) * 100.0,
        exposure_pct=res.bars_in_market / len(res.equity) * 100.0 if len(res.equity) else 0.0,
        fees_usd=float(sum(t.fees for t in tr)),
        funding_usd=float(sum(t.funding for t in tr)),
        losing_streak=longest_losing_streak(tr),
    )
```

**`sauh/walkforward.py`**

```python
"""Walk-forward evaluation: choose parameters on train only, judge them on the next window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .backtest import BtConfig, Trade, run_backtest
from .strategies import Bars, Signals


@dataclass(frozen=True)
class Fold:
    train: tuple[int, int]
    test: tuple[int, int]


def make_folds(
    n: int, train: int, test: int, step: int | None = None, embargo: int = 0
) -> list[Fold]:
    """Rolling folds. `embargo` bars between train and test stop trade overlap leaking across."""
    if min(train, test) <= 0 or embargo < 0:
        raise ValueError("train and test must be positive, embargo non-negative")
    step = step or test
    folds, start = [], 0
    while start + train + embargo + test <= n:
        a, b = start + train + embargo, start + train + embargo + test
        folds.append(Fold((start, start + train), (a, b)))
        start += step
    return folds


@dataclass
class FoldResult:
    fold: Fold
    params: dict[str, Any] | None
    train_score: float
    test_trades: list[Trade]


MakeSignals = Callable[[Bars, dict[str, Any]], Signals]


def _score(trades: list[Trade], min_trades: int) -> float:
    if len(trades) < min_trades:
        return float("-inf")
    return float(np.mean([t.r for t in trades]))


def walk_forward(
    bars: Bars,
    make_signals: MakeSignals,
    grid: list[dict[str, Any]],
    cfg: BtConfig,
    folds: list[Fold],
    min_trades: int = 10,
) -> list[FoldResult]:
    """Signals are computed once on the full causal history and then sliced, so indicator
    warm-up never reads the future and every window sees correct lookbacks."""
    sigs = [make_signals(bars, p) for p in grid]
    out: list[FoldResult] = []
    for fold in folds:
        best_i, best = -1, float("-inf")
        for gi, sig in enumerate(sigs):
            res = run_backtest(bars.slice(*fold.train), sig.slice(*fold.train), cfg)
            sc = _score(res.trades, min_trades)
            if sc > best:
                best_i, best = gi, sc
        if best_i < 0:
            out.append(FoldResult(fold, None, best, []))
            continue
        test = run_backtest(bars.slice(*fold.test), sigs[best_i].slice(*fold.test), cfg)
        out.append(FoldResult(fold, grid[best_i], best, test.trades))
    return out
```

**`sauh/config.py`**

```python
"""TOML configuration with strict validation and a two-key live-trading gate."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass

MODES = ("backtest", "paper", "testnet", "live")
ALLOWED_COINS = ("BTC", "ETH", "SOL", "HYPE")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    mode: str = "paper"
    coins: tuple[str, ...] = ("BTC", "ETH", "SOL", "HYPE")
    interval: str = "1h"
    equity0: float = 200.0
    risk_pct: float = 1.0
    max_leverage: float = 3.0
    max_open_positions: int = 2
    daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 15.0
    confirm_live: bool = False


def parse_config(text: str) -> Config:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML: {exc}") from exc
    flat: dict = {}
    for section in ("run", "risk", "limits"):
        flat.update(raw.get(section, {}))
    known = set(Config.__dataclass_fields__)
    unknown = set(flat) - known
    if unknown:
        raise ConfigError(f"unknown keys: {sorted(unknown)}")
    if "coins" in flat:
        flat["coins"] = tuple(flat["coins"])
    cfg = Config(**flat)
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    if cfg.mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}")
    bad = [c for c in cfg.coins if c not in ALLOWED_COINS]
    if not cfg.coins or bad:
        raise ConfigError(f"coins must be a non-empty subset of {ALLOWED_COINS}; got {bad}")
    if not 0 < cfg.risk_pct <= 2.0:
        raise ConfigError("risk_pct must be in (0, 2]")
    if not 0 < cfg.max_leverage <= 5.0:
        raise ConfigError("max_leverage must be in (0, 5] for this project")
    if cfg.equity0 <= 0:
        raise ConfigError("equity0 must be positive")
    if cfg.max_open_positions < 1:
        raise ConfigError("max_open_positions must be >= 1")
    if not 0 < cfg.daily_loss_pct < cfg.max_drawdown_pct <= 50:
        raise ConfigError("need 0 < daily_loss_pct < max_drawdown_pct <= 50")


def live_allowed(cfg: Config, env: Mapping[str, str]) -> bool:
    """Real-money orders need BOTH the config flag and the environment flag."""
    return cfg.mode == "live" and cfg.confirm_live and env.get("SAUH_LIVE") == "1"
```

**`sauh/orders.py`**

```python
"""Pure mapping from a sized signal to SDK order requests, plus position reconciliation.

No network and no SDK import here: the live adapter calls these functions and passes the
result to `Exchange.bulk_orders`. Keys follow the SDK's OrderRequest
(coin, is_buy, sz, limit_px, order_type, reduce_only); trigger orders follow
examples/basic_tpsl.py ({"trigger": {"triggerPx", "isMarket", "tpsl"}}).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .rules import floor_size, round_price


@dataclass(frozen=True, slots=True)
class OrderPlan:
    coin: str
    is_buy: bool
    size: float
    entry_limit_px: float
    stop_trigger_px: float
    stop_limit_px: float
    take_profit_px: float | None
    sz_decimals: int


def plan_entry(
    coin: str,
    side: str,
    size: float,
    ref_px: float,
    stop_px: float,
    sz_decimals: int,
    slippage_bps: float = 10.0,
    stop_worst_pct: float = 5.0,
    take_profit_px: float | None = None,
) -> OrderPlan:
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    is_long = side == "long"
    if is_long and stop_px >= ref_px or (not is_long and stop_px <= ref_px):
        raise ValueError("stop must be on the losing side of the entry")
    slip = slippage_bps / 10_000.0
    worst = stop_worst_pct / 100.0
    entry = round_price(ref_px * (1 + slip) if is_long else ref_px * (1 - slip), sz_decimals)
    stop_limit = stop_px * (1 - worst) if is_long else stop_px * (1 + worst)
    return OrderPlan(
        coin=coin,
        is_buy=is_long,
        size=floor_size(size, sz_decimals),
        entry_limit_px=entry,
        stop_trigger_px=round_price(stop_px, sz_decimals),
        stop_limit_px=round_price(stop_limit, sz_decimals),
        take_profit_px=None if take_profit_px is None else round_price(take_profit_px, sz_decimals),
        sz_decimals=sz_decimals,
    )


def entry_order(plan: OrderPlan) -> dict[str, Any]:
    """IOC limit entry: never rests on the book, so a missed fill leaves no stale order."""
    return {
        "coin": plan.coin,
        "is_buy": plan.is_buy,
        "sz": plan.size,
        "limit_px": plan.entry_limit_px,
        "order_type": {"limit": {"tif": "Ioc"}},
        "reduce_only": False,
    }


def protective_orders(plan: OrderPlan, filled_size: float) -> list[dict[str, Any]]:
    """Reduce-only stop (and optional take profit), sized to what was ACTUALLY filled."""
    size = floor_size(filled_size, plan.sz_decimals)
    if size <= 0:
        return []
    orders = [
        {
            "coin": plan.coin,
            "is_buy": not plan.is_buy,
            "sz": size,
            "limit_px": plan.stop_limit_px,
            "order_type": {
                "trigger": {"triggerPx": plan.stop_trigger_px, "isMarket": True, "tpsl": "sl"}
            },
            "reduce_only": True,
        }
    ]
    if plan.take_profit_px is not None:
        orders.append(
            {
                "coin": plan.coin,
                "is_buy": not plan.is_buy,
                "sz": size,
                "limit_px": plan.take_profit_px,
                "order_type": {
                    "trigger": {"triggerPx": plan.take_profit_px, "isMarket": True, "tpsl": "tp"}
                },
                "reduce_only": True,
            }
        )
    return orders


def reconcile(
    local: dict[str, float], exchange: dict[str, float], tol: float = 1e-9
) -> list[dict[str, Any]]:
    """Compare signed position sizes (+long, -short) and describe every disagreement."""
    actions: list[dict[str, Any]] = []
    for coin in sorted(set(local) | set(exchange)):
        mine = local.get(coin, 0.0)
        theirs = exchange.get(coin, 0.0)
        if abs(mine - theirs) <= tol:
            continue
        if abs(theirs) <= tol:
            kind = "local_only"  # closed on the exchange: stopped out, liquidated or manual
        elif abs(mine) <= tol:
            kind = "exchange_only"  # a position the bot did not open: never touch silently
        elif mine * theirs < 0:
            kind = "side_flip"
        else:
            kind = "size_mismatch"
        actions.append({"coin": coin, "kind": kind, "local": mine, "exchange": theirs})
    return actions
```

**`config/sauh.example.toml`**

```toml
[run]
mode = "paper"            # backtest | paper | testnet | live  (live also needs confirm_live and SAUH_LIVE=1)
coins = ["BTC", "ETH", "SOL", "HYPE"]
interval = "1h"
equity0 = 200.0
confirm_live = false

[risk]
risk_pct = 1.0            # percent of equity risked per trade (hard cap 2)
max_leverage = 3.0        # hard cap 5

[limits]
max_open_positions = 2
daily_loss_pct = 3.0
max_drawdown_pct = 15.0   # sticky kill switch
```

---

## Appendix C — Reference tests

**Run status (authoring sandbox, 2026-12-13):** `pytest -q` -> **65 passed**; `ruff check .` and `ruff format --check .` clean; `mypy sauh` clean. The sandbox could not reach `api.hyperliquid.xyz`, so no test touches the live API; all I/O is faked through injectable transports, and SQLite tests use a real file in `tmp_path`.

What the tests prove: exact fee and R arithmetic (reference case: equity 1000, risk 1 percent, entry 100, stop 98 -> size 5, net -10.4455, R -1.04455); entry at the next open; stop-before-target; gap fills; funding sign; time and signal exits; liquidation guard; equity conservation and one-position-at-a-time on random data; no-lookahead by truncation; Wilson interval values against the analytics table; deterministic bootstrap; fold disjointness; config rejection and the two-key live gate; order wire format; reconcile classification; funding pagination with an unknown server page size; rate limiter on a fake clock; store idempotency.

What they do **not** prove: that the strategies have any edge; that the live API matches the assumed shapes; that SDK parameter names are unchanged in the pinned version; that the maintenance-margin approximation matches the exchange.

**`tests/__init__.py`**

```python

```

**`tests/helpers.py`**

```python
import numpy as np

from sauh.strategies import Bars, Signals


def make_bars(rows, funding=None, t0=0, step=3_600_000):
    """rows: list of (o, h, l, c)."""
    a = np.array(rows, dtype=float)
    n = len(a)
    f = np.zeros(n) if funding is None else np.array(funding, dtype=float)
    return Bars(t0 + step * np.arange(n), a[:, 0], a[:, 1], a[:, 2], a[:, 3], f)


def make_sig(n, entries=None, exits_long=(), exits_short=(), max_hold=None, tp_r=None):
    """entries: {bar_index: (side, stop_dist)}"""
    side = np.zeros(n, dtype=np.int8)
    dist = np.zeros(n)
    for i, (s, d) in (entries or {}).items():
        side[i], dist[i] = s, d
    xl = np.zeros(n, dtype=bool)
    xs = np.zeros(n, dtype=bool)
    for i in exits_long:
        xl[i] = True
    for i in exits_short:
        xs[i] = True
    return Signals(side, dist, xl, xs, max_hold, tp_r)
```

**`tests/test_rules_sizing.py`**

```python
import pytest

from sauh.rules import (
    floor_size,
    liquidation_price,
    maintenance_margin_rate,
    meets_min_notional,
    round_price,
)
from sauh.sizing import RiskGuard, RiskLimits, position_size


def test_round_price_sig_figs_and_decimals():
    assert round_price(1234.5678, 0) == 1234.6  # 5 sig figs
    assert round_price(0.0123456789, 0) == 0.012346  # 6 - 0 decimals max, 5 sig figs
    assert round_price(1.234567, 3) == 1.235  # max 3 decimals when szDecimals=3
    assert round_price(123456.7, 0) == 123457.0  # above 100k: integer


def test_round_price_rejects_bad():
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            round_price(bad, 2)


def test_floor_size_never_rounds_up():
    assert floor_size(0.12399, 3) == 0.123
    assert floor_size(5.0, 3) == 5.0
    assert floor_size(0.0009, 3) == 0.0


def test_mmr_examples():
    assert maintenance_margin_rate(50) == pytest.approx(0.01)
    assert maintenance_margin_rate(20) == pytest.approx(0.025)
    assert maintenance_margin_rate(10) == pytest.approx(0.05)


def test_liquidation_numbers():
    mmr = 0.025
    assert liquidation_price(100, 1, 10, mmr) == pytest.approx(100 * 0.9 / 0.975)
    assert liquidation_price(100, -1, 10, mmr) == pytest.approx(100 * 1.1 / 1.025)
    assert liquidation_price(100, 1, 1, mmr) is None  # unleveraged long cannot be liquidated
    assert liquidation_price(100, -1, 1, mmr) == pytest.approx(200 / 1.025)


def test_liquidation_is_adverse_side():
    assert liquidation_price(100, 1, 5, 0.01) < 100
    assert liquidation_price(100, -1, 5, 0.01) > 100


def test_min_notional():
    assert meets_min_notional(0.1, 100)
    assert not meets_min_notional(0.09, 100)


def test_position_size_reference_case():
    r = position_size(1000, 1.0, 100, 98, 5, 3)
    assert r.ok and r.size == 5.0 and r.notional == 500.0 and r.risk_usd == 10.0


def test_position_size_short_symmetry():
    r = position_size(1000, 1.0, 100, 102, 5, 3)
    assert r.ok and r.size == 5.0


def test_position_size_leverage_cap():
    # tiny stop would imply huge size; cap = 2x equity
    r = position_size(1000, 1.0, 100, 99.99, 2, 3)
    assert r.ok and r.notional <= 2000.0 + 1e-6


def test_position_size_200_dollar_account():
    r = position_size(200, 1.0, 100, 98, 3, 3)  # $2 risk, 2% stop -> $100 notional
    assert r.ok and r.notional == pytest.approx(100.0) and r.leverage == pytest.approx(0.5)


def test_position_size_rejections():
    assert (
        position_size(200, 1.0, 100, 99.9, 3, 3, min_notional=1000).reason == "below_min_notional"
    )
    assert position_size(0, 1.0, 100, 98, 3, 3).reason == "no_equity"
    assert position_size(200, 1.0, 100, 100, 3, 3).reason == "bad_stop"
    assert position_size(200, 1.0, 100, -5, 3, 3).reason == "bad_stop"


def test_risk_guard_daily_and_positions():
    g = RiskGuard(RiskLimits(max_open_positions=1, daily_loss_pct=3, max_drawdown_pct=15), 1000)
    day = 86_400_000
    assert g.allow_entry(day, 1000, 0) == (True, "ok")
    assert g.allow_entry(day, 1000, 1) == (False, "max_positions")
    assert g.allow_entry(day + 10, 965, 0) == (False, "daily_loss_limit")
    assert g.allow_entry(2 * day, 965, 0) == (True, "ok")  # new day, new baseline


def test_risk_guard_kill_switch_is_sticky():
    g = RiskGuard(RiskLimits(max_drawdown_pct=15), 1000)
    g.on_equity(0, 840)
    assert g.killed
    g.on_equity(1, 2000)  # recovery does not clear it
    assert g.allow_entry(2, 2000, 0) == (False, "kill_switch")
```

**`tests/test_info_store.py`**

```python
import sqlite3

import pytest

from sauh.hl_info import (
    InfoClient,
    ParseError,
    RateLimiter,
    parse_candle,
    parse_funding,
    parse_meta,
)
from sauh.store import (
    connect,
    find_gaps,
    latest_time,
    load_candles,
    load_funding,
    upsert_candles,
    upsert_funding,
)

RAW = {
    "T": 1700003599999,
    "c": "100.5",
    "h": "101",
    "i": "1h",
    "l": "99",
    "n": 12,
    "o": "100",
    "s": "BTC",
    "t": 1700000000000,
    "v": "3.5",
}


def test_parse_candle_real_shape():
    c = parse_candle(RAW, "BTC", "1h")
    assert (c.open, c.high, c.low, c.close, c.volume, c.trades) == (
        100.0,
        101.0,
        99.0,
        100.5,
        3.5,
        12,
    )


def test_parse_candle_rejects():
    for patch in ({"h": "99.5"}, {"o": "abc"}, {"T": 1}):
        with pytest.raises(ParseError):
            parse_candle({**RAW, **patch}, "BTC", "1h")
    bad = dict(RAW)
    del bad["c"]
    with pytest.raises(ParseError):
        parse_candle(bad, "BTC", "1h")


def test_parse_funding_and_meta():
    f = parse_funding({"coin": "ETH", "fundingRate": "0.0000125", "premium": "0.0001", "time": 5})
    assert f.rate == 1.25e-5 and f.time == 5
    with pytest.raises(ParseError):
        parse_funding({"coin": "ETH"})
    m = parse_meta(
        {
            "universe": [
                {"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
                {"name": "OLD", "szDecimals": 1, "maxLeverage": 3, "isDelisted": True},
            ]
        }
    )
    assert set(m) == {"BTC"} and m["BTC"].sz_decimals == 5


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_rate_limiter_waits_exactly_what_is_needed():
    ck = FakeClock()
    rl = RateLimiter(60, clock=ck.time, sleep=ck.sleep)  # 1 weight/s, capacity 60
    assert rl.acquire(60) == 0.0
    assert rl.acquire(10) == pytest.approx(10.0)
    assert ck.slept == [pytest.approx(10.0)]
    ck.now += 1000
    assert rl.acquire(60) == 0.0  # refilled, capped at capacity


def test_rate_limiter_rejects_oversize():
    with pytest.raises(ValueError):
        RateLimiter(10).acquire(11)


def test_funding_pagination_unknown_page_size():
    rows = [
        {"coin": "BTC", "fundingRate": "0.00001", "premium": "0", "time": 1000 + i}
        for i in range(25)
    ]
    calls = []

    def transport(payload):
        calls.append(payload["startTime"])
        return [r for r in rows if r["time"] >= payload["startTime"]][:10]  # server caps at 10

    pts = InfoClient(transport, sleep=lambda s: None).funding("BTC", 1000)
    assert [p.time for p in pts] == list(range(1000, 1025))
    assert len(calls) == 4 and calls[1] == 1010


def test_funding_stops_when_server_does_not_advance():
    row = {"coin": "BTC", "fundingRate": "0", "premium": "0", "time": 500}
    n = []

    def transport(payload):
        n.append(1)
        return [row]

    pts = InfoClient(transport, sleep=lambda s: None).funding("BTC", 500)
    assert len(pts) == 1 and len(n) <= 3


def test_client_retries_then_raises():
    attempts = []

    def transport(payload):
        attempts.append(1)
        raise OSError("boom")

    c = InfoClient(transport, retries=2, sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        c.meta()
    assert len(attempts) == 3


def test_client_charges_limiter_for_rows():
    ck = FakeClock()
    rl = RateLimiter(1200, clock=ck.time, sleep=ck.sleep)
    raws = [
        {**RAW, "t": 1700000000000 + i * 3_600_000, "T": 1700000000000 + i * 3_600_000 + 1}
        for i in range(120)
    ]
    InfoClient(lambda p: raws, rl).candles("BTC", "1h", 0, 1)
    assert rl.tokens == pytest.approx(1200 - 20 - 2)


def test_store_idempotent_upsert_and_overwrite(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    c = parse_candle(RAW, "BTC", "1h")
    assert upsert_candles(con, [c]) == 1
    upsert_candles(con, [c, c])
    assert len(load_candles(con, "BTC", "1h")) == 1
    final = parse_candle({**RAW, "c": "100.9", "h": "101.5"}, "BTC", "1h")
    upsert_candles(con, [final])
    got = load_candles(con, "BTC", "1h")
    assert len(got) == 1 and got[0].close == 100.9


def test_store_funding_and_latest_and_gaps(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    pts = [
        parse_funding({"coin": "BTC", "fundingRate": "0.1", "premium": "0", "time": t})
        for t in (1, 2, 5)
    ]
    upsert_funding(con, pts)
    upsert_funding(con, pts)
    assert [p.time for p in load_funding(con, "BTC")] == [1, 2, 5]
    assert find_gaps([1, 2, 5], 1) == [(2, 5)]
    assert latest_time(con, "BTC", "1h") is None
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_store_rejects_null(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO funding VALUES ('BTC', 1, NULL, 0)")
```

**`tests/test_indicators.py`**

```python
import numpy as np
import pytest

from sauh.indicators import atr, donchian_high, donchian_low, ema, rsi, true_range


def test_ema_known_values():
    e = ema(np.array([1, 2, 3, 4, 5.0]), 3)
    assert np.isnan(e[:2]).all()
    assert e[2] == 2.0 and e[3] == pytest.approx(3.0) and e[4] == pytest.approx(4.0)


def test_true_range_uses_previous_close():
    tr = true_range(np.array([10, 12.0]), np.array([9, 11.5]), np.array([9.5, 12]))
    assert tr[0] == 1.0 and tr[1] == pytest.approx(2.5)  # |12 - 9.5|


def test_atr_constant_range():
    h = np.full(30, 11.0)
    l = np.full(30, 10.0)
    c = np.full(30, 10.5)
    a = atr(h, l, c, 14)
    assert np.isnan(a[12]) and a[13] == pytest.approx(1.0) and a[29] == pytest.approx(1.0)


def test_rsi_extremes():
    up = rsi(np.arange(1.0, 40), 14)
    assert up[-1] == 100.0
    down = rsi(np.arange(40.0, 1, -1), 14)
    assert down[-1] == pytest.approx(0.0)
    flat = rsi(np.full(40, 5.0), 14)
    assert flat[-1] == 50.0


def test_rsi_wilder_reference():
    # classic textbook series (Wilder) -> first RSI(14) about 70.46
    c = np.array(
        [
            44.34,
            44.09,
            44.15,
            43.61,
            44.33,
            44.83,
            45.10,
            45.42,
            45.84,
            46.08,
            45.89,
            46.03,
            45.61,
            46.28,
            46.28,
        ]
    )
    assert rsi(c, 14)[14] == pytest.approx(70.46, abs=0.05)


def test_donchian_excludes_current_bar():
    h = np.array([1, 2, 3, 10.0])
    assert donchian_high(h, 3)[3] == 3.0
    l = np.array([5, 4, 3, 0.0])
    assert donchian_low(l, 3)[3] == 3.0
    assert np.isnan(donchian_high(h, 3)[2])
```

**`tests/test_backtest.py`**

```python
import numpy as np
import pytest

from sauh.backtest import BtConfig, run_backtest
from sauh.metrics import summarize
from sauh.strategies import donchian_breakout, rsi_reversion

from .helpers import make_bars, make_sig

CFG = BtConfig(equity0=1000, risk_pct=1.0, slippage_bps=0, max_leverage=3, exchange_max_leverage=20)


def test_reference_stop_loss_numbers():
    bars = make_bars([(100, 100, 100, 100), (100, 100, 97, 98), (98, 98, 98, 98)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    t = res.trades[0]
    assert t.size == 5.0 and t.reason == "stop" and t.exit_px == 98.0
    assert t.pnl == pytest.approx(-10.4455) and t.r == pytest.approx(-1.04455)
    assert res.equity[-1] == pytest.approx(1000 - 10.4455)


def test_entry_is_next_open_not_signal_bar():
    bars = make_bars([(100, 100, 100, 100), (105, 106, 104, 105), (105, 106, 104, 105)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    assert res.trades[0].entry_px == 105.0 and res.trades[0].entry_i == 1


def test_short_mirror():
    bars = make_bars([(100, 100, 100, 100), (100, 103, 100, 102), (102, 102, 102, 102)])
    res = run_backtest(bars, make_sig(3, {0: (-1, 2.0)}), CFG)
    t = res.trades[0]
    assert (
        t.reason == "stop" and t.exit_px == 102.0 and t.pnl == pytest.approx(-10.4545)
    )  # fee 0.00045*5*(100+102)


def test_stop_beats_tp_in_same_bar():
    bars = make_bars([(100, 100, 100, 100), (100, 110, 90, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}, tp_r=2.0), CFG)
    assert res.trades[0].reason == "stop"


def test_take_profit_uses_maker_fee():
    bars = make_bars([(100, 100, 100, 100), (100, 105, 99.5, 104), (104, 104, 104, 104)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}, tp_r=2.0), CFG)
    t = res.trades[0]
    assert t.reason == "tp" and t.exit_px == 104.0
    assert t.fees == pytest.approx(0.00045 * 500 + 0.00015 * 5 * 104)
    assert t.r > 1.9


def test_gap_through_stop_fills_at_open():
    bars = make_bars(
        [(100, 100, 100, 100), (100, 101, 99.5, 100), (90, 91, 89, 90), (90, 90, 90, 90)]
    )
    res = run_backtest(bars, make_sig(4, {0: (1, 2.0)}), CFG)
    t = res.trades[0]
    assert t.reason == "stop_gap" and t.exit_px == 90.0 and t.r < -4  # worse than -1R


def test_funding_long_pays_short_receives():
    f = [0, 0.001, 0]
    bars = make_bars(
        [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100)], funding=f
    )
    long = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG).trades[0]
    short = run_backtest(bars, make_sig(3, {0: (-1, 2.0)}), CFG).trades[0]
    assert long.funding == pytest.approx(0.5) and short.funding == pytest.approx(-0.5)


def test_time_stop_and_signal_exit():
    rows = [(100, 100.2, 99.8, 100)] * 8
    bars = make_bars(rows)
    t = run_backtest(bars, make_sig(8, {0: (1, 2.0)}, max_hold=3), CFG).trades[0]
    assert t.reason == "time" and t.exit_i - t.entry_i == 3
    t2 = run_backtest(bars, make_sig(8, {0: (1, 2.0)}, exits_long=[2]), CFG).trades[0]
    assert t2.reason == "signal" and t2.exit_i == 3


def test_open_position_closed_at_end():
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99.5, 100.5), (100.5, 101, 100, 100.6)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    assert res.trades[0].reason == "eof"


def test_rejections_counted():
    cfg = BtConfig(equity0=200, risk_pct=1.0, min_notional=10_000, slippage_bps=0)
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), cfg)
    assert not res.trades and res.rejected == {"below_min_notional": 1}


def test_stop_beyond_liquidation_rejected():
    cfg = BtConfig(
        equity0=1000, risk_pct=1.0, slippage_bps=0, max_leverage=5, exchange_max_leverage=5
    )
    # long liq at 5x, mmr 10%: 100*0.8/0.9 = 88.9 ; a 20-wide stop (80) is beyond it
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 20.0)}), cfg)
    assert res.rejected.get("stop_beyond_liq") == 1 and not res.trades


def test_equity_conservation_property():
    rng = np.random.default_rng(3)
    for seed in range(5):
        rng = np.random.default_rng(seed)
        n = 400
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        o = np.concatenate([[100], c[:-1]]) * (1 + rng.normal(0, 0.001, n))
        h = np.maximum(o, c) * (1 + rng.uniform(0, 0.005, n))
        l = np.minimum(o, c) * (1 - rng.uniform(0, 0.005, n))
        f = rng.normal(0, 1e-5, n)
        bars = make_bars(list(zip(o, h, l, c, strict=True)), funding=f)
        for sig in (donchian_breakout(bars, 10, 5), rsi_reversion(bars, trend_n=20)):
            cfg = BtConfig(equity0=200)
            res = run_backtest(bars, sig, cfg)
            assert res.equity[-1] == pytest.approx(200 + sum(t.pnl for t in res.trades), abs=1e-6)
            assert all(t.exit_i >= t.entry_i for t in res.trades)
            for a, b in zip(res.trades, res.trades[1:], strict=False):
                assert b.entry_i >= a.exit_i  # one position at a time


def test_no_lookahead_signals():
    rng = np.random.default_rng(11)
    n = 300
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    bars = make_bars(list(zip(c, c * 1.003, c * 0.997, c, strict=True)))
    for fn in (lambda b: donchian_breakout(b, 10, 5), lambda b: rsi_reversion(b, trend_n=30)):
        full = fn(bars)
        for k in (120, 200, 250):
            part = fn(bars.slice(0, k))
            assert (full.side[:k] == part.side).all()
            assert np.allclose(full.stop_dist[:k], part.stop_dist)
            assert (full.exit_long[:k] == part.exit_long).all()


def test_summary_runs_and_is_consistent():
    bars = make_bars([(100, 100, 100, 100), (100, 100, 97, 98), (98, 98, 98, 98)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    s = summarize(res, 1000)
    assert s.trades == 1 and s.win_rate == 0.0 and s.total_return_pct == pytest.approx(-1.04455)
    assert s.losing_streak == 1 and s.max_drawdown_pct > 0
```

**`tests/test_metrics_wf_cfg_orders.py`**

```python
import numpy as np
import pytest

from sauh.backtest import BtConfig
from sauh.config import ConfigError, live_allowed, parse_config
from sauh.metrics import bootstrap_mean_ci, max_drawdown_pct, t_stat, wilson_interval
from sauh.orders import entry_order, plan_entry, protective_orders, reconcile
from sauh.strategies import donchian_breakout, param_grid
from sauh.walkforward import make_folds, walk_forward

from .helpers import make_bars


def test_wilson_matches_analytics_table():
    lo, hi = wilson_interval(60, 100)
    assert lo == pytest.approx(0.502, abs=0.002) and hi == pytest.approx(0.691, abs=0.002)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    lo, hi = wilson_interval(30, 50)
    assert lo == pytest.approx(0.462, abs=0.002) and hi == pytest.approx(0.724, abs=0.002)


def test_bootstrap_deterministic_and_brackets_mean():
    x = np.array([1.0, -1, 2, -0.5, 1.5, -1, 0.5, 2, -1, 1])
    a, b = bootstrap_mean_ci(x), bootstrap_mean_ci(x)
    assert a == b and a[0] < x.mean() < a[1]


def test_drawdown_and_tstat():
    assert max_drawdown_pct(np.array([100, 120, 90, 110.0])) == pytest.approx(25.0)
    assert t_stat(np.array([1.0])) == 0.0 and t_stat(np.array([1.0, 1.0])) == 0.0
    assert t_stat(np.array([1.0, 2.0, 3.0])) == pytest.approx(3.4641, abs=1e-3)


def test_folds_are_disjoint_and_embargoed():
    folds = make_folds(1000, train=300, test=100, embargo=5)
    assert folds and all(f.test[0] - f.train[1] == 5 for f in folds)
    tests = [f.test for f in folds]
    for a, b in zip(tests, tests[1:], strict=False):
        assert a[1] <= b[0]
    assert folds[-1].test[1] <= 1000
    with pytest.raises(ValueError):
        make_folds(100, 0, 10)


def test_walk_forward_selects_on_train_only():
    rng = np.random.default_rng(5)
    n = 900
    c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    bars = make_bars(list(zip(c, c * 1.004, c * 0.996, c, strict=True)))
    grid = list(param_grid({"entry_n": [10, 20], "atr_mult": [1.5, 3.0]}))
    folds = make_folds(n, 400, 150, embargo=3)
    out = walk_forward(
        bars, lambda b, p: donchian_breakout(b, **p), grid, BtConfig(), folds, min_trades=3
    )
    assert len(out) == len(folds)
    for fr in out:
        assert fr.params is None or fr.params in grid
        assert all(
            fr.fold.test[0] <= t.entry_i + fr.fold.test[0] < fr.fold.test[1] for t in fr.test_trades
        )


def test_param_grid_product():
    assert len(list(param_grid({"a": [1, 2], "b": [3, 4, 5]}))) == 6


TOML = """
[run]
mode = "paper"
coins = ["BTC", "SOL"]
[risk]
risk_pct = 1.0
max_leverage = 3
[limits]
daily_loss_pct = 3
max_drawdown_pct = 15
"""


def test_config_ok_and_defaults_safe():
    c = parse_config(TOML)
    assert c.mode == "paper" and c.coins == ("BTC", "SOL") and not c.confirm_live
    assert not live_allowed(c, {"SAUH_LIVE": "1"})


@pytest.mark.parametrize(
    "bad",
    [
        'mode = "yolo"',
        "risk_pct = 10",
        "max_leverage = 20",
        'coins = ["DOGE"]',
        "typo_key = 1",
        "daily_loss_pct = 20",
    ],
)
def test_config_rejects(bad):
    with pytest.raises(ConfigError):
        parse_config("[run]\n" + bad)


def test_config_bad_toml():
    with pytest.raises(ConfigError):
        parse_config("[run\n")


def test_live_needs_both_keys():
    c = parse_config('[run]\nmode = "live"\nconfirm_live = true')
    assert live_allowed(c, {"SAUH_LIVE": "1"})
    assert not live_allowed(c, {})
    assert not live_allowed(parse_config('[run]\nmode = "live"'), {"SAUH_LIVE": "1"})


def test_order_plan_long_and_protective():
    p = plan_entry("SOL", "long", 1.23456, 100.0, 95.0, 2, slippage_bps=10, take_profit_px=110.0)
    assert p.size == 1.23 and p.entry_limit_px == 100.1 and p.stop_trigger_px == 95.0
    e = entry_order(p)
    assert e["is_buy"] and e["order_type"] == {"limit": {"tif": "Ioc"}} and not e["reduce_only"]
    sl, tp = protective_orders(p, 1.2)
    assert sl["reduce_only"] and not sl["is_buy"] and sl["sz"] == 1.2
    assert sl["order_type"]["trigger"] == {"triggerPx": 95.0, "isMarket": True, "tpsl": "sl"}
    assert tp["order_type"]["trigger"]["tpsl"] == "tp" and tp["limit_px"] == 110.0
    assert sl["limit_px"] < sl["order_type"]["trigger"]["triggerPx"]  # worst acceptable fill below


def test_order_plan_short_and_guards():
    p = plan_entry("BTC", "short", 0.01, 100000.0, 101000.0, 5)
    assert not p.is_buy and p.stop_limit_px > p.stop_trigger_px
    assert protective_orders(p, 0.0) == []
    with pytest.raises(ValueError):
        plan_entry("BTC", "long", 1, 100, 105, 3)  # stop above a long entry
    with pytest.raises(ValueError):
        plan_entry("BTC", "short", 1, 100, 95, 3)
    with pytest.raises(ValueError):
        plan_entry("BTC", "sideways", 1, 100, 95, 3)


def test_reconcile_cases():
    acts = reconcile({"BTC": 0.1, "ETH": -1.0, "SOL": 2.0}, {"ETH": 1.0, "SOL": 1.5, "HYPE": 3.0})
    kinds = {a["coin"]: a["kind"] for a in acts}
    assert kinds == {
        "BTC": "local_only",
        "ETH": "side_flip",
        "SOL": "size_mismatch",
        "HYPE": "exchange_only",
    }
    assert reconcile({"BTC": 0.1}, {"BTC": 0.1}) == []


def test_example_config_parses_and_is_safe():
    from pathlib import Path

    text = (Path(__file__).parent.parent / "config" / "sauh.example.toml").read_text()
    c = parse_config(text)
    assert c.mode == "paper" and not c.confirm_live and c.risk_pct <= 2
```

---

## Appendix D — External facts: verified versus must-verify

Dates are 2026-12-13 unless stated. "Verified" means read on an official page or in the SDK source during authoring. **Re-verify in Phase 1** and record the new date; this table goes stale.

**Phase 1 re-verification (2026-12-13):** see `docs/DECISIONS.md`, section "Verified external facts" (F1 to F9). Changes from this table: SDK 0.24.1 confirmed latest; fees, rate limits and nonce rules confirmed; minimum order value of 10 USD is now **verified** (docs error `MinTradeNtl`); maintenance margin = half the initial margin rate at max leverage is now **verified** (tier-0 max leverage today: BTC 40x, ETH 25x, SOL 20x, HYPE 10x); API wallet withdrawal is still **not stated** in the docs (inferred impossible, unverified).

| Fact | Status | Source or how to verify |
|---|---|---|
| `candleSnapshot` returns only the 5,000 most recent candles per coin and interval | Verified | Hyperliquid docs (info endpoint); windowing does not extend history |
| Coverage at the cap: 1m 3.5 d, 5m 17.4 d, 15m 52 d, 1h 208 d, 4h 833 d, 1d about 13.7 y | Computed from the cap | 5,000 x interval |
| Candle row keys `T,c,h,i,l,n,o,s,t,v`; numerics are strings except `n` | Verified in SDK test cassettes (2023 recordings) | Re-capture live in Phase 2 |
| `fundingHistory` row `{coin, fundingRate, premium, time}`; params coin, startTime (inclusive), optional endTime | Verified (docs, cassettes) | |
| `fundingHistory` page size | **Unknown.** Docs state none; a 2023 recording returned 1038 rows. A claim of "500 rows per request" is **unconfirmed** | Measure in Phase 2 (task 3) |
| Funding is paid hourly (1/8 of the 8 h rate); `F = avgPremium + clamp(interest - P, -0.0005, 0.0005)`; interest 0.01 percent per 8 h; cap 0.5 percent per hour; uses the oracle price; longs pay shorts when positive | Verified (docs) | |
| Base-tier perp fees: taker 0.045 percent, maker 0.015 percent | Verified (docs copy dated 2026-12-12) | Re-check tiers and any rebates |
| IP rate limit 1200 weight per minute; `candleSnapshot` 20 plus 1 per 60 rows; `fundingHistory` 20 plus 1 per 20 rows; `l2Book` 2; most other info calls 20; exchange action 1 plus floor(batch/40) | Verified (docs, fetched 2026-12-12 15:46 UTC from a stored copy) | `meta` weight is inferred (20) |
| Address limits: 1 request per 1 USDC traded since inception, initial buffer 10,000; when limited, one request per 10 s; open-order limit 1000 base | Verified (docs, same fetch) | |
| Price rules: up to 5 significant figures and at most `6 - szDecimals` decimals for perps; integer prices always valid; prices above 100,000 rounded to integer; sizes rounded to `szDecimals` | Verified (SDK `examples/rounding.py`) | |
| Trigger order wire format `{"trigger": {"triggerPx", "isMarket", "tpsl": "sl"/"tp"}}` with `reduce_only=True` | Verified (SDK `examples/basic_tpsl.py`) | Re-read on the pinned SDK |
| SDK `schedule_cancel` and `set_expires_after` exist; `bulk_orders` uses grouping `na` in v0.19.0 | Verified in source (v0.19.0) | Re-check on the pinned version |
| Latest PyPI `hyperliquid-python-sdk` | 0.24.1 on 2026-12-13 | `pip index versions hyperliquid-python-sdk` |
| `Masbhii/hyperliquid-python-sdk` | Verified: an untouched mirror of upstream v0.19.0 (no commits by the owner; five minor versions behind) | Use PyPI instead |
| API wallet nonce rules: 100 highest nonces stored per signer; window from T-2 days to T+1 day; one API wallet per process; do not reuse deregistered agent addresses | Verified (docs) | |
| Can an API wallet withdraw funds? | **Not stated** in the docs read. Do not assume either way | Verify in the docs, then test with zero balance first |
| Minimum order value about 10 USD | **Unconfirmed** (value used as default in code) | Verify on testnet and docs |
| Maintenance margin = half of the initial margin fraction at max leverage; tiers for large size | **Must verify** (used as D8 approximation) | `meta` margin tables and docs |
| Official S3 archive `s3://hyperliquid-archive`: L2 books and asset contexts, LZ4, requester-pays, no candles, start date unpublished | Verified (docs) | Not needed for this project; do not buy transfer costs blindly |
| Hyperdash historical data: self-serve plans read only 90 to 365 days | Per the vendor's own blog; unverified beyond that | Optional, not used |
| 0xArchive: trades and L2 from 2023-04-15, funding and OI from 2023-05-20, plans 49/199/799 USD | **Single-source** (a competitor's comparison page, dated 2026-11-11) | Verify on the vendor's site before any purchase |
| Bitquery "deep history" | **Contradicted** by the same comparison page (rolling about 30 days) | Do not rely on it |
| Hydromancer / Reservoir free Parquet from 2025-07-28; "1s candles" | Partly: start date seen once; "1s candles" **unverified** | Verify before use |
| Keel (`keel-trade` on PyPI) | **Unverified provenance**: the PyPI page names one repository while its provenance points to another; server-side backtests, pricing and coverage unstated | Do not install until provenance is confirmed |
| GitHub `c-i/hyperliquid-historical` | Exists (small project, CLI for the S3 archive; license and last commit not confirmed; README does not document requester-pays credentials) | Read the code before running |
| GitHub `Mridlll/vmc-bot`, `CShear/crack-the-nut`, `Crypto-Data-API/hyperliquid-backtester`, `molinamanlio/perp-funding-study`, `jjosephhiss-jpg/hyperliquid-systematic-research` | **Not found** by search during authoring (possibly mis-remembered or hallucinated in the source discussion) | **Do not clone or run.** If you find them, review the code first |
| Free VPS tiers | **Always verify at deploy time**; offers change and some need a card | Provider pricing page, date it here |

---

## Appendix E — Edge-case checklist

Each item is one of: **T** (automated test), **M** (manual check with evidence in QA.md), **N/A** (reason).

**Data**
- [ ] Duplicate candles and funding rows on re-run (T: idempotency, present)
- [ ] Still-forming last candle never used for a decision (T)
- [ ] Gap inside the lookback blocks trading (T)
- [ ] API returns empty list, error JSON, HTML, or a number as a string where a float is expected (T with fakes)
- [ ] Clock skew between host and exchange (M: `doctor`)
- [ ] Daylight-saving and time zones: everything is UTC milliseconds (T)
- [ ] HYPE listed later than BTC, so histories have different starts (T)
- [ ] A coin delisted or `maxLeverage` changed in `meta` (M)

**Engine**
- [ ] Stop and target in one bar (T, present); gap through stop (T, present)
- [ ] Zero or negative stop distance; stop beyond liquidation (T, present)
- [ ] Entry on the last bar (no next open) is skipped (T)
- [ ] Funding while flat is not charged (T)
- [ ] Very small size rounding to zero (T, present)
- [ ] Price scale invariance (T, Phase 3)
- [ ] NaN in indicators during warm-up never produces a signal (T)

**Statistics**
- [ ] n = 0 and n = 1 do not crash or divide by zero (T)
- [ ] All wins or all losses: profit factor is finite or `inf` and printed sanely (T)
- [ ] Bootstrap is seeded and reproducible (T, present)
- [ ] No report prints a rate without n (M)

**Execution**
- [ ] Partial fill on entry: stop sized to the filled amount (T with fake exchange)
- [ ] Entry fills but stop placement fails: immediate flatten (T and drill)
- [ ] Duplicate `cloid` (drill)
- [ ] Process killed between fill and stop (drill)
- [ ] Exchange-side stop triggered while the bot was down (T: reconcile `local_only`)
- [ ] Unknown exchange position at startup is reported, not touched (T, present)
- [ ] Rejected order reasons (insufficient margin, tick size, reduce-only violation) are logged and counted (T)
- [ ] Network timeout after sending an order: query by `cloid` before retrying (T)
- [ ] Rate limited (HTTP 429): backoff, never a tight loop (T)
- [ ] Kill switch sticky across restarts (T: persists in DB)
- [ ] Live mode without both keys refuses (T)

**Security**
- [ ] No secret in repo, logs, fixtures, error messages, CI output (secret scan, redaction test)
- [ ] `.env` and `*.db` ignored by git (M)
- [ ] The API wallet is separate from the main wallet and holds only margin (M)

---

## Appendix F — README outline and CASE_STUDY

**README.md**
1. One-paragraph pitch and a plain "what this is not" (no profit claims).
2. Results table straight from `docs/RESULTS.md`: coin, strategy, interval, out-of-sample n, expectancy R with interval, verdict.
3. Quick start (60 seconds): clone, `make setup`, `sauh collect`, `sauh backtest`.
4. Architecture diagram (one image or ASCII): collector -> SQLite -> signals -> engine/paper/executor -> journal.
5. Safety model: two-key live gate, API wallet, exchange-side stops, dead-man switch, kill switch.
6. Data limits: the 5,000-candle cap table and what it implies.
7. How correctness is tested (counts, properties, drills) and what is **not** verified.
8. Configuration reference. 9. Operations (systemd, backup, runbook link). 10. Next steps. 11. Risk disclaimer.

**CASE_STUDY.md (STAR)**
- **Situation:** a small account, a volatile market, a popular belief that "high win rate" strategies are safe.
- **Task:** build a system that can tell whether an edge exists, and refuse to trade when it cannot.
- **Action:** five talking points, each needing a **measured number** and a **trade-off you declined**:
  1. Cost model: fees in R terms (for example 0.045R per round trip at a 2 percent stop) and why a 65 percent win-rate strategy fails after costs. *Declined:* ignoring slippage to make the chart nicer.
  2. Data limits: the 5,000-candle cap and the statistical-power table; *declined:* buying a vendor feed before knowing whether it matters.
  3. Engine correctness: property tests (equity conservation, no lookahead) and one bug they caught. *Declined:* a faster vectorized engine whose semantics are harder to audit.
  4. Walk-forward with embargo and a coin-flip baseline. *Declined:* quoting in-sample Sharpe.
  5. Live safety: exchange-side stops, `cloid`, `schedule_cancel`, reconcile; the drill where the process was killed between fill and stop. *Declined:* adopting unknown positions automatically.
- **Result:** your real numbers, including "no edge found" if that is what happened, and the drift between testnet slippage and the backtest assumption.
- **What went wrong (mandatory):** one honest story (a parser mismatch found by the real fixture, an off-by-one, a rate-limit surprise) with how you detected and fixed it.

---

## Appendix G — CI, Docker, systemd, Makefile

These four files were **not executed** during authoring (no CI runner, Docker build or systemd in the sandbox). `sauh run` and `sauh collect` referenced by the unit and image are written by you in Phases 2, 5 and 6. Test them and record the result.

**`.github/workflows/ci.yml`**

```yaml
name: ci
on: [push, pull_request]
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install -e ".[dev]"
      - run: ruff check . && ruff format --check .
      - run: mypy sauh
      - run: pytest -q
  secrets:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: gitleaks/gitleaks-action@v2
        env: { GITHUB_TOKEN: "${{ secrets.GITHUB_TOKEN }}" }
```

**`deploy/Dockerfile`**

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY sauh ./sauh
RUN pip install --no-cache-dir -e ".[live]" && useradd -m sauh
USER sauh
VOLUME ["/data"]
CMD ["python", "-m", "sauh.cli", "run", "--config", "/data/sauh.toml"]
```

**`deploy/sauh.service`**

```ini
[Unit]
Description=Sauh trading daemon
After=network-online.target
Wants=network-online.target

[Service]
User=sauh
WorkingDirectory=/opt/sauh
EnvironmentFile=/etc/sauh/env
ExecStart=/opt/sauh/.venv/bin/python -m sauh.cli run --config /etc/sauh/sauh.toml
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/sauh
StateDirectory=sauh

[Install]
WantedBy=multi-user.target
```

**`Makefile`**

```
.PHONY: setup test lint types check backtest
setup:
	python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
test:
	pytest -q
lint:
	ruff check . && ruff format --check .
types:
	mypy sauh
check: lint types test
backtest:
	python -m sauh.cli backtest --strategy donchian --coin SOL --interval 1h
```

Operational notes: create an unprivileged `sauh` user; keep `/etc/sauh/env` at mode 600 and owned by root; the unit has `ProtectSystem=strict`, so the DB path must be inside `ReadWritePaths`; put the SQLite file on local disk, never on a network share; back up nightly with the SQLite backup API.

---

## Appendix H — Anti-slop quality checklist

- [ ] The name, commands and docs are concrete; no hype words ("revolutionary", "AI-powered", "smart"), no emoji lists, no generic gradients.
- [ ] No placeholder text, no `TODO`, no lorem ipsum, no "coming soon" in shipped files.
- [ ] Every number in docs has a source: a test, a measurement in QA.md, or a dated link.
- [ ] No profit claim. Sample sizes and intervals appear next to every rate.
- [ ] Commit history is small and meaningful (Conventional Commits); no "fix stuff".
- [ ] Every module has a short docstring that states a convention or a reason, not a restatement of the name.
- [ ] Error messages are specific and actionable; operator-facing text is Indonesian and consistent.
- [ ] No dead code, no commented-out blocks, no unused dependency.
- [ ] README quick start was run on a clean machine.
- [ ] The case study contains one real failure and what it taught.
- [ ] No third-party repo or vendor is recommended unless you verified it (Appendix D shows how many were not).
- [ ] The risk disclaimer is present and not buried.

---

## Appendix I — Deep analytics (computed or assumed; read before choosing parameters)

Computed with numpy in the authoring sandbox on 2026-12-13. Reproduce them in `docs/DATA_SUFFICIENCY.md` with your own script; do not copy numbers you did not recompute.

**I.1 History available per interval (5,000-candle cap).** 1m 3.5 d; 5m 17.4 d; 15m 52 d; 1h 208 d; 4h 833 d (2.28 y); 1d about 13.7 y. Consequence: 1h gives about 200 days of one market regime. Use 4h and 1d for the long view; use 1h for trade frequency; do not draw conclusions from 1m or 5m.

**I.2 Fee drag in R** (1R = stop distance; round trip, taker 0.09 percent versus maker 0.03 percent):

| Stop | Taker round trip | Maker round trip |
|---|---|---|
| 0.5% | 0.18R | 0.06R |
| 1% | 0.09R | 0.03R |
| 2% | 0.045R | 0.015R |
| 3% | 0.03R | 0.01R |
| 5% | 0.018R | 0.006R |

Takeaway: tight stops are fee-expensive. Prefer stops of 2 percent or wider (ATR-based) on 1h and above.

**I.3 Baseline funding drag for a long** (assumes the 0.03 percent per day baseline, not live rates; positive funding means longs pay), as percent of equity:

| Hold | 1x | 2x | 3x |
|---|---|---|---|
| 1 d | 0.03% | 0.06% | 0.09% |
| 3 d | 0.09% | 0.18% | 0.27% |
| 7 d | 0.21% | 0.42% | 0.63% |
| 30 d | 0.9% | 1.8% | 2.7% |

Funding can flip sign and spike. Always use the recorded history in the engine; this table is only intuition.

**I.4 Win-rate uncertainty** (95 percent Wilson interval at an observed 60 percent): n=30: 42.3 to 75.4; n=50: 46.2 to 72.4; n=100: 50.2 to 69.1; n=200: 53.1 to 66.5; n=400: 55.1 to 64.7. A "60 percent win rate over 50 trades" is statistically compatible with 46 percent.

**I.5 Trades needed to detect expectancy** (t above 1.96, assumed per-trade standard deviation 1.2R, an assumption): 0.05R needs about 2,213 trades; 0.1R needs 553; 0.2R needs 138; 0.3R needs 61. A strategy with 40 trades per year cannot be validated on one year of one coin. Pool coins carefully (they are correlated).

**I.6 Monte Carlo of archetypes** (**illustrative assumptions, not measurements**; 1 percent risk per trade, 200 trades, 20,000 paths, seed 7):

| Archetype | Fees | E[R] | Median final equity | P(max drawdown >= 20%) |
|---|---|---|---|---|
| Trend: win rate 38%, win +2.6R | 0.045R | +0.323 | 1.85x | 5.5% |
| Balanced: win rate 50%, win +1.3R | 0.045R | +0.105 | 1.22x | 6.4% |
| Mean reversion: win rate 65%, win +0.55R | 0 | +0.008 | 1.01x | 4.9% |
| Mean reversion: win rate 65%, win +0.55R | 0.045R | -0.037 | 0.92x | 19.8% |
| Mean reversion with win rate 5 points lower (60%) | 0.045R | -0.115 | 0.79x | 70.4% |

Takeaways: a high win rate with a small reward-to-risk is wiped out by fees and a small win-rate slip. Break-even win rate at 2:1 reward-to-risk including fees is about 35 percent (4 percent target, 2 percent stop), but about 76 percent for an 8 percent target with a 25 percent stop. Prefer positive skew; never choose a strategy for its win rate.

**I.7 What 200 USD means.** 1 percent risk is 2 USD; with a 2 percent stop the notional is 100 USD (0.5x leverage). 2 percent risk is 4 USD and 200 USD notional (1x). Properly sized trades are small, so fixed per-order minimums (about 10 USD notional, unconfirmed) rarely bind but absolute profits will be tiny: this is a **learning and portfolio project**, not an income plan. Do not raise leverage to "make it worthwhile": at 10x the liquidation distance is roughly 5 to 9 percent depending on the coin's maintenance margin, and a volatile crypto day can move that far.

**I.8 Maintenance margin examples** (approximation D8, verify with `meta`): max leverage 50 -> 1.0 percent; 20 -> 2.5 percent; 10 -> 5.0 percent.

**I.9 Strategy archetypes encoded in Appendix B.** *Donchian breakout* (entry N=20, exit N=10, stop 2 ATR): expect a low win rate (30 to 40 percent) and large winners; vulnerable to choppy markets. *RSI reversion with EMA(200) filter* (RSI 14 below 30 in an uptrend, exit above 50, stop 2 ATR, time stop 24 bars): expect a higher win rate with negative skew; most sensitive to costs. Neither is claimed to work. Phase 4 decides.

**I.10 Hidden-risk list for this project.** Regime dependence (200 days of 1h is one regime); survivorship (HYPE is a new asset); crowding; exchange outage during an open position (hence exchange-side stops); oracle or funding spikes; a bug in your own accounting (hence reconcile and drift reports); and the operator's own temptation to override the rules after a loss streak (the longest losing streak printed by `summarize` is there to prepare you for it).

# Sauh

**Sauh** (Indonesian: *anchor*) is a deterministic, rule-based research, backtesting, and execution system for Hyperliquid perpetual futures on **BTC, ETH, SOL, and HYPE**. It collects candles and hourly funding into SQLite, evaluates two static strategies (`donchian` breakout and `rsi_reversion`) with realistic fees, slippage, funding, and stop semantics, judges them out-of-sample with confidence intervals and a coin-flip baseline, and isolates live order execution behind a two-key safety gate.

**What this is not:** Sauh makes **no profit claims** and uses **no LLM or machine learning**. Its purpose is to test cheaply and honestly whether a simple rule-based edge exists on a small account ($200 reference equity). **In our current out-of-sample evaluations (`docs/RESULTS.md` on `1h` and `docs/RESULTS_4H.md` on `4h` + `H1`), no strategy passed the mechanical verdict rule (`edge supported = 0` of 8 on `1h`, `0` of 16 on `4h`), so live trading remains disabled.**

> **Risk disclaimer:** Perpetual futures are leveraged derivatives that can lose 100% of deposited margin. This repository is a software engineering and quantitative research portfolio project, not financial advice or a live profit guarantee. Never run `mode = "live"` with funds you cannot afford to lose completely.

---

## Out-of-Sample Results (`docs/RESULTS.md`)

Generated deterministically by `python -m sauh.cli results` on 2026-12-13 (`1h`, 5,000 bars/coin, 6 rolling walk-forward folds: `train=1500`, `test=500`, `embargo=48`, `seed=7`, 200 coin-flip repetitions). A pair is marked **`edge supported`** only if all four mechanical gates pass: 95% bootstrap CI lower bound > 0, `t-stat > t_crit(m)` (Bonferroni-corrected for cumulative tested combinations `m` per coin, D32), expectancy at 5 bps taker slippage > 0, and expectancy > coin-flip 95th percentile.

| Coin | Strategy | Interval | OOS n | Combos (m) | t_crit | Win rate (95% Wilson) | Expectancy R (95% boot CI) | t-stat | 5bps E[R] | Coin-flip p95 | Verdict |
|---|---|---|---:|---:|---:|---|---|---:|---:|---:|---|
| BTC | donchian | 1h | 89 | 54 | 3.31 | 25.8% [17.9%, 35.8%] | -0.063 [-0.446, +0.413] | -0.28 | -0.125 | +0.394 | **not supported** |
| BTC | rsi_reversion | 1h | 29 | 54 | 3.31 | 48.3% [31.4%, 65.6%] | -0.308 [-0.633, +0.032] | -1.84 | -0.389 | +0.447 | **not supported** |
| ETH | donchian | 1h | 91 | 54 | 3.31 | 24.2% [16.5%, 33.9%] | +0.203 [-0.489, +1.281] | +0.42 | +0.131 | +0.471 | **not supported** |
| ETH | rsi_reversion | 1h | 19 | 54 | 3.31 | 47.4% [27.3%, 68.3%] | -0.309 [-0.654, +0.038] | -1.67 | -0.348 | +1.059 | **not supported** |
| SOL | donchian | 1h | 97 | 56 | 3.32 | 24.7% [17.2%, 34.2%] | -0.157 [-0.482, +0.242] | -0.83 | -0.193 | +0.400 | **not supported** |
| SOL | rsi_reversion | 1h | 16 | 56 | 3.32 | 56.2% [33.2%, 76.9%] | -0.177 [-0.607, +0.258] | -0.78 | -0.212 | +0.667 | **not supported** |
| HYPE | donchian | 1h | 98 | 54 | 3.31 | 22.4% [15.3%, 31.7%] | -0.065 [-0.481, +0.545] | -0.25 | -0.125 | +0.319 | **not supported** |
| HYPE | rsi_reversion | 1h | 18 | 54 | 3.31 | 66.7% [43.7%, 83.7%] | +0.207 [-0.255, +0.635] | +0.89 | +0.182 | +0.685 | **not supported** |

Full reports:
- `1h` walk-forward, cost sensitivity & regime splits: [docs/RESULTS.md](docs/RESULTS.md)
- Step 0 causal diagnostic (gross vs net decomposition, `ATR%` 4h/1h scaling, ETH tail reconciliation, bar-level forward returns): [docs/DIAG_STEP0.md](docs/DIAG_STEP0.md)
- Pre-registered `4h` Baseline + `H1` causal relative funding filter (`0 / 16` supported): [docs/PREREG_4H.md](docs/PREREG_4H.md) & [docs/RESULTS_4H.md](docs/RESULTS_4H.md)

---

## Quick Start (60 seconds)

Requires Python 3.11+ (tested on 3.11.9 locally; CI targets 3.12). Research and backtesting require **no API key** and cost $0.

```bash
git clone <repo-url> sauh && cd sauh
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
pytest -q                                                # 171 tests (offline, ~6 s)
python -m sauh.cli doctor                                # env, config, secret scan
python -m sauh.cli collect --coins BTC,ETH,SOL,HYPE --intervals 1h,4h,1d
python -m sauh.cli gaps                                  # verify 0 missing bars
python -m sauh.cli backtest --strategy donchian --coin SOL --interval 1h
python -m sauh.cli runs                                  # list immutable saved runs
python -m sauh.cli compare 1 2                           # compare runs from SQLite without re-run
python -m sauh.cli results                               # regenerates docs/RESULTS.md
```

On POSIX hosts with `make`, `make setup`, `make check`, and `make backtest` wrap the same commands.

---

## Architecture

```
Hyperliquid /info (read-only urllib, RateLimiter <= 500/1200 weight/min)
        |
        v
  sauh/collector.py  --(drop still-forming bar, idempotent upsert)-->  SQLite (WAL)
                                                                          |
                                                                bars_from_db (searchsorted funding)
                                                                          |
                                                                          v
                                                                sauh/strategies.py (causal close signals)
                                                                  /       |        \
                                                                 v        v         v
                                                     backtest.py      paper.py   executor.py (SDK 0.24.1 ONLY here)
                                                         |                \         /
                                                         v                 v       v
                                                 metrics / walkforward    sauh/journal.py (append-only SQLite)
                                                 -> docs/RESULTS.md       -> report / drift / doctor --heartbeat
```

---

## Safety Model

- **Two-key live gate (D9):** live orders require `mode = "live"` AND `confirm_live = true` (strict unquoted TOML bool, D24) AND `SAUH_LIVE=1` in the environment. Default mode is `"paper"`.
- **Dedicated API (agent) wallet (D10, F6):** one API wallet per process; the main wallet private key never touches the bot. Secrets live only in env vars or a `chmod 600` file outside the repo, never in logs (`SecretRedactionFilter` tested in `tests/test_ops_phase7.py`).
- **Exchange-side protective stops (D11):** entries are IOC limit orders; immediately after reading the actual filled size, a reduce-only trigger stop is placed and verified in `open_orders()`. If stop placement fails, the bot flattens immediately with a reduce-only IOC order.
- **Dead-man switch & idempotent `cloid` (D12):** `schedule_cancel` is pushed forward every cycle; deterministic 16-byte `cloid`s prevent duplicate fills on retry.
- **Startup reconciliation (D13):** `local_only` positions are closed from exchange fills; `exchange_only`, `side_flip`, and `size_mismatch` positions are reported and never silently closed or adopted.
- **Stale-data refusal (D14) & sticky kill switch (D30):** trading halts (without crashing the daemon) if data is older than 2 intervals or gapped; a drawdown >= `max_drawdown_pct` locks out new entries persistently across restarts.

---

## Data Limits (`docs/DATA_SUFFICIENCY.md`)

Measured on 2026-12-13 against mainnet `/info` (`candleSnapshot` serves only the 5,000 most recent bars per coin and interval):

| Interval | Cap | Measured BTC days | Measured HYPE days | Takeaway |
|---|---:|---:|---:|---|
| `1m` | 5,000 | 3.47 d | — | Too short; fee-dominated |
| `5m` | 5,000 | 17.36 d | — | Single regime; fee-dominated |
| `15m` | 5,000 | 52.07 d | — | Short |
| `1h` | 5,000 | 208.29 d | 208.29 d | ~40–120 trades/coin; enough to reject bad strategies, too short to prove a 0.05R–0.10R edge |
| `4h` | 5,000 | 833.17 d | 737.83 d (listed 2024-12-05) | Multi-regime context |
| `1d` | 5,000 | 2,307 d (2,308 bars) | 738 d (739 bars) | Long-cycle context (Hyperliquid funding starts May 2023) |

---

## Verification & What Is Not Verified

**Verified (171 passing tests in `pytest -q`, `ruff`, `mypy`, `sauh doctor` clean — details in [docs/QA.md](docs/QA.md)):**
- Exact fee/R arithmetic, stop-before-TP, gap fills, funding sign, liquidation guard, equity conservation, no-lookahead truncation, and price scale invariance (`tests/test_backtest.py`, `tests/test_engine_phase3.py`).
- Immutable backtest run registry (`backtest_runs`, `backtest_trades`, `backtest_equity` protected by SQLite `BEFORE UPDATE`/`DELETE` triggers) and Bonferroni multiple-testing correction (`D32`, `tests/test_backtest_registry.py`).
- Live mainnet `/info` response shapes (`meta`, `metaAndAssetCtxs`, `candleSnapshot`, `fundingHistory`) captured in `tests/fixtures/*_2026-12-13.json`.
- Offline fault-injection drills: mid-bar crash/restart, network outage, daily loss limit, sticky kill switch across restart, crash between entry fill and stop, duplicate `cloid`, stop-failure immediate flatten, secret redaction, stale heartbeat alert, and online SQLite `.backup()` restore.

**Not yet verified (explicitly open, Rule 11):**
- 7-day continuous paper soak and 10-minute host firewall outage on a 24/7 VPS.
- 14-day live testnet run and measured fill slippage distribution (requires operator testnet API wallet).
- Whether an API wallet can call `withdraw3` (inferred impossible from docs, not yet tested on testnet with zero balance; see F8 in [docs/DECISIONS.md](docs/DECISIONS.md)).
- `deploy/Dockerfile` build and `deploy/sauh.service` systemd execution (neither Docker nor systemd is installed on the Windows development machine).

---

## Configuration Reference

See [config/sauh.example.toml](config/sauh.example.toml) and [.env.example](.env.example). Strict validation (D18, D24) rejects unknown tables/keys, wrong types (e.g. quoted `"false"`), unknown coins, `risk_pct > 2.0`, and `max_leverage > 5.0`.

| Section | Key | Default | Constraint |
|---|---|---|---|
| `[run]` | `mode` | `"paper"` | `backtest \| paper \| testnet \| live` |
| `[run]` | `coins` | `["BTC","ETH","SOL","HYPE"]` | non-empty subset |
| `[run]` | `interval` | `"1h"` | supported candle interval |
| `[run]` | `equity0` | `200.0` | `> 0` |
| `[run]` | `confirm_live` | `false` | unquoted bool (must be `true` + `SAUH_LIVE=1` for live) |
| `[risk]` | `risk_pct` | `1.0` | `(0, 2.0]` |
| `[risk]` | `max_leverage` | `3.0` | `(0, 5.0]` |
| `[limits]` | `max_open_positions` | `2` | `>= 1` |
| `[limits]` | `daily_loss_pct` | `3.0` | `0 < daily_loss_pct < max_drawdown_pct <= 50` |
| `[limits]` | `max_drawdown_pct` | `15.0` | sticky kill switch |

---

## Operations

- Deployment templates: [deploy/sauh.service](deploy/sauh.service) (primary, hardened systemd unit), [deploy/Dockerfile](deploy/Dockerfile), and [deploy/docker-compose.yml](deploy/docker-compose.yml).
- Online WAL-safe backup: `python -m sauh.cli backup --out /var/backups/sauh/sauh.db`.
- Full procedures (stop, emergency `sauh flatten --confirm`, safe restart, API wallet rotation, backup restore, alert codes): [docs/RUNBOOK.md](docs/RUNBOOK.md).
- Architecture, research, and roadmap docs: [docs/DECISIONS.md](docs/DECISIONS.md), [docs/ENGINE.md](docs/ENGINE.md), [docs/ROADMAP.md](docs/ROADMAP.md), [CASE_STUDY.md](CASE_STUDY.md).

---

## Next Steps (Out of Scope for v1.0.0)

- Multi-asset portfolio optimization and cross-coin correlation budgeting
- Order-book-level simulation and WebSocket market-data ingestion
- Web dashboard
- Machine learning / LLM integration
- Spot/options markets, cross-exchange arbitrage, or paid historical data vendors

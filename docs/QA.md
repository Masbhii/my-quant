# Quality Assurance & Measured Results

Every number in this document was measured directly on the development machine (Windows, Python
3.11.9, SQLite 3.45.1) on **2026-12-13** unless marked as pending host deployment.

---

## 1. Measured Performance

| Metric | Target (0.7) | Measured | How measured |
|---|---|---|---|
| Single 5,000-bar backtest (`SOL 1h`, `donchian`) | < 1,000 ms | **73.6 ms** (146 trades) | `time.perf_counter()` around `run_backtest(bars_from_db(...))` |
| Single 5,000-bar backtest (`SOL 1h`, `rsi_reversion`) | < 1,000 ms | **21.7 ms** (9 trades) | same |
| Full `sauh results` (4 coins × 2 strategies, up to 36-combo walk-forward + 5 cost scenarios + regime split + 200-rep coin-flip each) | < 60 s per 36-combo WF | **35.2 s total** for all 8 evaluations (~4.4 s avg) | `python -m sauh.cli results` wall-clock |
| Full collector backfill (`BTC,ETH,SOL,HYPE` × `1h,4h,1d` + 210 d funding) | < 50% of 1,200 weight/min IP budget | **301.4 s**, **3,000 weight** at **500/1,200 weight/min (41.7%)** -> 47,053 candles, 20,160 funding rows | `python -m sauh.cli collect --coins BTC,ETH,SOL,HYPE --intervals 1h,4h,1d` |
| Incremental idempotent `sauh collect` (same hour) | 0 duplicate rows | **47,061 -> 47,061** candles, **20,164 -> 20,164** funding (332 weight) | SQLite `COUNT(*)` before and after |
| `sauh results` reproducibility | identical across runs | **SHA256 identical** (`097EE27A...633E23`) | `Get-FileHash docs/RESULTS.md` across 2 consecutive runs |
| SQLite DB size (4 coins × `1h,4h,1d` + 210 d funding) | measured | **4,382,720 bytes (4.18 MiB)** for 47,061 candles + 20,164 funding rows | `(Get-Item data\sauh.db).Length` |
| Full test suite (`pytest -q`) | green | **171 passed in 6.44 s** (clean clone without DB: `170 passed, 1 skipped`) | `python -m pytest -q` on Python 3.11.9 |
| Clean-clone quick start (`git clone` -> fresh `.venv` -> `pip install -e ".[dev]"` -> `ruff`, `mypy`, `pytest`, `doctor`, `collect BTC 1h`, first `backtest`) | reproducible | **252.5 s** (all 6 exit codes `0`) | Fresh clone in `%TEMP%\sauh-clean-check` on 2026-12-13 |
| Daemon 24 h RSS, idle CPU, weekly DB growth | measured on host | **Pending target host deployment** (Docker & systemd not present on Windows dev laptop; not fabricated) | — |

---

## 2. Drills (Phase 5)

| Drill | Date (UTC) | Method | Observed result |
|---|---|---|---|
| Stale-data & gap refusal (D14) | 2026-12-13 | `tests/test_paper_journal.py::test_stale_data_and_gap_refusal_d14` | Refused entry on >2-interval stale bar (`DATA_STALE`) and mid-lookback gap (`DATA_GAP`); daemon stayed up |
| Forced restart mid-bar | 2026-12-13 | `tests/test_paper_journal.py::test_forced_restart_mid_bar_no_duplicate_entry` | New `PaperEngine` instance on same SQLite DB restored exact cash + open position; 0 duplicate entries/fills |
| Simulated network outage | 2026-12-13 | `tests/test_paper_journal.py::test_network_outage_drill_does_not_crash` | Broken transport raised `OSError` across 2 cycles; logged `NETWORK_ERROR` + `HEARTBEAT`, 0 unhandled exceptions |
| Daily loss limit + sticky drawdown kill switch across restart | 2026-12-13 | `tests/test_paper_journal.py::test_guard_drills_daily_loss_and_sticky_kill_switch_across_restart` | 4% daily loss blocked entry (`daily_loss_limit`); 16% drawdown fired `KILL_SWITCH` (`killed=1` in SQLite); stayed locked after restart on next UTC day |
| Live two-key gate refusal (D9) | 2026-12-13 | `tests/test_paper_journal.py::test_daily_report_indonesian_and_cli_live_gate` | `sauh run` with `mode="live", confirm_live=true` and unset `SAUH_LIVE` exited 2 (`LIVE_NOT_CONFIRMED`) |
| 7-day continuous host paper soak & 10-min host firewall block | Pending | Target VPS / mini-PC | Not yet run (requires 24/7 host; do not claim until executed) |

---

## 3. Drills (Phase 6 — Testnet / Live Safety)

| Drill | Date (UTC) | Method | Observed result |
|---|---|---|---|
| Crash between entry fill and stop placement (fault injection) | 2026-12-13 | `tests/test_executor.py::test_drill_crash_between_entry_fill_and_stop_reconciles_d13` | On restart, `reconcile_startup` detected `exchange_only`, logged `RECONCILE_MISMATCH`, and neither closed nor adopted the position (D13) |
| Duplicate `cloid` submission | 2026-12-13 | `tests/test_executor.py::test_drill_duplicate_cloid_is_deduplicated` | Second identical entry returned `DUPLICATE_CLOID` without sending a second exchange request |
| Partial fill -> stop sized to filled amount + resting verification | 2026-12-13 | `tests/test_executor.py::test_partial_fill_sizes_stop_to_filled_amount_and_verifies_resting` | Requested 5.0, filled 3.25 -> reduce-only stop placed for 3.25 and verified in `open_orders()` |
| Stop placement failure -> immediate flatten | 2026-12-13 | `tests/test_executor.py::test_stop_placement_failure_flattens_immediately` | Logged `STOP_PLACEMENT_FAILED` and immediately flattened via reduce-only IOC |
| Network timeout -> query by `cloid` before retry | 2026-12-13 | `tests/test_executor.py::test_timeout_queries_by_cloid_and_rejected_order_is_logged` | Logged `TIMEOUT_QUERIED_CLOID`, recovered fill, placed verified stop |
| Two-key live gate (D9) + SDK isolation | 2026-12-13 | `tests/test_executor.py::test_live_gate_d9_refuses_without_both_keys`, `test_only_executor_imports_hyperliquid_sdk` | `Executor` refused live without both `confirm_live=True` and `SAUH_LIVE=1`; only `sauh/executor.py` imports `hyperliquid` |
| 14-day live testnet run & slippage distribution | Pending | Operator testnet API wallet on host | Not yet run (requires operator's testnet wallet). **Live trading remains disabled** because Phase 4 verdict is `not supported` across all 8 pairs |

---

## 4. Drills (Phase 7 — Operations & Monitoring)

| Drill | Date (UTC) | Method | Observed result |
|---|---|---|---|
| Structured JSON log secret redaction | 2026-12-13 | `tests/test_ops_phase7.py::test_json_logger_redacts_secrets_in_message_and_exception` | 64-hex key, Telegram token, and custom secret masked in both log message and exception traceback |
| Telegram notifier failure isolation | 2026-12-13 | `tests/test_ops_phase7.py::test_telegram_notifier_off_by_default_and_never_crashes` | Off by default when unset; transport `OSError` caught, logged redacted (no token leak), never raised |
| Heartbeat stale alert (`sauh doctor --heartbeat`) | 2026-12-13 | `tests/test_ops_phase7.py::test_heartbeat_stale_alert_drill` + live CLI `sauh doctor --heartbeat` | Fresh heartbeat (1,202 s) passed OK; 3-hour stale heartbeat failed with exit 1 and `HEARTBEAT_STALE` |
| Online SQLite `.backup()` & restore drill | 2026-12-13 | `tests/test_ops_phase7.py::test_sqlite_online_backup_and_restore_drill` + live CLI `sauh backup` on `data/sauh.db` | Backed up 4,382,720 bytes (`47,061` candles, `20,164` funding); `PRAGMA integrity_check` = `ok`; restore after delete preserved all rows |
| Drift detection (`sauh drift`) | 2026-12-13 | `tests/test_ops_phase7.py::test_drift_detection_statuses` + live CLI `sauh drift` | Reported `INSUFFICIENT_DATA` at `n=0` and `DRIFT_DETECTED` when mean R fell below backtest CI |

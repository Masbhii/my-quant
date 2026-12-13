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
| Daemon 24 h RSS, idle CPU, weekly DB growth | measured on host | **Pending Phase 8 host deployment** | — |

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

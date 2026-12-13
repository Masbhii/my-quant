# Sauh Operations Runbook

Actionable procedures for operating Sauh safely. Never bypass D9 (`confirm_live=true` + `SAUH_LIVE=1`)
or share an API wallet across processes (D10, F6).

---

## 1. Stop Trading Immediately

```bash
# systemd host
sudo systemctl stop sauh

# Docker
docker compose -f deploy/docker-compose.yml down
```

Note: stopping the daemon leaves any resting exchange-side reduce-only stops in place until
`schedule_cancel` (dead-man switch, D12) fires ~5 minutes later. If you hold an open position
and want to stay protected while debugging, do **not** cancel your exchange-side stop until you
are ready to flatten.

---

## 2. Flatten Now (Emergency Close Everything)

Cancels all resting open orders and submits reduce-only IOC close orders for every open position
on the configured account:

```bash
# Testnet (or live if SAUH_LIVE=1 and confirm_live=true)
python -m sauh.cli flatten --config /etc/sauh/sauh.toml --db /var/lib/sauh/sauh.db --confirm
```

Verify on the Hyperliquid web UI or via `Info.user_state` that all positions are `0` and no open
orders remain.

---

## 3. Restart Safely

1. Verify config, DB, and no leaked secrets:
   ```bash
   python -m sauh.cli doctor --config /etc/sauh/sauh.toml --db /var/lib/sauh/sauh.db
   ```
2. Check if the drawdown kill switch (`KILL_SWITCH`) is active in `equity_snapshots`:
   ```bash
   python -m sauh.cli report --db /var/lib/sauh/sauh.db
   ```
   The kill switch is **sticky across restarts** (D30). Do not clear it without first investigating
   the cause of the drawdown.
3. Start the service:
   ```bash
   sudo systemctl start sauh
   ```
4. On startup, `Executor.reconcile_startup()` (D13) compares local positions against the exchange:
   - `local_only`: position closed on exchange while down -> logged and closed in journal.
   - `exchange_only` / `side_flip` / `size_mismatch`: bot halts and alerts operator. **Never**
     let the bot adopt unknown positions; resolve manually on the exchange first, then restart.

---

## 4. Rotate the API (Agent) Wallet

Per Hyperliquid nonce/agent pruning rules (F6): **never reuse a deregistered or expired API wallet
address** (its nonce history may be pruned, enabling replay).

1. Stop the daemon (`sudo systemctl stop sauh`).
2. Generate a brand-new keypair offline; register the new agent wallet from the **main** account
   in the Hyperliquid UI (or `approveAgent` with a new name and expiration <= 180 days).
3. Update `/etc/sauh/env` (mode `600`, owned by `root`, **outside the repo**):
   - Replace `HL_API_WALLET_PRIVATE_KEY` with the new agent key.
   - Keep `HL_ACCOUNT_ADDRESS` set to the **main** account address (never the agent address).
4. Revoke/deregister the old API wallet in the Hyperliquid UI.
5. Run `python -m sauh.cli doctor` and restart `sauh`.

---

## 5. Nightly SQLite Backup & Restore Drill

### Nightly Backup (cron / systemd timer)
Use SQLite's online `.backup()` API (safe while the WAL-mode daemon is running):

```bash
# Example crontab entry (00:15 UTC daily):
15 0 * * * /opt/sauh/.venv/bin/python -m sauh.cli backup \
  --db /var/lib/sauh/sauh.db \
  --out /var/backups/sauh/sauh-$(date -u +\%F).db
```

### Restore from Backup
1. Stop the daemon: `sudo systemctl stop sauh`.
2. Move the damaged DB (and any `-wal` / `-shm` sidecar files) aside:
   ```bash
   mv /var/lib/sauh/sauh.db /var/lib/sauh/sauh.db.broken
   rm -f /var/lib/sauh/sauh.db-wal /var/lib/sauh/sauh.db-shm
   ```
3. Copy the verified backup into place and verify SQLite integrity:
   ```bash
   cp /var/backups/sauh/sauh-YYYY-MM-DD.db /var/lib/sauh/sauh.db
   chown sauh:sauh /var/lib/sauh/sauh.db
   sqlite3 /var/lib/sauh/sauh.db "PRAGMA integrity_check;"
   ```
4. Start the daemon (`sudo systemctl start sauh`) and confirm startup reconciliation is clean.

---

## 6. Alert & Error Code Reference

| Code / Alert | Meaning | Operator Action |
|---|---|---|
| `CONFIG_INVALID` | Invalid TOML, wrong value type, unknown key/table, or cap exceeded (D18, D24) | Fix config file; re-run `sauh doctor` |
| `SECRET_FOUND` | A `*PRIVATE*`/`*SECRET*` 64-hex value exists inside the repo tree | Remove file from repo immediately; rotate key if committed |
| `DATA_STALE` | Latest closed candle is older than 2 intervals (D14) | Check network/Hyperliquid status; trading resumes automatically once fresh |
| `DATA_GAP` | Missing bar(s) inside the lookback window (D14) | Run `sauh collect` and `sauh gaps` to verify backfill |
| `HEARTBEAT_STALE` | No `HEARTBEAT` event within `--max-heartbeat-age-s` | Check `systemctl status sauh` and `journalctl -u sauh -n 100` |
| `RISK_BLOCKED` | Entry blocked by `daily_loss_limit`, `max_positions`, `below_min_notional`, or `stop_beyond_liq` | Informational; no action unless persistent |
| `KILL_SWITCH` | Drawdown reached `max_drawdown_pct`; sticky across restarts | Review fills (`sauh report`) and drift (`sauh drift`) before resetting |
| `LIVE_NOT_CONFIRMED` | `mode="live"` without both `confirm_live=true` and `SAUH_LIVE=1` (D9) | Keep disabled unless all Phase 6 gates are ticked |
| `RECONCILE_MISMATCH` | Exchange position disagrees with local journal (`exchange_only`, `side_flip`, `size_mismatch`) | Inspect Hyperliquid UI; resolve manually before restarting |
| `STOP_PLACEMENT_FAILED` | Protective stop failed after entry fill; bot attempted immediate reduce-only flatten | **Urgent:** verify position is flat on Hyperliquid UI immediately |
| `DRIFT_DETECTED` | Actual mean R or win rate CI fell below backtest CI after >= `min_trades` | Halt trading and re-evaluate strategy (`sauh results`) |
